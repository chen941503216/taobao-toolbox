"""Offline size-chart review; widgets never perform OCR or write review files."""
import copy
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, Dict, List, Optional, Set, Tuple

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
    processing: Optional[Dict] = None
    undo_stack: List = field(default_factory=list)
    review_identity: Optional[Dict] = None

    @classmethod
    def from_result(cls, result):
        return cls(
            str(result["item_id"]), result["screenshot_sha256"],
            list(result["headers"]), [list(row) for row in result["rows"]],
            {tuple(cell) for cell in result.get("suspicious_cells", result.get("suspects", []))},
            bool(result.get("approved", False)),
            processing=copy.deepcopy(result.get("processing")),
            review_identity=copy.deepcopy(result.get("review_identity")),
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
        self.undo_stack.clear()
        self.rows.append([""] * len(self.headers))
        self._changed()

    def remove_last_row(self):
        if self.rows:
            return self.delete_row(len(self.rows) - 1)
        return False

    def add_column(self):
        self.undo_stack.clear()
        self.headers.append("")
        for row in self.rows:
            row.append("")
        self._changed()

    def remove_last_column(self):
        if self.headers:
            return self.delete_column(len(self.headers) - 1)
        return False

    def delete_row(self, index):
        setup_legacy_paths()
        from sizechart.chart_edit import delete_row

        self.undo_stack.append(delete_row(self, index))
        self._changed()
        return True

    def delete_column(self, index):
        if index == 0:
            raise ValueError("尺寸列不可删除")
        setup_legacy_paths()
        from sizechart.chart_edit import delete_column

        self.undo_stack.append(delete_column(self, index))
        self._changed()
        return True

    def undo_delete(self):
        if not self.undo_stack:
            return False
        setup_legacy_paths()
        from sizechart.chart_edit import restore_deletion

        restore_deletion(self, self.undo_stack[-1])
        self.undo_stack.pop()
        self._changed()
        return True

    def approval_payload(self):
        errors = chart_errors(self.headers, self.rows)
        if errors:
            raise ValueError("\n".join(errors))
        if not self.screenshot_sha256:
            raise ValueError("缺少截图指纹，请重新识别后审核")
        payload = {
            "item_id": self.item_id,
            "screenshot_sha256": self.screenshot_sha256,
            "headers": list(self.headers),
            "rows": [list(row) for row in self.rows],
            "processing": copy.deepcopy(self.processing),
        }
        if self.review_identity is not None:
            payload["review_identity"] = copy.deepcopy(self.review_identity)
        return payload

    def mark_saved(self, revision):
        """A late reply must not approve edits made after clicking approval."""
        if revision != self.revision:
            return False
        self.approved = True
        self.modified = False
        return True


class ReviewWindow:
    """A separate, nonmodal reviewer that polls service Futures on the Tk thread."""

    def __init__(self, root, service, item_ids, on_saved=None, include_reviewed=False, weight_option_getter=None):
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk = tk, ttk
        self.service, self.on_saved = service, on_saved
        self.weight_option_getter = weight_option_getter or (lambda: False)
        self.initial_weight_option = bool(self.weight_option_getter())
        self.requested_ids = list(item_ids)
        self.include_reviewed = include_reviewed
        self.loading_candidates = True
        self.closed = False
        self.drafts = {}  # type: Dict[str, ReviewDraft]
        self.results = {}  # type: Dict[str, Dict[str, Any]]
        self.ocr_generations = {}  # type: Dict[str, int]
        self.ocr_requests = {}
        self.pending = []
        self.ids = []
        self.removed_ids = set()
        self.current = None
        self.saving = False
        self.invalidating = set()
        self.invalidated = set()
        self.invalidate_errors = {}
        self._rendering = False
        self.entries = []
        self.selected_cell = None
        self._after_id = None
        self.window = tk.Toplevel(root)
        self.window.title("尺码审核 — 逐格核对截图")
        self.window.geometry("1100x760")
        self.window.minsize(780, 540)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.mode_text = tk.StringVar(value="离线尺码审核：不会操作店铺；关联{}运行模式".format(
            "真实" if getattr(service, "driver_mode", "fake") == "real" else "模拟"))
        ttk.Label(self.window, textvariable=self.mode_text, foreground="#8b4513").pack(
            fill="x", padx=12, pady=(8, 0))
        ttk.Label(self.window, text="核对上方截图和下方每个格子。红底标记可疑内容；确认无误后再审核通过。").pack(
            fill="x", padx=12, pady=6)
        self.weight_text = tk.StringVar(value="")
        ttk.Label(self.window, textvariable=self.weight_text, foreground="#8b4513").pack(fill="x", padx=12)
        self.issues = tk.Text(self.window, height=3, wrap="word", foreground="#a32020",
                              state="disabled")
        body = ttk.Panedwindow(self.window, orient="horizontal")
        self.body = body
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
        heading = ttk.Frame(right)
        heading.pack(fill="x")
        ttk.Label(heading, textvariable=self.heading).pack(fill="x")
        self.reviewed_button = ttk.Button(heading, text="查看已审核尺码表", command=self.view_reviewed)
        preview_holder = ttk.Frame(right, height=240)
        preview_holder.pack_propagate(False)
        self.preview = ttk.Label(preview_holder, text="图片预览将在后台读取后显示", anchor="center", wraplength=480)
        self.preview.pack(fill="both", expand=True)
        self.preview.bind("<Configure>", self._fit_preview)
        self.photo = None
        self.preview_image = None
        self._preview_size = None
        self.chart_holder = ttk.Frame(right)
        self.selection_text = tk.StringVar(value="点击单元格选中行和列；点击列头只选中列。")
        selection = ttk.Label(right, textvariable=self.selection_text)
        self.edit_buttons = ttk.Frame(right)
        self.edit_buttons.pack(side="bottom", fill="x", pady=4)
        selection.pack(side="bottom", fill="x")
        self.chart_holder.pack(side="bottom", fill="both")
        preview_holder.pack(fill="both", expand=True, pady=6)
        for label, method in (("增加行", "add_row"), ("删除选中行", "delete_row"),
                              ("增加列", "add_column"), ("删除选中列", "delete_column"),
                              ("撤销删除", "undo_delete")):
            ttk.Button(self.edit_buttons, text=label, command=lambda name=method: self._structure(name)).pack(
                side="left", padx=2)
        self.message = tk.StringVar(value="正在读取任务…")
        message = tk.Label(self.window, textvariable=self.message, fg="#a32020", anchor="w", justify="left",
                           wraplength=1000)
        foot = ttk.Frame(self.window, padding=(10, 4))
        # Reserve status/actions before the image and table consume the remaining space.
        foot.pack(side="bottom", fill="x")
        message.pack(side="bottom", fill="x", padx=12, pady=6)
        body.pack(fill="both", expand=True, padx=10)
        self.previous_button = ttk.Button(foot, text="上一个", command=self.previous)
        self.previous_button.pack(side="left")
        self.approve_button = ttk.Button(foot, text="审核通过，下一个", command=self.approve)
        self.approve_button.pack(side="left", padx=8)
        self.reload_button = ttk.Button(foot, text="按当前区域重新识别", command=self.reload_current)
        self.reload_button.pack(side="left")
        self.crop_button = ttk.Button(foot, text="框选并重新识别", command=self.open_crop)
        self.crop_button.pack(side="left", padx=4)
        self.full_button = ttk.Button(foot, text="恢复原图并识别", command=lambda: self.reload_current(crop_box=None))
        self.full_button.pack(side="left")
        ttk.Button(foot, text="关闭审核", command=self.close).pack(side="right")
        self.delete_button = ttk.Button(left, text="删除当前任务", command=self.delete_current)
        self.delete_button.pack(side="bottom", fill="x", pady=4, before=self.tree)
        self._controls()
        self._submit("review_candidates", self._candidates, item_ids=self.requested_ids,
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
        if self.closed:
            return
        self.loading_candidates = False
        self.reviewed_button.pack_forget()
        if error:
            self.message.set("无法读取审核任务：{}".format(error))
            self._candidate_notice("无法读取审核任务", str(error))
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
            if item_id in self.removed_ids or item_id in self.ids:
                continue
            self.ids.append(item_id)
            self.tree.insert("", "end", iid=item_id, values=(item_id, "识别中"), tags=("pending",))
            self._request_ocr(item_id, weight_jin_to_kg=getattr(self, "initial_weight_option", False))
        self.message.set("\n".join(str(e) for e in errors) if errors else (
            "正在后台读取和识别；可以切换任务。" if self.ids else "选中任务中没有需要审核的尺码截图。"))
        if not self.ids:
            remaining = [key for key in self.requested_ids if key not in self.removed_ids]
            if errors:
                self._candidate_notice("无法加载审核任务", "所选任务未能加入审核，请查看上方原因。")
            elif not remaining:
                self._candidate_notice("没有可审核的任务", "未选择任务，或所选任务已移出列表。")
            elif not self.include_reviewed:
                self._candidate_notice("所选尺码表已审核", "本次没有待审核的尺码表。可点击上方按钮查看或修改已审核内容。")
                self.reviewed_button.pack(anchor="w", pady=(4, 0))
            else:
                self._candidate_notice("没有可审核的尺码截图", "所选任务中没有可读取的尺码截图。")

    def _candidate_notice(self, heading, detail):
        self.heading.set(heading)
        self.photo = None
        self.preview_image = None
        self._preview_size = None
        self.preview.configure(image="", text=detail)
        self._controls()

    def view_reviewed(self):
        if (self.closed or self.loading_candidates or self.include_reviewed
                or self.ids or self.saving or self.invalidating):
            return
        remaining = [key for key in self.requested_ids if key not in self.removed_ids]
        self.reviewed_button.pack_forget()
        if not remaining:
            self._candidate_notice("没有可审核的任务", "所选任务已移出列表。")
            return
        self.include_reviewed = True
        self.loading_candidates = True
        self.initial_weight_option = bool(self.weight_option_getter())
        self._candidate_notice("正在读取已审核尺码表…", "图片预览将在后台读取后显示")
        self.message.set("正在读取任务；有效审核结果会直接加载。")
        self._submit("review_candidates", self._candidates, item_ids=remaining, include_reviewed=True)

    def delete_current(self):
        if self.closed or self.saving or self.invalidating or not self.current:
            return
        from tkinter import messagebox
        key = self.current
        if not messagebox.askyesno("删除任务", "将 1 个任务（{}）移出列表？未审核修改将丢弃；历史记录、原图和生成文件保留。".format(key), parent=self.window):
            return
        self.saving = True
        def removed(result, error):
            self.saving = False
            if self.closed:
                return
            self._controls()
            if error:
                self.message.set("任务未删除：{}".format(error))
                return
            self.remove_tasks([key])
            if self.on_saved:
                self.on_saved()
        self._submit("delete", removed, item_ids=[key])

    def remove_tasks(self, item_ids):
        """Forget archived tasks and invalidate every outstanding item callback."""
        removed = set(item_ids)
        self.removed_ids = getattr(self, "removed_ids", set()) | removed
        for key in removed:
            for mapping in (self.drafts, self.results, self.ocr_generations, self.ocr_requests, self.invalidate_errors):
                mapping.pop(key, None)
            self.invalidating.discard(key)
            self.invalidated.discard(key)
            if key in self.ids:
                self.ids.remove(key)
                self.tree.delete(key)
        if self.current in removed:
            self.current = self.ids[0] if self.ids else None
            if self.current:
                self.tree.selection_set(self.current)
            self._render()
            if not self.current:
                self.message.set("当前审核任务已移出列表。历史和素材保留。")
        if (not self.ids and not self.loading_candidates
                and not any(key not in self.removed_ids for key in self.requested_ids)):
            self.reviewed_button.pack_forget()
            self._candidate_notice("没有可审核的任务", "所选任务已移出列表。历史和素材保留。")

    def _busy(self, item_id):
        return item_id in getattr(self, "ocr_requests", {}) or item_id in self.invalidating

    def _request_ocr(self, item_id, force_ocr=False, **options):
        generation = self.ocr_generations.get(item_id, 0) + 1
        self.ocr_generations[item_id] = generation
        draft = getattr(self, "drafts", {}).get(item_id)
        revision = draft.revision if draft else None
        if not hasattr(self, "ocr_requests"):
            self.ocr_requests = {}
        self.ocr_requests[item_id] = (generation, draft, revision, force_ocr)
        self._submit("ocr", lambda data, exc: self._ocr_loaded(item_id, generation, data, exc),
                     item_id=item_id, force_ocr=force_ocr, **options)
        if getattr(self, "current", None) == item_id:
            self._render()

    def _ocr_loaded(self, item_id, generation, result, error):
        if self.closed or self.ocr_generations.get(item_id) != generation:
            return
        request = self.ocr_requests.pop(item_id, None)
        if request:
            _, draft, revision, force = request
            current = getattr(self, "drafts", {}).get(item_id)
            if current is not draft or (draft and draft.revision != revision):
                if getattr(self, "current", None) == item_id:
                    self._render()
                return
            if result and str(result.get("item_id", item_id)) != item_id:
                error = ValueError("识别结果宝贝身份不匹配")
            if not error and result and force:
                result = dict(result, approved=False)
        self._loaded(item_id, result, error)
        if request and request[3] and not error and item_id in getattr(self, "drafts", {}):
            self.drafts[item_id].modified = True

    def _loaded(self, item_id, result, error):
        if error:
            self.tree.item(item_id, values=(item_id, "识别失败"), tags=("error",))
            if item_id not in self.drafts:
                self.results[item_id] = {"error": str(error)}
            self.message.set("{}：{}".format(item_id, error))
            if self.current is None:
                self.current = item_id
                self.tree.selection_set(item_id)
            if self.current == item_id:
                self._render()
            self.message.set("{}：{}".format(item_id, error))
            return
        self.results[item_id] = result
        self.drafts[item_id] = ReviewDraft.from_result(result)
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
        self.selected_cell = None
        self.selection_text.set("点击单元格选中行和列；点击列头只选中列。")
        for child in self.chart_holder.winfo_children():
            child.destroy()
        self.entries = []
        self.photo = None
        self.preview_image = None
        self._preview_size = None
        if self.current is None:
            self._candidate_notice("没有可审核的任务", "当前审核列表已空。")
            return
        self.preview.configure(image="", text="正在后台识别…")
        self.heading.set("宝贝ID：{}".format(self.current or ""))
        if self.current not in self.drafts:
            result = self.results.get(self.current, {})
            self.message.set(result.get("error", "请等待后台识别完成。"))
            if result.get("error"):
                self.preview.configure(text="识别失败：{}".format(result["error"]))
            self._controls()
            return
        result = self.results[self.current]
        preview_png = result.get("preview_png")
        if preview_png:
            try:
                from PIL import Image
                with Image.open(BytesIO(preview_png)) as source:
                    self.preview_image = source.copy()
                self._fit_preview()
            except (OSError, ValueError, self.tk.TclError) as exc:
                self.preview.configure(text="预览无法显示：{}".format(exc))
        else:
            self.preview.configure(text=result.get("preview_error", "截图没有预览，请检查文件"))
        draft = self.drafts[self.current]
        processing = draft.processing
        self.weight_text.set("体重已换算为 kg，手工修改请填 kg" if processing and processing.get("weight_jin_to_kg") else
                             ("历史审核未记录体重单位；请核对原图。" if processing is None else "本结果未执行体重斤→kg换算。"))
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
                entry.bind("<FocusIn>", lambda _e, key=draft.item_id, row=r, col=c:
                           self._select_cell(key, row, col))
                entry.bind("<Button-1>", lambda _e, key=draft.item_id, row=r, col=c:
                           self._select_cell(key, row, col))
                variable.trace_add("write", lambda *_args, key=draft.item_id, row=r, col=c, var=variable:
                                   self._edit(key, row, col, var.get()))
        self._rendering = False
        self._controls()
        self.message.set("已审核；任何修改都需要重新审核。" if draft.approved else
                         "请逐格核对。列头只能用 1–4 个汉字，第一列为「尺寸」，尺码不能为空或重复。")

    def _fit_preview(self, _event=None):
        if self.closed or self.preview_image is None:
            return
        size = max(1, self.preview.winfo_width()), max(1, self.preview.winfo_height())
        if size == self._preview_size:
            return
        from PIL import Image, ImageTk
        try:
            display = self.preview_image.copy()
            display.thumbnail(size, Image.Resampling.LANCZOS)
            self.photo = ImageTk.PhotoImage(display, master=self.window)
            self.preview.configure(image=self.photo, text="")
            self._preview_size = size
        except (OSError, ValueError, self.tk.TclError) as exc:
            self.preview_image = None
            self.photo = None
            self.preview.configure(image="", text="预览无法显示：{}".format(exc))

    def _controls(self):
        busy = self.saving or self._busy(self.current)
        editable = not busy and self.current in self.drafts
        for entry in self.entries:
            entry.configure(state="normal" if editable else "disabled")
        self.approve_button.configure(state="normal" if editable else "disabled")
        self.reload_button.configure(state="disabled" if busy or not self.current else "normal")
        for name in ("crop_button", "full_button"):
            button = getattr(self, name, None)
            if button is not None:
                disabled = not editable if name == "crop_button" else busy or not self.current
                button.configure(state="disabled" if disabled else "normal")
        for button in self.edit_buttons.winfo_children():
            button.configure(state="normal" if editable else "disabled")

    def _ensure_invalidated(self, draft, was_approved):
        if not was_approved or draft.item_id in self.invalidating:
            return
        self.invalidating.add(draft.item_id)
        if hasattr(self, "entries") and self.current == draft.item_id:
            self._controls()
        self._submit("invalidate_review", lambda result, error, key=draft.item_id: self._invalidated(key, error, result),
                     item_id=draft.item_id, screenshot_sha256=draft.screenshot_sha256,
                     **({"review_identity": draft.review_identity} if draft.review_identity is not None else {}))

    def _invalidated(self, item_id, error, result=None):
        self.invalidating.discard(item_id)
        if hasattr(self, "entries") and self.current == item_id:
            self._controls()
        if error:
            self.invalidate_errors[item_id] = str(error)
            self.message.set("原审核结果未能作废，请勿运行此链接：{}".format(error))
        else:
            if result and "review_identity" in result and item_id in self.drafts:
                self.drafts[item_id].review_identity = copy.deepcopy(result["review_identity"])
            self.invalidated.add(item_id)
            self.invalidate_errors.pop(item_id, None)
            if self.on_saved:
                self.on_saved()

    def _edit(self, item_id, row, column, value):
        if self._rendering or self.saving or self._busy(item_id):
            return
        draft = self.drafts[item_id]
        was_approved = draft.approved
        if draft.set_cell(row, column, value):
            self._ensure_invalidated(draft, was_approved)
            self._row(item_id)
            self.message.set("内容已修改，需要重新核对并点「审核通过，下一个」。")

    def _select_cell(self, item_id, row, column):
        if item_id != self.current or self.saving or self._busy(item_id):
            return
        self.selected_cell = (item_id, row, column)
        if hasattr(self, "selection_text"):
            self.selection_text.set("已选中：{}，第 {} 列{}".format(
                "列头" if row == -1 else "第 {} 行".format(row + 1), column + 1,
                "（尺寸列不可删除）" if column == 0 else ""))

    def _structure(self, method):
        if self.saving or self.current not in self.drafts or self._busy(self.current):
            return
        draft = self.drafts[self.current]
        args = ()
        if method in ("remove_last_row", "remove_last_column"):
            method, index = (("delete_row", len(draft.rows) - 1) if method == "remove_last_row"
                             else ("delete_column", len(draft.headers) - 1))
            args = (index,)
        elif method in ("delete_row", "delete_column"):
            selected = getattr(self, "selected_cell", None)
            if not selected or selected[0] != self.current:
                self.message.set("请先点击单元格，选中要删除的行或列。")
                return
            args = (selected[1] if method == "delete_row" else selected[2],)
        if method in ("delete_row", "delete_column"):
            index = args[0]
            if method == "delete_column" and index == 0:
                self.message.set("尺寸列不可删除。")
                return
            length = len(draft.rows) if method == "delete_row" else len(draft.headers)
            if not 0 <= index < length:
                self.message.set("请选中有效的数据行或列，列头行不可删除。")
                return
            from tkinter import messagebox
            if not messagebox.askyesno("确认删除", "删除第 {} {}？可用「撤销删除」恢复。".format(
                    index + 1, "行" if method == "delete_row" else "列"), parent=self.window):
                return
        was_approved, revision = draft.approved, draft.revision
        cleared_undo = method in ("add_row", "add_column") and bool(draft.undo_stack)
        getattr(draft, method)(*args)
        if draft.revision == revision:
            return
        self.selected_cell = None
        self._ensure_invalidated(draft, was_approved)
        self._row(self.current)
        self._render()
        if cleared_undo:
            self.message.set("已新增行或列；之前的删除撤销记录已清空。")

    def previous(self):
        if not self.ids or self.saving:
            return
        current = self.ids.index(self.current) if self.current in self.ids else 0
        self.tree.selection_set(self.ids[max(0, current - 1)])
        self._select()

    def approve(self):
        if self.saving or self.current not in self.drafts:
            return
        if self._busy(self.current):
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
                     self._saved(key, revision, error, result), **payload)

    def _saved(self, item_id, revision, error, result=None):
        if self.closed:
            return
        self.saving = False
        for entry in self.entries:
            entry.configure(state="normal")
        self.approve_button.configure(state="normal")
        if error:
            self.message.set("审核未保存：{}。若保存期间截图或磁盘审核身份已变化，请关闭后重新打开审核，再重新识别。".format(error))
            return
        if result and "review_identity" in result:
            self.drafts[item_id].review_identity = copy.deepcopy(result["review_identity"])
        if not self.drafts[item_id].mark_saved(revision):
            self.message.set("保存后内容已变化，请重新审核。")
            return
        self._row(item_id)
        if self.on_saved:
            self.on_saved()
        remaining = [key for key in self.ids if key in self.drafts and not self.drafts[key].approved]
        if remaining:
            self.tree.selection_set(remaining[0])
            self._select()
        else:
            self.message.set("当前已识别的任务审核完成。关闭后请重新预检。")

    def open_crop(self):
        if self.closed or self.saving or self._busy(self.current) or self.current not in self.drafts:
            return
        from toolbox.gui.crop_dialog import open_crop_dialog
        key, draft, result = self.current, self.drafts[self.current], self.results[self.current]
        revision = draft.revision
        if not result.get("source_preview_png") or not result.get("image_size"):
            self.message.set("原图预览不可用，请先重新识别。")
            return

        def apply(box):
            if (self.closed or self.current != key or self.drafts.get(key) is not draft
                    or self.results.get(key) is not result or draft.revision != revision
                    or self.saving or self._busy(key)):
                return False
            return self.reload_current(crop_box=box) is True

        return open_crop_dialog(self.window, result["source_preview_png"], result["image_size"],
                                initial_box=(draft.processing or {}).get("crop_box"), on_apply=apply)

    def reload_current(self, **options):
        if not self.current or self.saving or self._busy(self.current):
            return
        key = self.current
        draft = self.drafts.get(key)
        options = dict(options)
        options.setdefault("crop_box", copy.deepcopy((draft.processing or {}).get("crop_box")) if draft else None)
        options["weight_jin_to_kg"] = bool(getattr(self, "weight_option_getter", lambda: False)())
        if draft and draft.modified:
            from tkinter import messagebox
            if not messagebox.askyesno("重新识别", "重新识别会丢弃当前未审核的修改，是否继续？", parent=self.window):
                return
        if draft:
            self.invalidating.add(key)
            revision = draft.revision
            self._submit("invalidate_review", lambda result, error:
                         self._reload_invalidated(key, draft, revision, options, result, error),
                         item_id=key, screenshot_sha256=draft.screenshot_sha256,
                         allow_source_changed=True, review_identity=draft.review_identity)
            self._render()
        else:
            self._request_ocr(key, force_ocr=True, **options)
        return True

    def _reload_invalidated(self, key, draft, revision, options, result, error):
        if self.closed or key in getattr(self, "removed_ids", set()):
            return
        self._invalidated(key, error, result)
        if error:
            if self.current == key:
                self._render()
            self.message.set("原审核结果未能作废，请勿运行此链接：{}".format(error))
            return
        draft.approved = False
        self._row(key)
        if self.drafts.get(key) is draft and draft.revision == revision:
            self._request_ocr(key, force_ocr=True, **options)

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
