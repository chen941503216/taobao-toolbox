"""Offline size-chart review; widgets never perform OCR or write review files."""
import base64
from dataclasses import dataclass, field
from typing import Any, Dict, List, Set, Tuple

from toolbox.compat import setup_legacy_paths


def chart_errors(headers, rows):
    """Use the same validation as saved review JSON, without normalizing edits."""
    setup_legacy_paths()
    from sizechart.parse_chart import Chart
    from sizechart.xls_surgery import validate_chart

    try:
        validate_chart(Chart(headers, rows))
    except (ValueError, TypeError, IndexError) as exc:
        return [str(exc)]
    return []


@dataclass
class ReviewDraft:
    item_id: str
    screenshot_sha256: str
    headers: List[str]
    rows: List[List[str]]
    suspects: Set[Tuple[int, int]] = field(default_factory=set)
    approved: bool = False
    modified: bool = False
    revision: int = 0

    @classmethod
    def from_result(cls, result):
        return cls(
            str(result["item_id"]), result["screenshot_sha256"],
            list(result["headers"]), [list(row) for row in result["rows"]],
            {tuple(cell) for cell in result.get("suspicious_cells", result.get("suspects", []))},
            bool(result.get("approved", False)),
        )

    def _changed(self):
        self.approved = False
        self.modified = True
        self.revision += 1

    def set_cell(self, row, column, text):
        values = self.headers if row == -1 else self.rows[row]
        if values[column] == text:
            return False
        values[column] = text
        self._changed()
        return True

    def add_row(self):
        self.rows.append([""] * len(self.headers))
        self._changed()

    def remove_last_row(self):
        if self.rows:
            self.rows.pop()
            self.suspects = {(r, c) for r, c in self.suspects if r < len(self.rows)}
            self._changed()

    def add_column(self):
        self.headers.append("")
        for row in self.rows:
            row.append("")
        self._changed()

    def remove_last_column(self):
        if self.headers:
            self.headers.pop()
            for row in self.rows:
                if row:
                    row.pop()
            self.suspects = {(r, c) for r, c in self.suspects if c < len(self.headers)}
            self._changed()

    def approval_payload(self):
        errors = chart_errors(self.headers, self.rows)
        if errors:
            raise ValueError("\n".join(errors))
        if not self.screenshot_sha256:
            raise ValueError("缺少截图指纹，请重新识别后审核")
        return {
            "item_id": self.item_id,
            "screenshot_sha256": self.screenshot_sha256,
            "headers": list(self.headers),
            "rows": [list(row) for row in self.rows],
        }

    def mark_saved(self, revision):
        """A late reply must not approve edits made after clicking approval."""
        if revision != self.revision:
            return False
        self.approved = True
        self.modified = False
        return True


class ReviewWindow:
    """A separate, nonmodal reviewer that polls service Futures on the Tk thread."""

    def __init__(self, root, service, item_ids, on_saved=None, include_reviewed=False):
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk = tk, ttk
        self.service, self.on_saved = service, on_saved
        self.closed = False
        self.drafts = {}  # type: Dict[str, ReviewDraft]
        self.results = {}  # type: Dict[str, Dict[str, Any]]
        self.ocr_generations = {}  # type: Dict[str, int]
        self.pending = []
        self.ids = []
        self.current = None
        self.saving = False
        self.invalidating = set()
        self.invalidated = set()
        self.invalidate_errors = {}
        self._rendering = False
        self.entries = []
        self._after_id = None
        self.window = tk.Toplevel(root)
        self.window.title("尺码审核 — 逐格核对截图")
        self.window.transient(root)
        self.window.geometry("1100x760")
        self.window.minsize(780, 540)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        ttk.Label(self.window, text="模拟模式：不会操作真实店铺", foreground="#8b4513").pack(
            fill="x", padx=12, pady=(8, 0))
        ttk.Label(self.window, text="核对上方截图和下方每个格子。红底标记可疑内容；确认无误后再审核通过。").pack(
            fill="x", padx=12, pady=6)
        self.issues = tk.Text(self.window, height=3, wrap="word", foreground="#a32020",
                              state="disabled")
        body = ttk.Panedwindow(self.window, orient="horizontal")
        self.body = body
        body.pack(fill="both", expand=True, padx=10)
        left, right = ttk.Frame(body), ttk.Frame(body)
        body.add(left, weight=1)
        body.add(right, weight=4)
        self.tree = ttk.Treeview(left, columns=("id", "status"), show="headings", selectmode="browse")
        self.tree.heading("id", text="宝贝ID")
        self.tree.heading("status", text="审核状态")
        self.tree.column("id", width=155, minwidth=110)
        self.tree.column("status", width=82, minwidth=70)
        self.tree.pack(fill="both", expand=True)
        for tag, color in (("approved", "#176f35"), ("pending", "#855c00"), ("error", "#ad1824")):
            self.tree.tag_configure(tag, foreground=color)
        self.tree.bind("<<TreeviewSelect>>", self._select)
        self.heading = tk.StringVar(value="正在读取选中任务…")
        ttk.Label(right, textvariable=self.heading).pack(fill="x")
        self.preview = ttk.Label(right, text="图片预览将在后台读取后显示", anchor="center")
        self.preview.pack(fill="both", expand=True, pady=6)
        self.photo = None
        self.chart_holder = ttk.Frame(right)
        self.chart_holder.pack(fill="both", expand=True)
        self.edit_buttons = ttk.Frame(right)
        self.edit_buttons.pack(fill="x", pady=4)
        for label, method in (("增加行", "add_row"), ("删除末行", "remove_last_row"),
                              ("增加列", "add_column"), ("删除末列", "remove_last_column")):
            ttk.Button(self.edit_buttons, text=label, command=lambda name=method: self._structure(name)).pack(
                side="left", padx=2)
        self.message = tk.StringVar(value="正在读取任务…")
        tk.Label(self.window, textvariable=self.message, fg="#a32020", anchor="w", justify="left",
                 wraplength=1000).pack(fill="x", padx=12, pady=6)
        foot = ttk.Frame(self.window, padding=(10, 4))
        foot.pack(fill="x")
        self.previous_button = ttk.Button(foot, text="上一个", command=self.previous)
        self.previous_button.pack(side="left")
        self.approve_button = ttk.Button(foot, text="审核通过，下一个", command=self.approve)
        self.approve_button.pack(side="left", padx=8)
        ttk.Button(foot, text="重新识别当前截图", command=self.reload_current).pack(side="left")
        ttk.Button(foot, text="关闭审核", command=self.close).pack(side="right")
        self._submit("review_candidates", self._candidates, item_ids=list(item_ids),
                     include_reviewed=include_reviewed)
        self._after_id = self.window.after(60, self._poll)

    def _submit(self, command, callback, **kwargs):
        try:
            future = self.service.submit(command, **kwargs)
        except Exception as exc:
            callback(None, exc)
            return
        self.pending.append((future, callback))

    def _poll(self):
        if self.closed:
            return
        waiting, ready = [], []
        for future, callback in self.pending:
            (ready if future.done() else waiting).append((future, callback))
        self.pending = waiting
        for future, callback in ready:
            try:
                result, error = future.result(), None
            except Exception as exc:
                result, error = None, exc
            try:
                callback(result, error)
            except Exception as exc:
                self.message.set("审核窗口未能更新：{}".format(exc))
        if not self.closed:
            self._after_id = self.window.after(60, self._poll)

    def _candidates(self, result, error):
        if error:
            self.message.set("无法读取审核任务：{}".format(error))
            return
        if isinstance(result, dict):
            candidates = result.get("candidates", result.get("tasks", []))
            errors = result.get("errors", [])
        else:
            candidates, errors = result, []
        if errors:
            self.issues.configure(state="normal")
            self.issues.insert("end", "以下任务未加入审核：\n" + "\n".join(str(e) for e in errors))
            self.issues.configure(state="disabled")
            self.issues.pack(fill="x", padx=12, pady=4, before=self.body)
        for entry in candidates:
            item_id = str(entry["item_id"])
            self.ids.append(item_id)
            self.tree.insert("", "end", iid=item_id, values=(item_id, "识别中"), tags=("pending",))
            self._request_ocr(item_id)
        self.message.set("\n".join(str(e) for e in errors) if errors else (
            "正在后台读取和识别；可以切换任务。" if self.ids else "选中任务中没有需要审核的尺码截图。"))

    def _request_ocr(self, item_id, force_ocr=False):
        generation = self.ocr_generations.get(item_id, 0) + 1
        self.ocr_generations[item_id] = generation
        self._submit("ocr", lambda data, exc: self._ocr_loaded(item_id, generation, data, exc),
                     item_id=item_id, force_ocr=force_ocr)

    def _ocr_loaded(self, item_id, generation, result, error):
        # A superseded request cannot replace a newly edited or approved draft.
        if self.closed or self.ocr_generations.get(item_id) != generation:
            return
        self._loaded(item_id, result, error)

    def _loaded(self, item_id, result, error):
        if error:
            self.tree.item(item_id, values=(item_id, "识别失败"), tags=("error",))
            self.results[item_id] = {"error": str(error)}
            self.message.set("{}：{}".format(item_id, error))
            if self.current == item_id:
                self._render()
            return
        self.results[item_id] = result
        self.drafts[item_id] = ReviewDraft.from_result(result)
        self.invalidate_errors.pop(item_id, None)
        self._row(item_id)
        if self.current is None or self.current == item_id:
            self.current = item_id
            self.tree.selection_set(item_id)
            self._render()

    def _row(self, item_id):
        draft = self.drafts[item_id]
        approved = draft.approved
        self.tree.item(item_id, values=(item_id, "已审核" if approved else "待审核"),
                       tags=("approved" if approved else "pending",))

    def _select(self, _event=None):
        selection = self.tree.selection()
        if not selection or self.saving:
            return
        if self.current != selection[0]:
            self.current = selection[0]
            self._render()

    def _render(self):
        for child in self.chart_holder.winfo_children():
            child.destroy()
        self.entries = []
        self.photo = None
        self.preview.configure(image="", text="正在后台识别…")
        self.heading.set("宝贝ID：{}".format(self.current or ""))
        if self.current not in self.drafts:
            result = self.results.get(self.current, {})
            self.message.set(result.get("error", "请等待后台识别完成。"))
            return
        result = self.results[self.current]
        preview_png = result.get("preview_png")
        if preview_png:
            try:
                self.photo = self.tk.PhotoImage(master=self.window,
                                               data=base64.b64encode(preview_png).decode("ascii"))
                self.preview.configure(image=self.photo, text="")
            except self.tk.TclError as exc:
                self.preview.configure(text="预览无法显示：{}".format(exc))
        else:
            self.preview.configure(text=result.get("preview_error", "截图没有预览，请检查文件"))
        draft = self.drafts[self.current]
        canvas = self.tk.Canvas(self.chart_holder, highlightthickness=0, height=190)
        ybar = self.ttk.Scrollbar(self.chart_holder, orient="vertical", command=canvas.yview)
        xbar = self.ttk.Scrollbar(self.chart_holder, orient="horizontal", command=canvas.xview)
        canvas.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=1, column=0, sticky="ew")
        self.chart_holder.rowconfigure(0, weight=1)
        self.chart_holder.columnconfigure(0, weight=1)
        table = self.ttk.Frame(canvas)
        canvas.create_window((0, 0), window=table, anchor="nw")
        table.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        self._rendering = True
        for r, values in [(-1, draft.headers)] + list(enumerate(draft.rows)):
            self.ttk.Label(table, text="列头" if r == -1 else str(r + 1)).grid(row=r + 1, column=0, padx=3)
            for c, value in enumerate(values):
                variable = self.tk.StringVar(value=value)
                entry = self.tk.Entry(table, textvariable=variable, width=12,
                                      bg="#ffdada" if (r, c) in draft.suspects else "#ffffff",
                                      fg="#222222", disabledforeground="#555555")
                entry.grid(row=r + 1, column=c + 1, sticky="ew", padx=1, pady=1)
                self.entries.append(entry)
                variable.trace_add("write", lambda *_args, key=draft.item_id, row=r, col=c, var=variable:
                                   self._edit(key, row, col, var.get()))
        self._rendering = False
        self.message.set("已审核；任何修改都需要重新审核。" if draft.approved else
                         "请逐格核对。列头只能用 1–4 个汉字，第一列为「尺寸」，尺码不能为空或重复。")

    def _ensure_invalidated(self, draft, was_approved):
        if not was_approved or draft.item_id in self.invalidating:
            return
        self.invalidating.add(draft.item_id)
        self._submit("invalidate_review", lambda result, error, key=draft.item_id: self._invalidated(key, error),
                     item_id=draft.item_id, screenshot_sha256=draft.screenshot_sha256)

    def _invalidated(self, item_id, error):
        self.invalidating.discard(item_id)
        if error:
            self.invalidate_errors[item_id] = str(error)
            self.message.set("原审核结果未能作废，请勿运行此链接：{}".format(error))
        else:
            self.invalidated.add(item_id)
            self.invalidate_errors.pop(item_id, None)
            if self.on_saved:
                self.on_saved()

    def _edit(self, item_id, row, column, value):
        if self._rendering or self.saving:
            return
        draft = self.drafts[item_id]
        was_approved = draft.approved
        if draft.set_cell(row, column, value):
            self._ensure_invalidated(draft, was_approved)
            self._row(item_id)
            self.message.set("内容已修改，需要重新核对并点「审核通过，下一个」。")

    def _structure(self, method):
        if self.saving or self.current not in self.drafts:
            return
        draft = self.drafts[self.current]
        was_approved = draft.approved
        getattr(draft, method)()
        self._ensure_invalidated(draft, was_approved)
        self._row(self.current)
        self._render()

    def previous(self):
        if not self.ids or self.saving:
            return
        current = self.ids.index(self.current) if self.current in self.ids else 0
        self.tree.selection_set(self.ids[max(0, current - 1)])
        self._select()

    def approve(self):
        if self.saving or self.current not in self.drafts:
            return
        if self.current in self.invalidating:
            self.message.set("正在撤销旧审核标记，请稍候再审核。")
            return
        if self.current in self.invalidate_errors:
            self.message.set("旧审核标记未能撤销，请关闭后重新打开审核：{}".format(
                self.invalidate_errors[self.current]))
            return
        draft = self.drafts[self.current]
        try:
            payload = draft.approval_payload()
        except ValueError as exc:
            self.message.set(str(exc))
            return
        self.saving = True
        for entry in self.entries:
            entry.configure(state="disabled")
        self.approve_button.configure(state="disabled")
        self.message.set("正在保存审核结果…")
        self._submit("save_review", lambda result, error, key=draft.item_id, revision=draft.revision:
                     self._saved(key, revision, error), **payload)

    def _saved(self, item_id, revision, error):
        self.saving = False
        for entry in self.entries:
            entry.configure(state="normal")
        self.approve_button.configure(state="normal")
        if error:
            self.message.set("审核未保存：{}。若截图已变化，请重新识别。".format(error))
            return
        self.drafts[item_id].mark_saved(revision)
        self._row(item_id)
        if self.on_saved:
            self.on_saved()
        remaining = [key for key in self.ids if key in self.drafts and not self.drafts[key].approved]
        if remaining:
            self.tree.selection_set(remaining[0])
            self._select()
        else:
            self.message.set("当前已识别的任务审核完成。关闭后请重新预检。")

    def reload_current(self):
        if not self.current or self.saving:
            return
        key = self.current
        draft = self.drafts.get(key)
        if draft and draft.modified:
            from tkinter import messagebox
            if not messagebox.askyesno("重新识别", "重新识别会丢弃当前未审核的修改，是否继续？", parent=self.window):
                return
        if draft:
            self._ensure_invalidated(draft, draft.approved)
        self.drafts.pop(key, None)
        self.results.pop(key, None)
        self.tree.item(key, values=(key, "识别中"), tags=("pending",))
        self._render()
        self._request_ocr(key, force_ocr=True)

    def close(self):
        if self.closed:
            return
        if self.saving or self.invalidating:
            self.message.set("正在保存审核状态，请完成后再关闭。")
            return
        if any(draft.modified for draft in self.drafts.values()):
            from tkinter import messagebox
            if not messagebox.askyesno("关闭审核", "还有未审核的修改。关闭会丢弃这些修改，是否继续？", parent=self.window):
                return
        self.closed = True
        if self._after_id is not None:
            self.window.after_cancel(self._after_id)
        self.window.destroy()
