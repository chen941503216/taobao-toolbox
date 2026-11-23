"""Tk 控件与后台服务的薄连接；所有文件处理及写入都发往服务。"""
import argparse
import ctypes
import os
from concurrent.futures import Future, TimeoutError
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Lock
import webbrowser
import tkinter as tk
from tkinter import filedialog, font, messagebox, simpledialog, ttk

from toolbox.engine.plan import PRESETS, default_plan, preset_plan, PlanError
from toolbox.gui.presentation import (
    ATTENTION_HELP, attention_rows, confirmation_text, filter_tasks, form_to_plan,
    plan_to_form, task_row, validate_attention_action,
    import_result_text, pacing_warnings, PACING_FIELDS,
    EventLogFormatter, batch_result_text, recent_event_lines, run_status_text,
    PRECHECK_FILTER_LABELS, precheck_groups, SMART_DISCOUNT_LABELS,
)
from toolbox.gui.mode_policy import (
    REAL_MODE_CONFIRMATION, mode_identity, filter_real_plan, validate_mode_plan,
    browser_form, selfcheck_text, attention_message, is_pre_submit_attention, load_confirmation_chart,
)
from toolbox.gui.reader import GuiReader
from toolbox.models import MODULE_LABELS, MODULE_ORDER, STATUS_LABELS, parse_expected_modules

MODES = {"逐品确认": "confirm", "演练（不提交）": "dry", "自动": "auto"}
SCOPES = {"全部": "all", "选中的链接": "selected", "失败的链接": "failed", "未完成的链接": "unfinished"}
FILTERS = {"全部": "all", "失败": "failed", "待人工": "attention", "未完成": "unfinished"}
SCENARIOS = {"正常成功": "success", "提交前验证码": "captcha", "平台要求补必填项": "mandatory_fields", "提交后回读不一致": "readback_mismatch"}
COLORS = {"attention": "#a63f00", "failed": "#b42318", "invalid": "#b42318", "done": "#167044", "pending": "#27465a", "skipped": "#667085", "no_material": "#667085"}


def configure_display(root):
    available = set(font.families(root))
    preferred = ("Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Heiti SC", "Noto Sans CJK SC")
    family = next((name for name in preferred if name in available), "TkDefaultFont")
    if family != "TkDefaultFont":
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            font.nametofont(name).configure(family=family, size=10)
    ttk.Style(root).configure("Treeview", rowheight=29)


def enable_dpi():
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except (AttributeError, OSError):
                pass


def text_box(parent, height=8):
    frame = ttk.Frame(parent)
    box = tk.Text(frame, height=height, wrap="word", state="disabled")
    scroll = ttk.Scrollbar(frame, command=box.yview)
    box.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    box.pack(fill="both", expand=True)
    frame.pack(fill="both", expand=True, pady=5)
    return box


def set_text(widget, text):
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("end", text)
    widget.configure(state="disabled")


def table(parent, columns, height=10):
    frame = ttk.Frame(parent)
    tree = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings", selectmode="extended", height=height)
    for key, label, width in columns:
        tree.heading(key, text=label)
        tree.column(key, width=width, minwidth=55)
    vertical = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    horizontal = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
    tree.grid(row=0, column=0, sticky="nsew")
    vertical.grid(row=0, column=1, sticky="ns")
    horizontal.grid(row=1, column=0, sticky="ew")
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(0, weight=1)
    frame.pack(fill="both", expand=True, pady=5)
    for tag, color in COLORS.items():
        tree.tag_configure(tag, foreground=color)
    return tree


class ToolboxApp:
    def __init__(self, root, service, *, initial_ready=None):
        self.root, self.service = root, service
        self.reader = None
        self.pending = []
        self.snapshot = {"tasks": [], "modules": [], "latest": [], "unresolved": {}}
        self.running = False
        self.closing = False
        self.close_future = None
        self.close_settings_future = None
        self.receipt = None
        self.receipt_context = None
        self.review_window = None
        self.pending_review_ids = []
        self.pending_reviews_state = "unknown"
        self._pending_reviews_inflight = False
        self._pending_reviews_dirty = False
        self._pending_reviews_seq = 0
        self._pending_reviews_open_after = False
        self._pending_reviews_futures = {}
        self.last_run_id = None
        self.last_run_attempt_seq = 0
        self.last_run_scope_label = None
        self.last_run_selected_ids = []
        self.weight_jin_to_kg = tk.BooleanVar(master=root, value=False)
        self.confirm_window = None
        self.confirm_request_id = None
        self.current_run = None
        self.report_path = None
        self.processed = set()
        self.log_formatter = EventLogFormatter()
        self.last_root = ""
        self.settings = {}
        self.driver_mode = "fake"
        self.confirmed_shop = ""
        self.shop = None
        self.shops = []
        self.capability_states = {}
        self.registry_error = ""
        self.mode_switching = False
        self.task_windows = []
        root.title("淘宝链接优化工具 · 模拟模式")
        root.geometry("1240x850")
        root.minsize(960, 660)
        configure_display(root)
        self.banner_frame = tk.Frame(root, background="#fff2cc")
        self.banner_frame.pack(fill="x")
        self.mode_banner = tk.Label(self.banner_frame, text="模拟模式：不会操作真实店铺", background="#fff2cc", foreground="#754500",
                                    anchor="w", padx=16, pady=10, font=font.nametofont("TkHeadingFont"))
        self.mode_banner.pack(side="left", fill="x", expand=True)
        self.mode_switch_button = ttk.Button(self.banner_frame, text="切换到真实模式", command=self.quick_switch_mode)
        self.mode_switch_button.pack(side="right", padx=12, pady=6)
        self.shop_bar = ttk.Frame(root, padding=(12, 6))
        ttk.Label(self.shop_bar, text="当前店铺空间").pack(side="left")
        self.shop_var = tk.StringVar()
        self.shop_combo = ttk.Combobox(self.shop_bar, textvariable=self.shop_var, state="readonly", width=24)
        self.shop_combo.pack(side="left", padx=8)
        self.shop_combo.bind("<<ComboboxSelected>>", lambda event: self.switch_shop())
        self.shop_add_button = ttk.Button(self.shop_bar, text="新增店铺", command=self.create_shop)
        self.shop_add_button.pack(side="left", padx=4)
        self.shop_rename_button = ttk.Button(self.shop_bar, text="重命名空间", command=self.rename_shop)
        self.shop_rename_button.pack(side="left", padx=4)
        self.shop_binding = tk.StringVar()
        ttk.Label(self.shop_bar, textvariable=self.shop_binding).pack(side="left", padx=8)
        self.guide_bar = ttk.Frame(root, padding=(12, 4))
        self.guide_bar.pack(fill="x")
        ttk.Button(self.guide_bar, text="① 整理素材 & 审尺码", command=lambda: self.notebook.select(self.tabs["任务"])).pack(side="left", padx=(0, 4))
        ttk.Button(self.guide_bar, text="② 选内容 & 检查", command=lambda: self.notebook.select(self.tabs["方案"])).pack(side="left", padx=(0, 4))
        ttk.Button(self.guide_bar, text="③ 运行 & 验收", command=lambda: self.notebook.select(self.tabs["运行"])).pack(side="left", padx=(0, 10))
        self.guide_hint_var = tk.StringVar(value="第 1 步：点「① 打开素材整理台」整理图并就地审尺码")
        ttk.Label(self.guide_bar, textvariable=self.guide_hint_var, foreground="#43546b").pack(side="left", fill="x", expand=True)
        self.guide_review_btn = ttk.Button(self.guide_bar, text="一键审核待审尺码", command=self.open_pending_review)
        self.guide_attention_btn = ttk.Button(self.guide_bar, text="处理待人工", command=lambda: self.notebook.select(self.tabs["待人工"]))
        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=8)
        self.tabs = {}
        for name in ("任务", "方案", "预检", "运行", "待人工", "设置"):
            frame = ttk.Frame(self.notebook, padding=12)
            self.tabs[name] = frame
            self.notebook.add(frame, text=name)
        self.status = tk.StringVar(value="正在准备本地数据…")
        ttk.Label(root, textvariable=self.status, anchor="w", padding=8).pack(fill="x")
        self._build_tasks()
        self._build_plan()
        self._build_precheck()
        self._build_run()
        self._build_attention()
        self._build_settings()
        self._load_form(default_plan())
        root.protocol("WM_DELETE_WINDOW", self.request_close)
        self.pending.append((initial_ready or service.ready, self._ready, "初始化"))
        self.poll_id = root.after(80, self._poll)

    def _send(self, command, callback=None, **kwargs):
        if self.closing:
            return
        future = self.service.submit(command, **kwargs)
        self.pending.append((future, callback or (lambda result: self.refresh()), command))
        return future

    def _error(self, error):
        self.status.set(str(error))
        if not self.closing:
            messagebox.showerror("操作未完成", str(error), parent=self.root)

    def _ready(self, result):
        self.driver_mode = result.get("driver", "fake")
        self._shops_loaded(result)
        self.reader = GuiReader(result.get("db_path", self.service.db_path), require_real=self.driver_mode == "real")
        self._update_mode_view()
        self.refresh()
        self._send("capabilities", self._capabilities_loaded)
        self._send("settings_get", self._restore_settings)
        self._send("plan_list", self._plans_loaded)
        self.status.set("已准备好，请添加任务并预检。")

    def _poll(self):
        pending, self.pending = self.pending, []
        for future, callback, command in pending:
            if not future.done():
                self.pending.append((future, callback, command))
                continue
            meta = getattr(self, "_pending_reviews_futures", {}).pop(future, None) if command == "pending_reviews" else None
            try:
                callback(future.result())
            except Exception as exc:
                if command == "pending_reviews":
                    if meta is None or meta[0] != getattr(self, "_pending_reviews_seq", 0) or meta[1] != self._space_key():
                        continue
                    self._pending_reviews_inflight = False
                    if getattr(self, "pending_reviews_state", "unknown") == "loading":
                        self.pending_reviews_state = "unknown"
                    open_after = getattr(self, "_pending_reviews_open_after", False)
                    self._pending_reviews_open_after = False
                    if getattr(self, "_pending_reviews_dirty", False) and not getattr(self, "closing", False):
                        self._pending_reviews_dirty = False
                        self._request_pending_reviews(open_after=open_after)
                    elif open_after:
                        self._error(exc)
                    else:
                        self.status.set("待审核尺码表检查失败：" + str(exc))
                    continue
                if command == "delete":
                    review = getattr(self, "review_window", None)
                    if review and not review.closed:
                        review.saving = False
                        review._controls()
                if command == "start":
                    self.running = False
                if command in ("mode_switch", "shop_switch"):
                    self.mode_switching = False
                    self.driver_var.set(getattr(self, "driver_mode", "fake"))
                    self._shops_loaded({})
                self._shop_controls()
                self._error(exc)
        for _ in range(150):
            try:
                event = self.service.events.get_nowait()
            except Empty:
                break
            try:
                self._event(event)
            except Exception as exc:
                # 一条展示事件出错也继续轮询，停止和安全退出仍要有响应。
                self._error(exc)
        if self.closing and self.close_settings_future is not None and self.close_settings_future.done():
            try:
                self.close_settings_future.result()
            except Exception as exc:
                messagebox.showwarning("设置未保存", str(exc), parent=self.root)
            self.close_settings_future = None
            self.close_future = self.service.close()
        if self.closing and self.close_future is not None and self.close_future.done():
            try:
                self.close_future.result()
            except Exception as exc:
                if self.service.is_closed:
                    messagebox.showwarning("已退出后台服务", "后台服务已结束：{}".format(exc), parent=self.root)
                    if self.reader:
                        self.reader.close()
                    self.root.destroy()
                    return
                self.closing = False
                self.close_future = None
                self._error(exc)
            else:
                if self.reader:
                    self.reader.close()
                self.root.destroy()
                return
        self.poll_id = self.root.after(80, self._poll)

    def _build_tasks(self):
        tab = self.tabs["任务"]
        self.task_mode_var = tk.StringVar(value=mode_identity("fake")["tasks"])
        ttk.Label(tab, textvariable=self.task_mode_var).pack(anchor="w", pady=(0, 6))
        organizer_bar = ttk.Frame(tab)
        organizer_bar.pack(fill="x", pady=(0, 6))
        ttk.Button(organizer_bar, text="① 打开素材整理台", command=self.open_organizer).pack(side="left", padx=(0, 6))
        ttk.Button(organizer_bar, text="换一个素材目录", command=lambda: self.open_organizer(reselect=True)).pack(side="left", padx=(0, 6))
        self.quick_review_button = ttk.Button(organizer_bar, text="② 一键审核待审尺码表", command=self.open_pending_review)
        self.quick_review_button.pack(side="left", padx=(0, 6))
        ttk.Button(organizer_bar, text="下一步：去选更换内容 →", command=lambda: self.notebook.select(self.tabs["方案"])).pack(side="right")
        bar = ttk.Frame(tab)
        bar.pack(fill="x")
        for label, callback in (("扫描素材根目录", self.scan), ("导入表格", self.import_table), ("手动添加", self.add_task), ("导入商品索引", self.import_catalog), ("删除所选任务", self.delete_tasks), ("刷新", self.refresh)):
            ttk.Button(bar, text=label, command=callback).pack(side="left", padx=(0, 6))
        self.filter_var = tk.StringVar(value="全部")
        combo = ttk.Combobox(bar, textvariable=self.filter_var, values=list(FILTERS), state="readonly", width=9)
        combo.pack(side="right")
        ttk.Label(bar, text="筛选").pack(side="right", padx=(8, 5))
        combo.bind("<<ComboboxSelected>>", lambda event: self.refresh())
        ttk.Label(tab, text="平时只用点上方「① 打开素材整理台」（整理台内也可直接识别和核对尺码表）；同步后会自动刷新。双击表格行可看详情。").pack(anchor="w", pady=5)
        columns = [("item_id", "宝贝ID", 140), ("note", "备注", 110)]
        columns += [(m, MODULE_LABELS[m], 92) for m in MODULE_ORDER]
        columns += [("latest", "最近结果", 230)]
        self.tasks_tree = table(tab, columns, 12)
        self.tasks_tree.bind("<Double-1>", lambda event: self.show_detail())
        self.tasks_tree.bind("<<TreeviewSelect>>", self._selection_changed)
        self.last_selection = ()
        buttons = ttk.Frame(tab)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="全选", command=self.select_all_tasks).pack(side="left", padx=4)
        ttk.Button(buttons, text="清空任务", command=self.clear_tasks).pack(side="left", padx=4)
        ttk.Button(buttons, text="查看所选详情", command=self.show_detail).pack(side="left")
        ttk.Button(buttons, text="批量审核所选尺码表", command=lambda: self.open_review(False)).pack(side="left", padx=6)
        ttk.Button(buttons, text="修改已审核尺码表", command=lambda: self.open_review(True)).pack(side="left")
        ttk.Checkbutton(tab, text="体重斤→kg（÷2）；仅用于下一次识别", variable=self.weight_jin_to_kg).pack(anchor="w", pady=4)
        self.import_log = text_box(tab, 6)
        set_text(self.import_log, "导入时会在此列出无法识别的目录和错误。任务删除只移出列表，历史记录保留。")

    def selected_ids(self):
        return list(self.tasks_tree.selection())

    def _selection_changed(self, event=None):
        selection = tuple(sorted(self.selected_ids()))
        if selection != self.last_selection:
            self.last_selection = selection
            if hasattr(self, "scope_var") and self.scope_var.get() == "选中的链接":
                self._invalidate()

    def _idle(self):
        if self.running or getattr(self, "mode_switching", False):
            self._error("正在运行或切换模式，请先等待安全收尾。")
            return False
        return True

    def scan(self):
        if not self._idle():
            return
        path = filedialog.askdirectory(parent=self.root, title="选择每个链接文件夹所在的素材根目录", initialdir=self.last_root or None)
        if path:
            self.last_root = path
            self._send("scan", self._imported, root=path)

    def import_table(self):
        if self._idle():
            path = filedialog.askopenfilename(parent=self.root, title="表头为 宝贝ID、素材目录", filetypes=[("任务表", "*.xlsx *.csv")])
            if path:
                self._send("import", self._imported, path=path)

    def open_organizer(self, reselect=False, *, root_override=None, folder=None, item_id=None, module=None):
        if not self._idle():
            return
        path = root_override or self.last_root or self.settings.get("material_root", "")
        if reselect or not path or not Path(path).is_dir():
            path = filedialog.askdirectory(parent=self.root, title="选择素材整理根目录", initialdir=path or None)
        if path:
            self.last_root = path
            kwargs = {"root": path}
            if folder:
                kwargs["folder"] = folder
            if item_id:
                kwargs["item_id"] = item_id
            if module:
                kwargs["module"] = module
            self._send("open_organizer", lambda result: self.status.set("素材整理台已打开；点「完成整理，同步到桌面」后会自动刷新任务列表"), **kwargs)

    def _organizer_root_for_task(self, task):
        configured = getattr(self, "last_root", "") or getattr(self, "settings", {}).get("material_root", "")
        mat_dir = Path(task.material_dir)
        if configured:
            cfg_path = Path(configured)
            if cfg_path == mat_dir or cfg_path == mat_dir.parent:
                return configured
            try:
                mat_dir.relative_to(cfg_path)
                return configured
            except ValueError:
                pass
        if mat_dir.parent.is_dir():
            return str(mat_dir.parent)
        return configured

    def open_organizer_for_task(self, task_or_id, module=None):
        if isinstance(task_or_id, str):
            tasks = getattr(self, "snapshot", {}).get("tasks", [])
            task = next((t for t in tasks if t.item_id == task_or_id), None)
        else:
            task = task_or_id
        if task is None:
            return self.open_organizer()
        root_path = self._organizer_root_for_task(task)
        selected_module = module if module in MODULE_ORDER else None
        return self.open_organizer(
            root_override=root_path,
            folder=Path(task.material_dir).name,
            item_id=str(task.item_id),
            module=selected_module,
        )

    def open_organizer_from_precheck(self):
        node_targets = getattr(self, "precheck_node_targets", {})
        tree = getattr(self, "precheck_tree", None)
        selected = list(tree.selection()) if tree is not None else []
        result = getattr(self, "precheck_result", None) or {}
        rows = result.get("rows", [])
        if len(selected) == 1 and selected[0] in node_targets:
            target_id, target_mod = node_targets[selected[0]]
            if not target_mod:
                first_bad = next((r for r in rows if r.get("item_id") == target_id and r.get("status") == "invalid"), None)
                target_mod = first_bad.get("module") if first_bad else None
            return self.open_organizer_for_task(target_id, target_mod)
        non_chart_bad = next(
            (r for r in rows if r.get("status") == "invalid"
             and not (r.get("module") == "size_chart"
                      and any(w in "；".join(str(x) for x in r.get("reasons", [])) for w in ("没有审核结果", "尚未审核", "未审核", "重新审核")))),
            None,
        )
        first_bad = non_chart_bad or next((r for r in rows if r.get("status") == "invalid"), None)
        if first_bad:
            return self.open_organizer_for_task(first_bad["item_id"], first_bad.get("module"))
        return self.open_organizer()

    def import_catalog(self):
        if not self._idle():
            return
        path = filedialog.askopenfilename(parent=self.root, title="导入当前空间商品索引", filetypes=[("商品索引", "*.csv *.xlsx")])
        if path:
            def imported(result):
                self.status.set("商品索引已导入 {} 条".format(result["imported"]))
                set_text(self.import_log, "\n".join(result["warnings"]) or "商品索引导入完成，整理台刷新后可匹配。")
            self._send("catalog_import", imported, path=path)

    def _imported(self, result):
        set_text(self.import_log, import_result_text(result))
        self._invalidate()
        self.refresh()

    def add_task(self):
        if not self._idle():
            return
        item_id = simpledialog.askstring("手动添加", "宝贝ID（至少9位纯数字）", parent=self.root)
        if not item_id:
            return
        path = filedialog.askdirectory(parent=self.root, title="选择这个链接的素材目录")
        if not path:
            return
        note = simpledialog.askstring("备注", "可留空", parent=self.root)
        self._send("add", self._changed, item_id=item_id.strip(), material_dir=path, note=note or "")

    def select_all_tasks(self):
        if not self._idle():
            return
        ids = self.tasks_tree.get_children()
        if ids and messagebox.askyesno("全选任务", "选中当前筛选可见的 {} 个任务？".format(len(ids)), parent=self.root):
            self.tasks_tree.selection_set(ids)

    def clear_tasks(self):
        self._delete_tasks([task.item_id for task in self.snapshot["tasks"]], "清空任务")

    def delete_tasks(self):
        self._delete_tasks(self.selected_ids(), "删除任务")

    def _delete_tasks(self, ids, title):
        if not self._idle():
            return
        review = getattr(self, "review_window", None)
        if review and not review.closed and (review.saving or review.invalidating):
            self._error("正在保存审核状态，请完成后再删除任务。")
            return
        if not ids:
            self._error("请先选中要删除的任务。")
            return
        if messagebox.askyesno(title, "将 {} 个任务移出当前模式列表？历史记录、原图和生成文件保留。".format(len(ids)), parent=self.root):
            if review and not review.closed:
                review.saving = True
            def removed(result):
                if review and not review.closed:
                    review.saving = False
                    review.remove_tasks(ids)
                    review._controls()
                self._changed(result)
            self._send("delete", removed, item_ids=ids)

    def _changed(self, result=None):
        self._invalidate()
        self.refresh()

    def refresh(self):
        if self.reader is None:
            return
        self.snapshot = self.reader.snapshot()
        selected = self.selected_ids()
        self.tasks_tree.delete(*self.tasks_tree.get_children())
        ignored_runs = frozenset(self.snapshot.get("ignored_run_ids") or ())
        tasks = filter_tasks(
            self.snapshot["tasks"],
            self.snapshot["modules"],
            self.snapshot["latest"],
            mode=FILTERS[self.filter_var.get()],
            unresolved=self.snapshot["unresolved"],
            unknown_stage=self.snapshot.get("unknown_stage"),
            ignored_run_ids=ignored_runs,
        )
        latest = {row["item_id"]: row for row in self.snapshot["latest"]}
        unknown_stage_opt = self.snapshot.get("unknown_stage")
        unknown_stage = unknown_stage_opt or {}
        for task in tasks:
            row = task_row(
                task,
                self.snapshot["modules"],
                latest.get(task.item_id),
                stage_unknown=(task.item_id in unknown_stage) if unknown_stage_opt is not None else None,
                ignored_run_ids=ignored_runs,
            )
            if task.item_id in self.snapshot["unresolved"] or task.item_id in unknown_stage:
                row["tag"] = "attention"
            self.tasks_tree.insert("", "end", iid=task.item_id, values=row["values"], tags=(row["tag"],))
        self.tasks_tree.selection_set([item for item in selected if self.tasks_tree.exists(item)])
        self._refresh_attention()
        runs = self.reader.runs()
        self.runs_by_id = {r["run_id"]: r for r in runs}
        self.runs_combo.configure(values=list(self.runs_by_id))
        if runs and not self.current_run:
            self.run_var.set(runs[0]["run_id"])
            self.select_report()
        if (hasattr(self, "quick_review_button") and hasattr(self, "service")
                and self.service is not None and not getattr(self, "closing", False)):
            self._request_pending_reviews()
        self._update_guide_bar()

    def _space_key(self):
        service = getattr(self, "service", None)
        data_path = str(getattr(service, "data_path", "")) if service is not None else ""
        active_shop = ((getattr(self, "shop", None) or {}).get("shop_id")
                       or getattr(self, "settings", {}).get("active_shop_id")
                       or (getattr(service, "active_shop_id", "") if service is not None else ""))
        return [getattr(self, "driver_mode", "fake"), active_shop or "", data_path]

    def _request_pending_reviews(self, open_after=False):
        if open_after:
            self._pending_reviews_open_after = True
        if getattr(self, "_pending_reviews_inflight", False):
            self._pending_reviews_dirty = True
            return
        self._pending_reviews_inflight = True
        self._pending_reviews_dirty = False
        if getattr(self, "pending_reviews_state", "unknown") == "unknown":
            self.pending_reviews_state = "loading"
        seq = getattr(self, "_pending_reviews_seq", 0) + 1
        self._pending_reviews_seq = seq
        expected_space = self._space_key()
        future = self._send("pending_reviews", lambda result, s=seq, sk=expected_space: self._pending_reviews_loaded(result, s, sk))
        if future is not None:
            if not hasattr(self, "_pending_reviews_futures"):
                self._pending_reviews_futures = {}
            self._pending_reviews_futures[future] = (seq, expected_space)

    def _pending_reviews_loaded(self, result, seq=None, space_key=None):
        if seq is not None and seq != getattr(self, "_pending_reviews_seq", 0):
            return
        if space_key is not None and space_key != self._space_key():
            return
        result_space = (result or {}).get("space_key")
        if result_space is not None and list(result_space) != self._space_key():
            return
        self._pending_reviews_inflight = False
        open_after = getattr(self, "_pending_reviews_open_after", False)
        self._pending_reviews_open_after = False
        self.pending_review_ids = list((result or {}).get("item_ids", []))
        self.pending_reviews_state = "loaded"
        if hasattr(self, "quick_review_button"):
            count = len(self.pending_review_ids)
            self.quick_review_button.configure(text="② 一键审核待审尺码表 ({})".format(count) if count else "② 一键审核待审尺码表")
        self._update_guide_bar()
        if getattr(self, "_pending_reviews_dirty", False) and not getattr(self, "closing", False):
            self._pending_reviews_dirty = False
            self._request_pending_reviews(open_after=open_after)
            return
        if open_after:
            self.open_pending_review()

    def _update_guide_bar(self):
        if not hasattr(self, "guide_bar"):
            return
        pending_reviews = list(getattr(self, "pending_review_ids", []))
        attention_count = len(getattr(self, "attention_by_id", {}))
        task_count = len(getattr(self, "snapshot", {}).get("tasks", []))
        summary = (getattr(self, "precheck_result", None) or {}).get("summary") or {}
        if attention_count:
            self.guide_hint_var.set("当前有 {} 条待人工记录需要核对，请点右侧按钮查看操作指引。".format(attention_count))
        elif pending_reviews:
            self.guide_hint_var.set("还有 {} 个尺码表待审核，点右侧「一键审核」或直接在整理台核对。".format(len(pending_reviews)))
        elif not task_count:
            self.guide_hint_var.set("第 1 步：点「① 打开素材整理台」整理图，再同步到桌面端。")
        elif getattr(self, "pending_reviews_state", "unknown") == "loading":
            self.guide_hint_var.set("正在后台检查待审核尺码表，请稍候；也可先去方案页选要更换的内容。")
        elif not getattr(self, "receipt", None):
            self.guide_hint_var.set("已有 {} 个任务，点「② 选内容 & 检查」勾选要换的项目并一键检查。".format(task_count))
        elif summary.get("runnable", 0) <= 0:
            self.guide_hint_var.set("本次预检可运行数为 0（共 {} 条，不合格 {}、跳过 {}），请先按预检页提示处理或调整运行范围。".format(
                summary.get("total", 0), summary.get("invalid", 0), summary.get("skipped", 0)))
        else:
            self.guide_hint_var.set("素材检查已就绪（可运行 {} 条）！勾选预检页「我已查看…」即可开始运行。".format(summary.get("runnable", 0)))
        if pending_reviews:
            self.guide_review_btn.configure(text="审 {} 个尺码表".format(len(pending_reviews)))
            self.guide_review_btn.pack(side="right", padx=(6, 0))
        else:
            self.guide_review_btn.pack_forget()
        if attention_count:
            self.guide_attention_btn.configure(text="⚠ 处理 {} 条待人工".format(attention_count))
            self.guide_attention_btn.pack(side="right", padx=(6, 0))
        else:
            self.guide_attention_btn.pack_forget()

    def show_detail(self):
        ids = self.selected_ids()
        if len(ids) != 1:
            self._error("请只选中一个链接查看详情。")
            return
        item_id = ids[0]
        data = self.reader.detail(item_id)
        win = tk.Toplevel(self.root)
        self.task_windows.append(win)
        win.title("链接详情 · " + item_id)
        win.geometry("850x650")
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        task = next(t for t in self.snapshot["tasks"] if t.item_id == item_id)
        ttk.Label(frame, text="素材目录：{}\n原备注：{}".format(task.material_dir, task.note), wraplength=780).pack(anchor="w")
        tree = table(frame, [("module", "模块", 140), ("status", "状态", 90), ("reason", "原因", 500)], 7)
        for row in data["modules"]:
            tree.insert("", "end", iid=row["module"], values=(MODULE_LABELS[row["module"]], STATUS_LABELS[row["status"]], row.get("reason", "")), tags=(row["status"],))
        action_bar = ttk.Frame(frame)
        action_bar.pack(fill="x", pady=(4, 2))
        ttk.Button(action_bar, text="将选中模块重置为待办（也用于强制重跑已完成模块）", command=lambda: self.manual_dialog(item_id, "reset", list(tree.selection()))).pack(side="left")
        ttk.Button(action_bar, text="在素材整理台打开此链接 / 选中模块", command=lambda: self.open_organizer_for_task(task, (tree.selection() or (None,))[0])).pack(side="left", padx=(8, 0))
        note = tk.StringVar()
        bar = ttk.Frame(frame)
        bar.pack(fill="x", pady=8)
        ttk.Entry(bar, textvariable=note).pack(side="left", fill="x", expand=True)
        def append_note():
            if not note.get().strip():
                self._error("请先填写要追加的备注。")
                return
            def saved(result):
                note.set("")
                self.status.set("备注已追加")
                if win.winfo_exists():
                    show_history()
            self._send("note", saved, item_id=item_id, text=note.get())
        ttk.Button(bar, text="追加备注", command=append_note).pack(side="right")
        box = text_box(frame, 9)
        def show_history():
            detail = self.reader.detail(item_id)
            notes = ["{}  {}".format(n["time"], n["text"]) for n in detail["notes"]]
            events = recent_event_lines(detail["events"])
            set_text(box, "追加备注：\n" + "\n".join(notes) + "\n\n最近60条事件（最新在前）：\n" + "\n".join(events))
        show_history()

    def _build_plan(self):
        tab = self.tabs["方案"]
        quick_bar = ttk.Frame(tab)
        quick_bar.pack(fill="x", pady=(0, 8))
        ttk.Label(quick_bar, text="常用组合：").pack(side="left", padx=(0, 6))
        for preset_name in ("全部更换", "只换主图", "只换详情", "只传尺码表", "只换视频"):
            ttk.Button(quick_bar, text=preset_name, command=lambda n=preset_name: self._load_form(preset_plan(n))).pack(side="left", padx=(0, 6))
        modules = ttk.LabelFrame(tab, text="要更换的内容（固定顺序；没勾的绝对不改）", padding=10)
        modules.pack(fill="x", pady=6)
        self.module_vars = {}
        self.module_checks = {}
        for i, module in enumerate(MODULE_ORDER):
            var = tk.BooleanVar(value=True)
            self.module_vars[module] = var
            control = ttk.Checkbutton(modules, text=MODULE_LABELS[module], variable=var, command=self._invalidate)
            control.grid(row=i // 4, column=i % 4, sticky="w", padx=15, pady=6)
            self.module_checks[module] = control
        self.mode_var = tk.StringVar(value="逐品确认")
        self.no_entry_var = tk.StringVar(value="跳过并备注")
        self.smart_discount_var = tk.StringVar(value=SMART_DISCOUNT_LABELS["decline"])
        for label, var, values, tip in (
                ("运行模式", self.mode_var, list(MODES), "推荐「逐品确认」：每款填好后先弹窗给你瞄一眼再保存"),
                ("店铺智能优惠", self.smart_discount_var, list(SMART_DISCOUNT_LABELS.values()), "保持默认放弃即可，如需开启需本人已在千牛签协议")):
            row = ttk.Frame(tab)
            row.pack(fill="x", pady=5)
            ttk.Label(row, text=label, width=18).pack(side="left")
            combo = ttk.Combobox(row, textvariable=var, values=values, state="readonly", width=24)
            combo.pack(side="left")
            combo.bind("<<ComboboxSelected>>", lambda event: self._mode_changed())
            ttk.Label(row, text=tip, foreground="#667085").pack(side="left", padx=10)
        self.auto_var = tk.BooleanVar(value=False)
        self.auto_label = ttk.Checkbutton(tab, text="我确认使用自动模式：本批符合条件的模拟链接将自动提交", variable=self.auto_var)
        self.auto_label.pack(anchor="w", pady=6)
        self.plan_error = tk.StringVar()
        tk.Label(tab, textvariable=self.plan_error, foreground="#b42318", justify="left", wraplength=1000).pack(anchor="w")
        next_bar = ttk.Frame(tab)
        next_bar.pack(fill="x", pady=(6, 8))
        ttk.Button(next_bar, text="下一步：检查素材并准备开跑 →", command=self.goto_precheck).pack(side="left")
        self.advanced_plan_open = False
        self.advanced_toggle_btn = ttk.Button(next_bar, text="▸ 高级防风控与重试参数（默认已配好，一般勿改）", command=self.toggle_advanced_plan)
        self.advanced_toggle_btn.pack(side="right")
        self.advanced_plan_frame = ttk.LabelFrame(tab, text="高级参数、无入口策略与自定义方案", padding=10)
        bar = ttk.Frame(self.advanced_plan_frame)
        bar.pack(fill="x")
        self.preset_var = tk.StringVar(value="全部更换")
        ttk.Combobox(bar, textvariable=self.preset_var, values=list(PRESETS), state="readonly", width=16).pack(side="left")
        ttk.Button(bar, text="载入预设", command=lambda: self._load_form(preset_plan(self.preset_var.get()))).pack(side="left", padx=6)
        self.saved_plan_var = tk.StringVar()
        self.saved_combo = ttk.Combobox(bar, textvariable=self.saved_plan_var, state="readonly", width=22)
        self.saved_combo.pack(side="left")
        ttk.Button(bar, text="读取已存方案", command=self.load_saved_plan).pack(side="left", padx=6)
        ttk.Button(bar, text="另存方案", command=self.save_plan).pack(side="left")
        ttk.Button(bar, text="刷新可用功能", command=lambda: self._send("capabilities", self._capabilities_loaded)).pack(side="left", padx=6)
        ttk.Button(bar, text="校验方案", command=self.validate_form).pack(side="left", padx=6)
        self.form_vars = {}
        self.pacing_warning_labels = {}
        fields = (("name", "方案名称"), ("max_attempts", "总尝试次数（含第一次）"), ("backoff_seconds", "重试等待秒数（逗号分隔）"), ("gap_min", "链接间隔最小秒数"), ("gap_max", "链接间隔最大秒数"), ("items_per_batch", "每批实际开页数量"), ("batch_gap_min", "批次间隔最小秒数"), ("batch_gap_max", "批次间隔最大秒数"), ("daily_limit", "每日上限"), ("stop_after_consecutive_failures", "连续失败停批阈值"))
        grid = ttk.Frame(self.advanced_plan_frame)
        grid.pack(fill="x", pady=10)
        for i, (key, label) in enumerate(fields):
            self.form_vars[key] = tk.StringVar()
            ttk.Label(grid, text=label).grid(row=i // 2, column=(i % 2) * 2, sticky="w", padx=5, pady=5)
            if key in PACING_FIELDS:
                field = ttk.Frame(grid)
                field.grid(row=i // 2, column=(i % 2) * 2 + 1, sticky="ew", padx=5)
                field.columnconfigure(0, weight=1)
                ttk.Entry(field, textvariable=self.form_vars[key], width=24).grid(row=0, column=0, sticky="ew")
                warning = tk.Label(field, foreground="#b42318", justify="left", wraplength=245, anchor="w")
                warning.grid(row=1, column=0, sticky="w", pady=(2, 0))
                warning.grid_remove()
                self.pacing_warning_labels[key] = warning
            else:
                ttk.Entry(grid, textvariable=self.form_vars[key], width=24).grid(row=i // 2, column=(i % 2) * 2 + 1, sticky="ew", padx=5)
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)
        no_entry_row = ttk.Frame(self.advanced_plan_frame)
        no_entry_row.pack(fill="x", pady=4)
        ttk.Label(no_entry_row, text="没有入口时", width=18).pack(side="left")
        no_entry_combo = ttk.Combobox(no_entry_row, textvariable=self.no_entry_var, values=["跳过并备注", "中止这个链接"], state="readonly", width=24)
        no_entry_combo.pack(side="left")
        no_entry_combo.bind("<<ComboboxSelected>>", lambda event: self._mode_changed())
        ttk.Label(self.advanced_plan_frame, text="默认节奏保留。方案保存到数据目录；关闭的模块不会执行或核对。", wraplength=1000).pack(anchor="w")
        for var in self.form_vars.values():
            var.trace_add("write", lambda *args: self._invalidate())
        for key in PACING_FIELDS:
            self.form_vars[key].trace_add("write", lambda *args: self._refresh_pacing_warnings())

    def toggle_advanced_plan(self, open_state=None):
        if not hasattr(self, "advanced_plan_frame"):
            return
        self.advanced_plan_open = (not self.advanced_plan_open) if open_state is None else bool(open_state)
        if self.advanced_plan_open:
            self.advanced_plan_frame.pack(fill="x", pady=6)
            self.advanced_toggle_btn.configure(text="▾ 收起高级防风控与重试参数")
        else:
            self.advanced_plan_frame.pack_forget()
            self.advanced_toggle_btn.configure(text="▸ 高级防风控与重试参数（默认已配好，一般勿改）")

    def goto_precheck(self):
        if not self._idle():
            return
        try:
            self._plan()
        except PlanError:
            if hasattr(self, "advanced_plan_frame") and not getattr(self, "advanced_plan_open", False):
                self.toggle_advanced_plan(True)
            return
        if (hasattr(self, "scope_var") and self.scope_var.get() == "选中的链接"
                and not self.selected_ids() and getattr(self, "snapshot", {}).get("tasks")):
            self.scope_var.set("未完成的链接")
        self.precheck()

    def _refresh_pacing_warnings(self):
        warnings = pacing_warnings({key: self.form_vars[key].get() for key in PACING_FIELDS})
        for key, label in self.pacing_warning_labels.items():
            if key in warnings:
                label.configure(text=warnings[key])
                label.grid()
            else:
                label.grid_remove()
        if warnings and hasattr(self, "advanced_plan_frame") and not getattr(self, "advanced_plan_open", False):
            self.toggle_advanced_plan(True)

    def _mode_changed(self):
        self.auto_var.set(False)
        self._invalidate()

    def _load_form(self, plan):
        removed = []
        if getattr(self, "driver_mode", "fake") == "real":
            plan, removed = filter_real_plan(plan, getattr(self, "capability_states", {}))
        form = plan_to_form(plan)
        for key, var in self.form_vars.items():
            var.set(form[key])
        for module, var in self.module_vars.items():
            var.set(form["modules"][module])
        self.mode_var.set(next(k for k, v in MODES.items() if v == form["run_mode"]))
        self.no_entry_var.set("跳过并备注" if form["no_entry"] == "skip_note" else "中止这个链接")
        self.smart_discount_var.set(SMART_DISCOUNT_LABELS[form["smart_discount"]])
        self.auto_var.set(False)
        self.plan_error.set("已取消尚未接入的模块：" + "、".join(MODULE_LABELS[m] for m in removed) if removed else "")
        self._invalidate()

    def _plan(self, for_run=False):
        form = {key: var.get() for key, var in self.form_vars.items()}
        form.update(modules={key: var.get() for key, var in self.module_vars.items()},
                    smart_discount=next((key for key, label in SMART_DISCOUNT_LABELS.items() if label == self.smart_discount_var.get()), ""),
                    run_mode=MODES.get(self.mode_var.get(), ""),
                    no_entry={"跳过并备注": "skip_note", "中止这个链接": "abort_item"}.get(self.no_entry_var.get(), ""))
        try:
            plan = form_to_plan(form, auto_confirmed=self.auto_var.get(), for_run=for_run)
            validate_mode_plan(plan, getattr(self, "driver_mode", "fake"),
                               getattr(self, "capability_states", {}), getattr(self, "registry_error", ""))
        except PlanError as exc:
            self.plan_error.set(str(exc))
            raise
        self.plan_error.set("")
        return plan

    def validate_form(self):
        try:
            self._plan()
            self.plan_error.set("方案校验通过。")
        except PlanError:
            pass

    def _plans_loaded(self, names):
        self.saved_combo.configure(values=names)

    def save_plan(self):
        try:
            plan = self._plan()
        except PlanError:
            return
        def saved(result):
            self.status.set("方案已保存到数据目录")
            self._send("plan_list", self._plans_loaded)
        self._send("plan_save", saved, plan=plan)

    def load_saved_plan(self):
        if self.saved_plan_var.get():
            self._send("plan_load", self._load_form, name=self.saved_plan_var.get())

    def _build_precheck(self):
        tab = self.tabs["预检"]
        bar = ttk.Frame(tab)
        bar.pack(fill="x")
        ttk.Label(bar, text="运行范围").pack(side="left")
        self.scope_var = tk.StringVar(value="选中的链接")
        combo = ttk.Combobox(bar, textvariable=self.scope_var, values=list(SCOPES), state="readonly", width=18)
        combo.pack(side="left", padx=8)
        combo.bind("<<ComboboxSelected>>", lambda event: self._invalidate())
        ttk.Button(bar, text="预检 / 重新预检素材", command=self.precheck).pack(side="left")
        ttk.Button(bar, text="一键检查全部未完成", command=self.precheck_unfinished).pack(side="left", padx=(6, 0))
        ttk.Label(bar, text="筛选").pack(side="left", padx=(20, 6))
        self.precheck_filter_var = tk.StringVar(value="全部")
        check_filter = ttk.Combobox(bar, textvariable=self.precheck_filter_var,
                                   values=list(PRECHECK_FILTER_LABELS.values()), state="readonly", width=16)
        check_filter.pack(side="left")
        check_filter.bind("<<ComboboxSelected>>", lambda event: self._render_precheck())
        self.check_summary = tk.StringVar(value="尚未预检。先在任务页选择链接、在方案页设置方案。")
        ttk.Label(tab, textvariable=self.check_summary, wraplength=1060).pack(anchor="w", pady=10)
        self.precheck_fix_slot = ttk.Frame(tab)
        self.precheck_fix_slot.pack(fill="x")
        self.precheck_fix_bar = ttk.Frame(self.precheck_fix_slot, padding=(0, 0, 0, 6))
        ttk.Label(tab, text="一行一个链接，点击左侧箭头展开模块；有问题的链接默认展开。筛选只改变显示，不改变运行范围。").pack(anchor="w")
        self.precheck_tree = table(tab, [("note", "备注", 110), ("status", "结论 / 预检", 100), ("reason", "原因 / 文件", 650)], 14)
        self.precheck_tree.configure(show="tree headings")
        self.precheck_tree.heading("#0", text="宝贝ID / 启用模块")
        self.precheck_tree.column("#0", width=210, minwidth=150)
        self.precheck_tree.bind("<<TreeviewSelect>>", self._show_precheck_detail)
        self.precheck_detail_rows = {}
        self.precheck_node_targets = {}
        ttk.Label(tab, text="完整原因（点击链接或模块查看）").pack(anchor="w")
        self.precheck_details = text_box(tab, 3)
        self._show_precheck_detail()
        self.precheck_result = None
        self.seen_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab, text="我已查看本次预检结果，了解无素材、不合格和待人工链接会被跳过", variable=self.seen_var).pack(anchor="w", pady=8)
        self.start_button = ttk.Button(tab, text="按当前方案开始模拟运行", command=self.start_run)
        self.start_button.pack(anchor="w")

    def _invalidate(self):
        self.check_revision = getattr(self, "check_revision", 0) + 1
        self.receipt = None
        self.receipt_context = None
        if hasattr(self, "seen_var"):
            self.seen_var.set(False)
            self.check_summary.set("任务或方案已变动，请重新预检。")
        if hasattr(self, "precheck_fix_bar"):
            self._update_precheck_fix_bar()
        self._update_guide_bar()

    def precheck_unfinished(self):
        if not self._idle():
            return
        if hasattr(self, "scope_var"):
            self.scope_var.set("未完成的链接")
        self.precheck()

    def _resolve_resume_scope(self, source_run_id=None, attempt_seq=None, require_run_id=False):
        scope_by_key = {key: label for label, key in SCOPES.items()}
        if require_run_id and not source_run_id:
            return None, None, "该待人工记录缺少来源批次信息，无法确定原始运行范围；请回任务页重新选择后预检，或点「改为检查全部未完成」。"
        if source_run_id:
            if getattr(self, "last_run_id", None) == source_run_id and getattr(self, "last_run_scope_label", None) in SCOPES:
                return self.last_run_scope_label, list(getattr(self, "last_run_selected_ids", [])), None
            run_row = getattr(self, "runs_by_id", {}).get(source_run_id)
            if run_row is None:
                reader = getattr(self, "reader", None)
                store = getattr(reader, "store", None) if reader is not None else None
                if store is not None:
                    run_row = store.get_run(source_run_id)
            if not isinstance(run_row, dict) or run_row.get("scope") not in scope_by_key:
                return None, None, "无法读取来源批次（{}）的原始运行范围，已中止按原范围重检；请回任务页重新选择后预检，或点「改为检查全部未完成」。".format(source_run_id)
            scope_label = scope_by_key[run_row["scope"]]
            if run_row["scope"] == "selected":
                raw_ids = run_row.get("selected_ids")
                if not isinstance(raw_ids, list) or not raw_ids:
                    return None, None, "来源批次（{}）未记录原选中宝贝列表，已中止按原范围重检；请回任务页重新选择后预检，或点「改为检查全部未完成」。".format(source_run_id)
                return scope_label, list(raw_ids), None
            return scope_label, [], None
        if attempt_seq is not None and attempt_seq != getattr(self, "last_run_attempt_seq", None):
            return None, None, "运行空间或批次上下文已变化，原告警对应的范围已失效；请到任务页重新确认运行范围后再预检。"
        last_scope = getattr(self, "last_run_scope_label", None)
        if last_scope not in SCOPES:
            return None, None, "无法确定上次运行的原始范围（可能已重启或切换空间），已中止按原范围重检；请回任务页重新选择后预检，或点「改为检查全部未完成」。"
        return last_scope, list(getattr(self, "last_run_selected_ids", [])), None

    def resume_precheck(self, source_run_id=None, attempt_seq=None, require_run_id=False):
        if not self._idle():
            return
        last_scope, expected_ids, error_msg = self._resolve_resume_scope(
            source_run_id=source_run_id, attempt_seq=attempt_seq, require_run_id=require_run_id,
        )
        if error_msg:
            self._error(error_msg)
            return
        if last_scope == "选中的链接":
            if not hasattr(self, "tasks_tree"):
                self._error("任务列表未就绪，无法恢复原选中链接范围，已中止按原范围重检。")
                return
            if not expected_ids:
                self._error("无法确定上次选中的链接，请回任务页重新选择后预检。")
                return
            missing = [iid for iid in expected_ids if not self.tasks_tree.exists(iid)]
            if missing and hasattr(self, "filter_var") and self.filter_var.get() != "全部":
                self.filter_var.set("全部")
                self.refresh()
                missing = [iid for iid in expected_ids if not self.tasks_tree.exists(iid)]
            if missing:
                self._error("原选中的 {} 个链接当前不在任务列表中（{}），已中止按原范围重检；请回到任务页核对选择，或点「改为检查全部未完成」。".format(
                    len(missing), "、".join(missing)))
                return
            self.last_selection = tuple(sorted(expected_ids))
            self.tasks_tree.selection_set(expected_ids)
            if hasattr(self.tasks_tree, "update_idletasks"):
                try:
                    self.tasks_tree.update_idletasks()
                except tk.TclError:
                    pass
            if sorted(self.selected_ids()) != sorted(expected_ids):
                self._error("无法完整恢复原选中的 {} 个链接，已中止按原范围重检；请回任务页重新选择。".format(len(expected_ids)))
                return
            self.last_selection = tuple(sorted(expected_ids))
        if hasattr(self, "scope_var"):
            self.scope_var.set(last_scope)
        self.precheck()

    def _update_precheck_fix_bar(self):
        if not hasattr(self, "precheck_fix_bar"):
            return
        for child in list(self.precheck_fix_bar.winfo_children()):
            child.destroy()
        self.precheck_fix_bar.pack_forget()
        result = getattr(self, "precheck_result", None)
        if not self.receipt or not result:
            return
        summary = result.get("summary", {})
        if (summary.get("total", 0) == 0 and getattr(self, "scope_var", None)
                and self.scope_var.get() == "选中的链接" and getattr(self, "snapshot", {}).get("tasks")):
            ttk.Label(self.precheck_fix_bar, text="任务表里没有选中行，所以预检结果为 0 条：", foreground="#a63f00").pack(side="left", padx=(0, 8))
            ttk.Button(self.precheck_fix_bar, text="改为检查全部未完成链接", command=self.precheck_unfinished).pack(side="left")
            self.precheck_fix_bar.pack(fill="x")
            return
        chart_fix_ids, other_invalid = [], False
        for row in result.get("rows", []):
            if row.get("status") != "invalid":
                continue
            if row.get("module") == "size_chart":
                text = "；".join(str(r) for r in row.get("reasons", []))
                if any(word in text for word in ("没有审核结果", "尚未审核", "未审核", "重新审核")):
                    if row["item_id"] not in chart_fix_ids:
                        chart_fix_ids.append(row["item_id"])
                    continue
            other_invalid = True
        if not chart_fix_ids and not other_invalid:
            return
        ttk.Label(self.precheck_fix_bar, text="快速处理不合格项：", foreground="#b42318").pack(side="left", padx=(0, 8))
        if chart_fix_ids:
            ttk.Button(self.precheck_fix_bar, text="一键审核这 {} 个未审尺码表".format(len(chart_fix_ids)),
                       command=lambda ids=list(chart_fix_ids): self._open_review_for(ids, False)).pack(side="left", padx=(0, 6))
        if other_invalid:
            ttk.Button(self.precheck_fix_bar, text="去素材整理台修复素材", command=self.open_organizer_from_precheck).pack(side="left")
        self.precheck_fix_bar.pack(fill="x")

    def _context(self, plan):
        scope = SCOPES[self.scope_var.get()]
        ids = sorted(self.selected_ids()) if scope == "selected" else []
        return {"plan": plan, "scope": scope, "selected_ids": ids}

    def precheck(self):
        if not self._idle():
            return
        try:
            context = self._context(self._plan())
        except PlanError:
            self.notebook.select(self.tabs["方案"])
            return
        self._invalidate()
        revision = self.check_revision
        def ready(result):
            if revision != self.check_revision:
                self.status.set("预检期间任务或方案发生变化，请重新预检。")
                return
            self.receipt = result["token"]
            self.receipt_context = context
            self.precheck_result = result
            self._render_precheck()
            summary = result["summary"]
            self.check_summary.set("共 {total} 个链接；可以跑 {runnable}；会跳过 {skipped}；不合格 {invalid}。店铺智能优惠：{discount}。素材改动后请重新预检，运行前引擎还会复查。".format(discount=SMART_DISCOUNT_LABELS[context["plan"]["smart_discount"]], **summary))
            self._update_precheck_fix_bar()
            self._update_guide_bar()
            self.notebook.select(self.tabs["预检"])
            self.refresh()
        self._send("precheck", ready, **context)

    def _render_precheck(self):
        self.precheck_tree.delete(*self.precheck_tree.get_children())
        self.precheck_detail_rows = {}
        self.precheck_node_targets = {}
        if not self.precheck_result:
            self._show_precheck_detail()
            return
        mode = next(key for key, label in PRECHECK_FILTER_LABELS.items()
                    if label == self.precheck_filter_var.get())
        for group in precheck_groups(self.precheck_result, mode):
            parent = self.precheck_tree.insert("", "end", iid=group["item_id"], text=group["text"],
                                              values=group["values"], open=group["open"], tags=(group["tag"],))
            self.precheck_node_targets[parent] = (group["item_id"], None)
            note, conclusion, reason = group["values"]
            self.precheck_detail_rows[parent] = "宝贝ID：{}  备注：{}\n结论：{}\n{}".format(group["item_id"], note, conclusion, reason)
            for child in group["children"]:
                node = self.precheck_tree.insert(parent, "end", text=child["text"], values=child["values"], tags=(child["tag"],))
                self.precheck_node_targets[node] = (group["item_id"], child["module"])
                self.precheck_detail_rows[node] = "宝贝ID：{}\n{}：{}\n{}".format(
                    group["item_id"], child["text"], child["values"][1], child["values"][2])
        self._show_precheck_detail()

    def _show_precheck_detail(self, event=None):
        selected = self.precheck_tree.selection()
        detail = self.precheck_detail_rows.get(selected[0]) if len(selected) == 1 else None
        set_text(self.precheck_details, detail or "点击一个链接或模块，查看完整原因和文件名。")

    def _build_run(self):
        tab = self.tabs["运行"]
        self.progress_var = tk.StringVar(value="尚未开始")
        self.countdown_var = tk.StringVar(value="下一个：无等待")
        self.alert_var = tk.StringVar()
        ttk.Label(tab, textvariable=self.progress_var).pack(anchor="w")
        ttk.Label(tab, textvariable=self.countdown_var).pack(anchor="w", pady=6)
        self.alert_label = tk.Label(tab, textvariable=self.alert_var, foreground="#b42318", background="#fff2cc", justify="left", wraplength=1050, padx=8, pady=8)
        self.alert_action_bar = ttk.Frame(tab, padding=(0, 2, 0, 6))
        bar = ttk.Frame(tab)
        self.run_controls = bar
        bar.pack(fill="x", pady=8)
        for label, command in (("暂停", "pause"), ("继续", "resume"), ("停止", "stop")):
            ttk.Button(bar, text=label, command=lambda cmd=command: self._control_run(cmd)).pack(side="left", padx=5)
        practice = ttk.LabelFrame(tab, text="仅模拟模式可用的练习选项", padding=8)
        self.practice_frame = practice
        practice.pack(fill="x", pady=(0, 6))
        ttk.Label(practice, text="模拟场景").pack(side="left", padx=(0, 5))
        self.scenario_var = tk.StringVar(value="正常成功")
        ttk.Combobox(practice, textvariable=self.scenario_var, values=list(SCENARIOS), state="readonly", width=25).pack(side="left")
        ttk.Label(practice, text="下次运行生效；请选择尚未完成的链接练习。", wraplength=450).pack(side="left", padx=10)
        self.run_log = text_box(tab, 13)
        self.summary_var = tk.StringVar()
        ttk.Label(tab, textvariable=self.summary_var, wraplength=1050).pack(anchor="w", pady=5)
        bar = ttk.Frame(tab)
        bar.pack(fill="x")
        self.run_var = tk.StringVar()
        self.runs_combo = ttk.Combobox(bar, textvariable=self.run_var, state="readonly", width=29)
        self.runs_combo.pack(side="left")
        self.runs_combo.bind("<<ComboboxSelected>>", lambda event: self.select_report())
        for label, callback in (("打开 Excel 报告", lambda: self.open_path(self.report_path)), ("打开报告文件夹", lambda: self.open_path(Path(self.report_path).parent if self.report_path else None)), ("重新导出报告", self.export_report)):
            ttk.Button(bar, text=label, command=callback).pack(side="left", padx=5)
        actions = ttk.Frame(tab)
        actions.pack(fill="x", pady=6)
        ttk.Button(actions, text="打开可视化验收画报", command=self.open_visual_report).pack(side="left", padx=5)
        ttk.Button(actions, text="导出诊断包", command=self.export_diagnostics).pack(side="left", padx=5)

    def _set_alert(self, text):
        self.alert_var.set(text)
        if text:
            self.alert_label.pack(fill="x", before=self.run_controls)
        else:
            self.alert_label.pack_forget()
            if hasattr(self, "alert_action_bar"):
                for child in list(self.alert_action_bar.winfo_children()):
                    child.destroy()
                self.alert_action_bar.pack_forget()

    def _show_alert_action(self, event):
        if not hasattr(self, "alert_action_bar"):
            return
        for child in list(self.alert_action_bar.winfo_children()):
            child.destroy()
        is_pre_submit = is_pre_submit_attention(event)
        if is_pre_submit:
            is_selfcheck = event.get("action") == "selfcheck"
            src_run_id = event.get("run_id")
            if is_selfcheck:
                lead = "放心：自检阶段本批尚未开始，线上商品没有改动。处理好后点按钮继续："
            else:
                item_hint = event.get("item_id") or "该"
                lead = "放心：当前宝贝 {} 尚未点提交，该条线上未改动（前面已完成的宝贝仍按原结果保留）。去浏览器处理好后点按钮继续：".format(item_hint)
            ttk.Label(self.alert_action_bar, text=lead, foreground="#167044").pack(side="left", padx=(0, 8))
            if is_selfcheck or src_run_id:
                ttk.Button(
                    self.alert_action_bar,
                    text="已处理好，按原范围重新预检",
                    command=lambda rid=src_run_id, seq=getattr(self, "last_run_attempt_seq", None), req=(not is_selfcheck): self.resume_precheck(
                        source_run_id=rid, attempt_seq=seq, require_run_id=req
                    ),
                ).pack(side="left", padx=(0, 6))
            ttk.Button(self.alert_action_bar, text="改为检查全部未完成", command=self.precheck_unfinished).pack(side="left")
        else:
            ttk.Label(self.alert_action_bar, text="注意：已点过提交或提交状态未明，请勿盲目重跑！",
                      foreground="#b42318").pack(side="left", padx=(0, 8))
            ttk.Button(self.alert_action_bar, text="去「待人工」核对并登记 →",
                       command=lambda iid=event.get("item_id"): self._jump_to_attention(iid)).pack(side="left")
        self.alert_action_bar.pack(fill="x", before=self.run_controls)

    def _jump_to_attention(self, item_id=None):
        if item_id and hasattr(self, "attention_tree") and self.attention_tree.exists(item_id):
            self.attention_tree.selection_set([item_id])
            self._update_attention_guide()
        if hasattr(self, "notebook") and hasattr(self, "tabs") and "待人工" in self.tabs:
            self.notebook.select(self.tabs["待人工"])

    def _control_run(self, command):
        def requested(result):
            if self.running and not self.closing:
                self.status.set({"pause": "已请求暂停，等待安全位置生效。",
                                 "resume": "已请求继续，等待恢复运行。",
                                 "stop": "已请求停止，正在等待安全收尾。"}[command])
        self._send(command, requested)

    def start_run(self):
        if not self._idle():
            return
        if self.review_window and not self.review_window.closed:
            self._error("请先完成或关闭尺码审核窗口，再重新预检。")
            return
        try:
            context = self._context(self._plan(for_run=True))
        except PlanError:
            self.notebook.select(self.tabs["方案"])
            return
        if not self.receipt or context != self.receipt_context or not self.seen_var.get():
            self.notebook.select(self.tabs["预检"])
            self._error("请先对当前方案和范围重新预检，并勾选“我已查看本次预检结果”。")
            return
        token = self.receipt
        self.last_run_attempt_seq = getattr(self, "last_run_attempt_seq", 0) + 1
        self.last_run_id = None
        self.last_run_scope_label = (
            self.scope_var.get()
            if hasattr(self, "scope_var")
            else next((label for label, key in SCOPES.items() if key == context.get("scope")), None)
        )
        self.last_run_selected_ids = list(context.get("selected_ids") or [])
        self._invalidate()
        self.running = True
        self._shop_controls()
        self.processed = set()
        self.run_total = len(context["selected_ids"]) if context["scope"] == "selected" else len(self.snapshot["tasks"])
        self._set_alert("")
        self.log_formatter = EventLogFormatter()
        self.summary_var.set("")
        self.status.set("正在进行真实模式只读自检…" if getattr(self, "driver_mode", "fake") == "real" else "正在启动本批模拟运行…")
        self.current_run = None
        self.notebook.select(self.tabs["运行"])
        self._send("start", self._finished, **context, precheck_token=token, confirm_auto=self.auto_var.get(), scenario=(SCENARIOS[self.scenario_var.get()] if getattr(self, "driver_mode", "fake") == "fake" else None))

    def _event(self, event):
        if event.get("type") == "organizer_mutated":
            self._changed()
            self.status.set("素材整理已更新，请重新预检")
            return
        if event.get("type") == "organizer_synced":
            ev_space = event.get("space_key")
            if ev_space is not None and list(ev_space) != self._space_key():
                return
            count = event.get("imported", 0)
            if "unreviewed_chart_ids" in event and not event.get("pending_reviews_deferred"):
                self.pending_review_ids = list(event.get("unreviewed_chart_ids") or [])
                self.pending_reviews_state = "loaded"
                self._changed()
                pending = len(self.pending_review_ids)
                if pending:
                    self.status.set("已从整理台同步 {} 个任务；其中 {} 个尺码表待审核，可点「一键审核待审尺码表」。".format(count, pending))
                else:
                    self.status.set("已从整理台同步 {} 个任务；可点「下一步：去选更换内容」。".format(count))
            else:
                self.pending_review_ids = []
                self.pending_reviews_state = "loading"
                if hasattr(self, "quick_review_button"):
                    self.quick_review_button.configure(text="② 正在检查待审尺码表…")
                self._changed()
                self.status.set("已从整理台同步 {} 个任务；正在后台检查待审核尺码表，也可先点「下一步：去选更换内容」。".format(count))
            return
        kind = event.get("type", "")
        if kind in ("ready", "closed", "mode_changed", "shops_changed"):
            return
        if kind == "selfcheck_confirmation":
            if self.running and not self.closing:
                self._selfcheck_confirmation(event)
            return
        if kind == "selfcheck_confirmation_closed":
            if self.confirm_window and self.confirm_request_id == event.get("request_id"):
                self.confirm_window.destroy()
                self.confirm_window = None
                self.confirm_request_id = None
            return
        if kind == "browser_status":
            if not self.closing:
                self.status.set(event.get("message", ""))
                self._set_alert(event.get("message", ""))
            self._append_log([event.get("message", "")])
            return
        if kind == "shop_confirmed":
            self.confirmed_shop = event.get("shop_name", "")
            if event.get("shop"):
                self.shop = event["shop"]
            self._update_mode_view()
            return
        if kind == "confirmation" and (not self.running or self.closing):
            return
        status = run_status_text(event)
        if getattr(self, "driver_mode", "fake") == "real" and kind in ("run_started", "resumed"):
            status = "本批真实运行已开始。" if kind == "run_started" else "已继续真实运行。"
        if status and not self.closing:
            self.status.set(status)
        if not hasattr(self, "log_formatter"):
            self.log_formatter = EventLogFormatter()
        self._append_log(self.log_formatter.feed(event))
        if kind == "confirmation":
            if self.running and not self.closing:
                self._confirmation(event)
            return
        if kind == "confirmation_closed":
            if self.confirm_window and self.confirm_request_id == event.get("request_id"):
                self.confirm_window.destroy()
                self.confirm_window = None
                self.confirm_request_id = None
            return
        if kind == "run_started":
            self.run_total = event.get("total", getattr(self, "run_total", 0))
            self.run_ids = event.get("item_ids", [])
        if kind == "item_start":
            self.processed.add(event["item_id"])
        if kind in ("item_start", "module_start"):
            ids = getattr(self, "run_ids", [])
            position = ids.index(event["item_id"]) + 1 if event.get("item_id") in ids else len(self.processed)
            self.progress_var.set("第 {} / {} 个 · 当前链接 {} · {}".format(position, getattr(self, "run_total", 0), event.get("item_id", ""), MODULE_LABELS.get(event.get("module"), "正在检查")))
        if event.get("run_id"):
            self.current_run = event["run_id"]
            self.last_run_id = event["run_id"]
        if kind == "waiting":
            remaining = event.get("remaining_seconds")
            self.countdown_var.set("下一个：还需 {} 秒".format(int(remaining + 0.999)) if remaining is not None else "已暂停，等待继续")
            return
        if kind in ("wait_end", "resumed", "batch_end"):
            self.countdown_var.set("下一个：无等待")
        if kind in ("attention", "save_unknown", "close_failed"):
            self._set_alert(attention_message(event, getattr(self, "driver_mode", "fake")))
            self._show_alert_action(event)
        if kind == "run_finished" and self.confirm_window:
            self.confirm_window.destroy()
            self.confirm_window = None
            self.confirm_request_id = None
        if kind == "run_finished":
            self.countdown_var.set("下一个：无等待")
            self.progress_var.set("本批结束 · 已记录 {} / {} 个链接".format(
                len(event.get("result", {}).get("items", [])), getattr(self, "run_total", 0)))

    def _append_log(self, lines):
        if not lines:
            return
        self.run_log.configure(state="normal")
        self.run_log.insert("end", "\n".join(lines) + "\n")
        if int(self.run_log.index("end-1c").split(".")[0]) > 1500:
            self.run_log.delete("1.0", "300.0")
        self.run_log.see("end")
        self.run_log.configure(state="disabled")

    def _confirmation(self, event):
        win = tk.Toplevel(self.root)
        self.confirm_window = win
        self.confirm_request_id = event["request_id"]
        win.title("逐品确认 · 真实店铺" if event["evidence"].get("driver") == "real" else "逐品确认 · 仅模拟")
        win.geometry("780x580")
        win.transient(self.root)
        box = text_box(win, 22)
        evidence = event["evidence"]
        content = confirmation_text(evidence)
        chart_error = ""
        size_row = next((row for row in evidence.get("modules", []) if row.get("module") == "size_chart"), None)
        if evidence.get("driver") == "real" and size_row is not None:
            try:
                fingerprint = size_row.get("fingerprint")
                if not isinstance(fingerprint, str) or not fingerprint:
                    raise ValueError("本次素材指纹缺失，请跳过并重新预检")
                content += "\n\n" + load_confirmation_chart(evidence.get("material_dir", ""),
                    expected_fingerprint=fingerprint, item_id=evidence.get("item_id"))
            except (OSError, ValueError, TypeError) as exc:
                chart_error = "完整尺码表无法读取，本次不能提交：{}".format(exc)
                content += "\n\n" + chart_error
        set_text(box, content)
        def answer(decision):
            self._send("confirm", lambda result: None, request_id=event["request_id"], decision=decision)
            win.destroy()
            if self.confirm_request_id == event["request_id"]:
                self.confirm_window = None
                self.confirm_request_id = None
        bar = ttk.Frame(win, padding=10)
        bar.pack(fill="x")
        ttk.Button(bar, text="提交", command=lambda: answer("submit"), state="disabled" if chart_error else "normal").pack(side="left", padx=10)
        ttk.Button(bar, text="跳过", command=lambda: answer("skip")).pack(side="left")
        win.protocol("WM_DELETE_WINDOW", lambda: answer("skip"))

    def _finished(self, result):
        self.running = False
        self._shop_controls()
        if self.confirm_window:
            self.confirm_window.destroy()
            self.confirm_window = None
            self.confirm_request_id = None
        self.current_run = result.get("run_id")
        if result.get("run_id"):
            self.last_run_id = result.get("run_id")
        self.report_path = result.get("report_path")
        summary = batch_result_text(result)
        self.summary_var.set(summary)
        if not self.closing:
            self.status.set(summary)
        self.countdown_var.set("下一个：无等待")
        self.progress_var.set("本批结束 · 已记录 {} / {} 个链接".format(len(result.get("items", [])), getattr(self, "run_total", 0)))
        self.refresh()
        self.run_var.set(result.get("run_id") or "")

    def select_report(self):
        row = self.runs_by_id.get(self.run_var.get(), {})
        self.report_path = row.get("report_path")
        if row:
            result = self.reader.run_result(self.run_var.get())
            prefix = ""
            if row.get("driver"):
                prefix = "{} · 店铺：{}\n".format("真实模式" if row["driver"] == "real" else "模拟模式", row.get("shop_name") or "未记录")
            self.summary_var.set(prefix + batch_result_text(result))
        else:
            self.summary_var.set("")

    def export_report(self):
        run_id = self.run_var.get()
        if not run_id:
            self._error("请先完成一批运行，再选择要导出的运行记录。")
            return
        self._send("export", lambda result: (setattr(self, "report_path", result["path"]), self.status.set("报告已导出")), run_id=run_id)

    def open_visual_report(self, run_id=None, item_id=None):
        target_run = run_id if run_id is not None else (self.run_var.get() or None)
        kwargs = {"run_id": target_run}
        if item_id:
            kwargs["item_id"] = item_id
        def opened(result):
            if item_id and isinstance(result, dict) and result.get("anchored") is False and hasattr(self, "status"):
                self.status.set("已打开原批次画报顶部；该历史画报无直达锚点，请在画报搜索框输入宝贝 ID {} 查找。".format(item_id))
        self._send("open_visual_report", opened, **kwargs)

    def export_diagnostics(self):
        if not self._idle():
            return
        path = filedialog.asksaveasfilename(parent=self.root, title="导出脱敏诊断包", defaultextension=".zip",
            initialfile="diagnostic-{}.zip".format(self.run_var.get() or "environment"), filetypes=[("Zip 诊断包", "*.zip")])
        if path:
            self.status.set("正在后台生成脱敏诊断包…")
            self._send("export_diagnostics", lambda result: self.status.set("诊断包已导出：" + result["path"]),
                       path=path, run_id=self.run_var.get() or None)

    def _build_attention(self):
        tab = self.tabs["待人工"]
        self.attention_help_label = ttk.Label(tab, text=ATTENTION_HELP, wraplength=1040)
        self.attention_help_label.pack(anchor="w")
        self.attention_tree = table(tab, [("item_id", "宝贝ID", 140), ("modules", "涉及模块", 200), ("reason", "原因", 360), ("platform", "平台原文", 300)], 11)
        self.attention_tree.bind("<<TreeviewSelect>>", lambda event: self._update_attention_guide())
        bar = ttk.Frame(tab)
        bar.pack(fill="x")
        self.attention_resolve_btn = ttk.Button(bar, text="登记核查结论（已保存 / 未保存）", command=lambda: self.attention_action("resolve"))
        self.attention_resolve_btn.pack(side="left", padx=5)
        self.attention_reset_btn = ttk.Button(bar, text="将模块重置为待办", command=lambda: self.attention_action("reset"))
        self.attention_reset_btn.pack(side="left", padx=5)
        self.attention_refresh_btn = ttk.Button(bar, text="刷新", command=self.refresh)
        self.attention_refresh_btn.pack(side="left")
        self._sync_attention_toolbar(False, False)
        self.attention_guide_frame = ttk.LabelFrame(tab, text="当前选中项 · 下一步怎么做", padding=10)
        self.attention_guide_frame.pack(fill="x", pady=(10, 0))
        self.attention_guide_var = tk.StringVar(value="当前没有待人工处理的链接。")
        ttk.Label(self.attention_guide_frame, textvariable=self.attention_guide_var, wraplength=1000, justify="left").pack(anchor="w", pady=(0, 6))
        self.attention_guide_actions = ttk.Frame(self.attention_guide_frame)
        self.attention_guide_actions.pack(fill="x")

    def _sync_attention_toolbar(self, allow_resolve, allow_reset):
        refresh_btn = getattr(self, "attention_refresh_btn", None)
        resolve_btn = getattr(self, "attention_resolve_btn", None)
        reset_btn = getattr(self, "attention_reset_btn", None)
        for btn in (resolve_btn, reset_btn):
            if btn is None:
                continue
            try:
                btn.pack_forget()
            except (AttributeError, tk.TclError):
                pass
        for btn, allowed in ((resolve_btn, bool(allow_resolve)), (reset_btn, bool(allow_reset))):
            if btn is None:
                continue
            try:
                btn.configure(state="normal" if allowed else "disabled")
            except (AttributeError, tk.TclError):
                pass
            if allowed:
                pack_kwargs = {"side": "left", "padx": 5}
                if refresh_btn is not None:
                    pack_kwargs["before"] = refresh_btn
                try:
                    btn.pack(**pack_kwargs)
                except (AttributeError, tk.TclError):
                    pass

    def _copy_item_id(self, item_id, feedback_var=None):
        if hasattr(self, "root") and hasattr(self.root, "clipboard_clear"):
            self.root.clipboard_clear()
            self.root.clipboard_append(str(item_id))
        if feedback_var is not None:
            feedback_var.set("已复制 {}".format(item_id))
        if hasattr(self, "status"):
            self.status.set("已复制宝贝 ID：{}（可去千牛后台搜索核对）".format(item_id))

    def _update_attention_guide(self):
        if not hasattr(self, "attention_guide_frame"):
            return
        for child in list(self.attention_guide_actions.winfo_children()):
            child.destroy()
        rows = getattr(self, "attention_by_id", {})
        if not rows:
            self._sync_attention_toolbar(False, False)
            self.attention_guide_var.set("太好了，当前没有需要人工处理的链接。")
            return
        selected = self.attention_tree.selection()
        if len(selected) != 1 or selected[0] not in rows:
            self._sync_attention_toolbar(False, False)
            self.attention_guide_var.set("请在上方列表点击选中 1 条记录，这里会直接提示下一步怎么处理。")
            return
        row = rows[selected[0]]
        item_id = row["item_id"]
        if row["pre_submit"]:
            self._sync_attention_toolbar(False, False)
            if row.get("error_type") == "mandatory_fields":
                self.attention_guide_var.set(
                    "【无需登记结论】宝贝 {} 在点击提交前因平台必填项或协议条件未满足而中止，线上商品完全没有改动。请先点「复制宝贝 ID」去千牛补齐必填属性或完成相应设置，再点下方按钮继续即可。".format(item_id)
                )
                ttk.Button(self.attention_guide_actions, text="复制宝贝 ID", command=lambda iid=item_id: self._copy_item_id(iid)).pack(side="left", padx=(0, 6))
            else:
                self.attention_guide_var.set(
                    "【无需登记结论】宝贝 {} 在点击提交前停下，线上商品完全没有改动。去浏览器完成验证、扫码登录或切回正确店铺后，点下方按钮继续即可。".format(item_id)
                )
            src_run_id = row.get("source_run_id")
            if src_run_id:
                ttk.Button(
                    self.attention_guide_actions,
                    text="已处理好，按原范围重新预检",
                    command=lambda rid=src_run_id: self.resume_precheck(source_run_id=rid, require_run_id=True),
                ).pack(side="left", padx=(0, 6))
            ttk.Button(self.attention_guide_actions, text="改为检查全部未完成", command=self.precheck_unfinished).pack(side="left")
        elif row["unresolved"]:
            self._sync_attention_toolbar(True, False)
            src_run_id = row.get("source_run_id") or (getattr(self, "snapshot", {}).get("unresolved", {}).get(item_id) or {}).get("run_id")
            self.attention_guide_var.set(
                "【必须先去千牛卖家后台核对再登记】宝贝 {} 已点过提交但结果不明，千万别直接重跑！\n"
                "① 点「复制宝贝 ID」去千牛卖家后台确认线上当前是否已保存为新图；\n"
                "② 辅助画报仅保留更换前留底或失败截图（不含本次回读证据，不能仅凭画报确认已保存）；\n"
                "③ 核对后再点「去登记核查结论」，按千牛实际状态明确选择已保存或未保存。".format(item_id)
            )
            ttk.Button(self.attention_guide_actions, text="复制宝贝 ID", command=lambda iid=item_id: self._copy_item_id(iid)).pack(side="left", padx=(0, 6))
            ttk.Button(self.attention_guide_actions, text="去登记核查结论", command=lambda: self.attention_action("resolve")).pack(side="left", padx=(0, 6))
            if src_run_id:
                ttk.Button(self.attention_guide_actions, text="查看该批次辅助画报",
                           command=lambda rid=src_run_id, iid=item_id: self.open_visual_report(run_id=rid, item_id=iid)).pack(side="left")
        elif row.get("stage_unknown"):
            src_run_id = row.get("source_run_id")
            has_run = isinstance(src_run_id, str) and bool(src_run_id.strip())
            self._sync_attention_toolbar(has_run, False)
            self.attention_guide_var.set(
                "【提交阶段未明，请先去千牛核对】宝贝 {} 的历史告警缺少提交阶段标记，无法确认是否已点过提交，请勿直接重跑或直接重置！\n"
                "请点「复制宝贝 ID」去千牛卖家后台确认线上实际状态后再决定后续操作。".format(item_id)
            )
            ttk.Button(self.attention_guide_actions, text="复制宝贝 ID", command=lambda iid=item_id: self._copy_item_id(iid)).pack(side="left", padx=(0, 6))
            if has_run:
                ttk.Button(self.attention_guide_actions, text="去登记核查结论", command=lambda: self.attention_action("resolve")).pack(side="left", padx=(0, 6))
                ttk.Button(self.attention_guide_actions, text="查看该批次辅助画报",
                           command=lambda rid=src_run_id, iid=item_id: self.open_visual_report(run_id=rid, item_id=iid)).pack(side="left")
        else:
            src_run_id = row.get("source_run_id")
            has_run = isinstance(src_run_id, str) and bool(src_run_id.strip())
            self._sync_attention_toolbar(has_run, True)
            self.attention_guide_var.set(
                "【去千牛处理后再重置】宝贝 {} 因平台提示中止。请查看上方「平台原文」并在千牛后台补齐/处理好，再点「将模块重置为待办」准备重跑。".format(item_id)
            )
            ttk.Button(self.attention_guide_actions, text="复制宝贝 ID", command=lambda iid=item_id: self._copy_item_id(iid)).pack(side="left", padx=(0, 6))
            ttk.Button(self.attention_guide_actions, text="将模块重置为待办", command=lambda: self.attention_action("reset")).pack(side="left")

    def _refresh_attention(self):
        selected = self.attention_tree.selection()
        self.attention_tree.delete(*self.attention_tree.get_children())
        rows = attention_rows(
            self.snapshot["tasks"],
            self.snapshot["modules"],
            self.snapshot["latest"],
            self.snapshot["unresolved"],
            resolve_targets=self.snapshot.get("resolve_targets"),
            unknown_stage=self.snapshot.get("unknown_stage"),
        )
        self.attention_by_id = {row["item_id"]: row for row in rows}
        for row in rows:
            values = list(row["values"])
            values[2] += "；" + row["guidance"]
            self.attention_tree.insert("", "end", iid=row["item_id"], values=values, tags=("attention",))
        kept = [item for item in selected if self.attention_tree.exists(item)]
        if kept:
            self.attention_tree.selection_set(kept)
        elif rows and self.attention_tree.exists(rows[0]["item_id"]):
            self.attention_tree.selection_set([rows[0]["item_id"]])
        if hasattr(self, "notebook") and hasattr(self, "tabs") and "待人工" in self.tabs:
            try:
                self.notebook.tab(self.tabs["待人工"], text="待人工 ({})".format(len(rows)) if rows else "待人工")
            except (AttributeError, tk.TclError):
                pass
        self._update_attention_guide()
        self._update_guide_bar()

    def attention_action(self, action):
        ids = self.attention_tree.selection()
        if len(ids) != 1:
            self._error("请选择一个待人工链接。")
            return
        row = self.attention_by_id[ids[0]]
        if row["pre_submit"]:
            extra = "本次是模拟场景，可切换到“正常成功”后重新预检运行。" if getattr(self, "driver_mode", "fake") == "fake" else "请到浏览器处理验证、登录或店铺问题，再重新预检运行。"
            self._error("此链接在提交前中止，没有需要核查的提交结果。" + row["guidance"] + extra)
            return
        if row.get("stage_unknown"):
            if action == "reset":
                self._error("该历史告警缺少提交阶段标记，无法确认是否已点过提交，禁止直接重置为待办；请先去千牛卖家后台核对线上实际状态。")
                return
            src_run_id = row.get("source_run_id")
            if not isinstance(src_run_id, str) or not src_run_id.strip():
                self._error("该历史告警缺少提交阶段标记与来源批次编号，无法在界面按批次核销；请先去千牛卖家后台核对线上实际状态并核查历史运行记录。")
                return
        elif row.get("unresolved") and action == "reset":
            self._error("上次提交结果未确认，请先登记已保存或未保存的核查结论，禁止直接重置为待办。")
            return
        self.manual_dialog(ids[0], action, row["modules"], source_run_id=row.get("source_run_id"))

    def manual_dialog(self, item_id, action, modules, source_run_id=None):
        if not self._idle():
            return
        snapshot = self.snapshot if isinstance(getattr(self, "snapshot", None), dict) else {}
        unresolved_map = snapshot.get("unresolved") if isinstance(snapshot.get("unresolved"), dict) else {}
        targets_map = snapshot.get("resolve_targets") if isinstance(snapshot.get("resolve_targets"), dict) else {}
        unknown_stage_map = snapshot.get("unknown_stage") if isinstance(snapshot.get("unknown_stage"), dict) else {}
        pending_entry = unresolved_map.get(item_id) if isinstance(unresolved_map, dict) else None
        unknown_entry = unknown_stage_map.get(item_id) if isinstance(unknown_stage_map, dict) else None
        target = targets_map.get(item_id) if isinstance(targets_map, dict) else None
        is_stage_unknown = bool(
            unknown_entry is not None
            or getattr(self, "attention_by_id", {}).get(item_id, {}).get("stage_unknown")
            or (isinstance(target, dict) and target.get("stage_unknown"))
        )
        no_reset_allowed = bool(is_stage_unknown or item_id in unresolved_map)
        if action == "reset" and item_id in unresolved_map:
            self._error("上次提交结果未确认，请到“待人工”先登记已保存或未保存的核查结论，再决定是否重置。")
            return
        if action == "reset" and is_stage_unknown:
            self._error("该历史告警缺少提交阶段标记，无法确认是否已点过提交，不能直接重置为待办；请先去千牛卖家后台核对线上实际状态。")
            return
        if action == "resolve" and isinstance(target, dict):
            pinned_run_id = source_run_id or target.get("run_id") or ((unknown_entry or {}).get("run_id") if isinstance(unknown_entry, dict) else None)
            target_names = set(target.get("module_names") or ())
            resolved_modules = [m for m in MODULE_ORDER if m in target_names]
            can_save = False if is_stage_unknown else bool(target.get("can_save") and resolved_modules and pinned_run_id)
        else:
            pinned_run_id = (
                source_run_id
                or ((pending_entry or {}).get("run_id") if isinstance(pending_entry, dict) else None)
                or ((unknown_entry or {}).get("run_id") if isinstance(unknown_entry, dict) else None)
            )
            raw_expected = (pending_entry or {}).get("expected_modules") if isinstance(pending_entry, dict) else None
            parsed_mods, all_valid = parse_expected_modules(raw_expected)
            resolved_modules = [m["module"] for m in parsed_mods]
            can_save = False if is_stage_unknown else bool(
                action == "resolve" and isinstance(pending_entry, dict) and all_valid and resolved_modules and pinned_run_id
            )
            if not resolved_modules:
                resolved_modules = [m for m in MODULE_ORDER if m in (modules or ())]
        if resolved_modules:
            module_labels_text = "、".join(MODULE_LABELS[m] for m in resolved_modules if m in MODULE_LABELS) or "当前待人工模块"
        else:
            module_labels_text = "本条链接（无待人工模块，仅解除阶段未明挂起）" if action == "resolve" else "当前待人工模块"
        win = tk.Toplevel(self.root)
        self.task_windows.append(win)
        win.title("登记核查结论" if action == "resolve" else "重置为待办")
        win.geometry("740x520")
        frame = ttk.Frame(win, padding=15)
        frame.pack(fill="both", expand=True)
        id_row = ttk.Frame(frame)
        id_row.pack(fill="x")
        id_text = "宝贝ID：" + item_id + ("（核查批次：{}）".format(pinned_run_id) if pinned_run_id else "")
        ttk.Label(id_row, text=id_text).pack(side="left")
        copied_var = tk.StringVar()
        ttk.Button(id_row, text="复制宝贝 ID", command=lambda: self._copy_item_id(item_id, copied_var)).pack(side="left", padx=8)
        ttk.Label(id_row, textvariable=copied_var, foreground="#167044").pack(side="left")
        outcome = tk.StringVar(value="")
        module_vars = {}
        if action == "resolve":
            ttk.Label(
                frame,
                text="本次提交涉及模块（选「已保存」将一并结案为已完成）：{}".format(module_labels_text),
                wraplength=680,
                foreground="#27465a",
            ).pack(anchor="w", pady=(8, 2))
            if not can_save:
                hint_text = (
                    "该记录提交阶段未明或提交结果尚未确认，已禁用「已保存」；请核对千牛线上确为旧内容后再登记「未保存」（当前状态禁止直接重置）。"
                    if no_reset_allowed else
                    "当前无法确认原提交批次的完整模块与期望指纹，已禁用「已保存」；请选择「未保存」或改用「将模块重置为待办」。"
                )
                ttk.Label(
                    frame,
                    text=hint_text,
                    wraplength=680,
                    foreground="#b42318",
                ).pack(anchor="w", pady=(0, 4))
            ttk.Label(frame, text="请先在千牛卖家后台核对线上商品当前状态，再明确选择核查结果（不会自动改线上商品）：", wraplength=680).pack(anchor="w", pady=(2, 4))
            ttk.Radiobutton(
                frame,
                text="上述全部模块在线上均已生效（登记为「已保存」；若仅部分生效请勿选此项）",
                variable=outcome,
                value="已保存",
                state="normal" if can_save else "disabled",
            ).pack(anchor="w", pady=2)
            ttk.Radiobutton(frame, text="上述模块线上仍为旧内容 / 未生效（登记为「未保存」，退回待办下次重跑）", variable=outcome, value="未保存").pack(anchor="w", pady=2)
        else:
            ttk.Label(frame, text="勾选要重新更换的模块。不会立即保存页面；下次运行才处理。").pack(anchor="w", pady=8)
            group = ttk.Frame(frame)
            group.pack(fill="x")
            for i, module in enumerate(MODULE_ORDER):
                var = tk.BooleanVar(value=module in resolved_modules)
                module_vars[module] = var
                ttk.Checkbutton(group, text=MODULE_LABELS[module], variable=var).grid(row=i // 3, column=i % 3, sticky="w", padx=7, pady=4)
        ttk.Label(frame, text="核查依据 / 重置原因（必填，可点下方常用语句快捷填入）").pack(anchor="w", pady=(12, 4))
        quick_bar = ttk.Frame(frame)
        quick_bar.pack(fill="x", pady=(0, 4))
        reason = tk.Text(frame, height=4, width=65)
        def fill_reason(text, preset_outcome=None):
            reason.delete("1.0", "end")
            reason.insert("1.0", text)
            if preset_outcome is not None:
                outcome.set(preset_outcome)
        if action == "resolve":
            presets = [("已看千牛：全部仍为旧内容", "已在千牛后台核对，以下模块线上仍为旧内容未保存：" + module_labels_text, "未保存")]
            if can_save:
                presets.insert(0, ("已看千牛：全部已生效", "已在千牛后台核对，以下全部模块均已保存为新内容：" + module_labels_text, "已保存"))
        else:
            presets = [
                ("已补齐必填属性", "已在千牛补齐必填属性，准备重跑", None),
                ("已修正本地素材", "已修正本地素材，准备重新更换", None),
                ("确认需要重新覆盖", "确认需要重新覆盖线上素材", None),
            ]
        for label, text, preset_outcome in presets:
            ttk.Button(quick_bar, text=label, command=lambda t=text, o=preset_outcome: fill_reason(t, o)).pack(side="left", padx=(0, 6))
        reason.pack(fill="x")
        errors = tk.StringVar()
        tk.Label(frame, textvariable=errors, foreground="#b42318", wraplength=620).pack(anchor="w")
        def save():
            chosen = [m for m, var in module_vars.items() if var.get()]
            result = {"已保存": "saved", "未保存": "not_saved"}.get(outcome.get())
            why = reason.get("1.0", "end").strip()
            problems = validate_attention_action(action, item_id, why, modules=chosen, outcome=result if action == "resolve" else None, unresolved=item_id in self.snapshot["unresolved"])
            if problems:
                errors.set("；".join(problems))
                return
            kwargs = {"item_id": item_id, "reason": why}
            if action == "resolve":
                if not isinstance(pinned_run_id, str) or not pinned_run_id.strip():
                    errors.set(
                        "缺少明确的核查批次编号，无法登记核查结论；请先核对千牛线上实际状态并刷新「待人工」后重试。"
                        if no_reset_allowed else
                        "缺少明确的核查批次编号，无法登记核查结论；请刷新「待人工」后重试或改用「将模块重置为待办」。"
                    )
                    return
                if result == "saved" and not can_save:
                    errors.set("当前无法确认原提交批次的完整模块与期望指纹，禁止登记「已保存」。")
                    return
                kwargs["outcome"] = result
                kwargs["source_run_id"] = pinned_run_id.strip()
            else:
                kwargs["modules"] = chosen
            self._send(action, lambda value: (win.destroy(), self._changed()), **kwargs)
        ttk.Button(frame, text="登记", command=save).pack(anchor="e", pady=8)

    def open_pending_review(self):
        if not self._idle():
            return
        state = getattr(self, "pending_reviews_state", "unknown")
        if state == "loading":
            if getattr(self, "_pending_reviews_inflight", False):
                self._pending_reviews_open_after = True
                self.status.set("正在检查待审核尺码表，检查完成后将自动打开。")
            elif hasattr(self, "service") and self.service is not None and hasattr(self.service, "submit"):
                self._request_pending_reviews(open_after=True)
            else:
                self.status.set("正在检查待审核尺码表，请稍候再试。")
            return
        ids = list(getattr(self, "pending_review_ids", []))
        if ids:
            return self._open_review_for(ids, False)
        if state == "unknown" and hasattr(self, "service") and self.service is not None and hasattr(self.service, "submit"):
            self._request_pending_reviews(open_after=True)
            return
        self._error("当前任务中没有待审核的尺码表；若刚在整理台新增了尺码截图，请先在整理台点「完成整理，同步到桌面」。")

    def open_review(self, include_reviewed):
        if not self._idle():
            return
        if not self.selected_ids():
            self._error("请先在任务表选中有尺码截图的链接。")
            return
        return self._open_review_for(self.selected_ids(), include_reviewed)

    def _open_review_for(self, item_ids, include_reviewed):
        if self.review_window and not self.review_window.closed:
            self.review_window.window.lift()
            return
        from toolbox.gui.review import ReviewWindow
        self.review_window = ReviewWindow(self.root, self.service, item_ids, on_saved=self._changed, include_reviewed=include_reviewed,
                                          weight_option_getter=self.weight_jin_to_kg.get)

    def _build_settings(self):
        tab = self.tabs["设置"]
        from toolbox.version import VERSION
        ttk.Label(tab, text="淘宝链接优化工具 v" + VERSION).pack(anchor="w", pady=5)
        ttk.Button(tab, text="运行环境自检", command=self.run_env_check).pack(anchor="w", pady=5)
        ttk.Label(tab, text="工作模式（任务和运行记录分别保存）").pack(anchor="w", pady=5)
        self.driver_var = tk.StringVar(value="fake")
        for value, label in (("fake", "模拟模式"), ("real", "真实模式")):
            ttk.Radiobutton(tab, text=label, variable=self.driver_var, value=value,
                            command=self.switch_mode).pack(anchor="w")
        self.browser_frame = ttk.LabelFrame(tab, text="真实模式浏览器设置", padding=12)
        self.browser_connection = tk.StringVar(value="launch")
        ttk.Radiobutton(self.browser_frame, text="程序自己启动浏览器（Windows：Edge；macOS：Chrome）",
                        variable=self.browser_connection, value="launch", command=self._browser_connection_changed).pack(anchor="w")
        ttk.Radiobutton(self.browser_frame, text="接入已经开着的浏览器",
                        variable=self.browser_connection, value="cdp", command=self._browser_connection_changed).pack(anchor="w")
        address = ttk.Frame(self.browser_frame)
        address.pack(fill="x", pady=8)
        ttk.Label(address, text="调试地址").pack(side="left")
        self.browser_address = tk.StringVar()
        self.browser_address_entry = ttk.Entry(address, textvariable=self.browser_address, width=55)
        self.browser_address_entry.pack(side="left", padx=8)
        self.browser_error = tk.StringVar()
        tk.Label(self.browser_frame, textvariable=self.browser_error, foreground="#b42318", wraplength=950).pack(anchor="w")
        ttk.Button(self.browser_frame, text="保存浏览器设置", command=self.save_browser_settings).pack(anchor="w")
        notify = ttk.LabelFrame(tab, text="挂机通知（默认关闭）", padding=10)
        notify.pack(fill="x", pady=8)
        self.notification_enabled = tk.BooleanVar(value=False)
        self.notification_provider = tk.StringVar(value="wecom")
        self.notification_url = tk.StringVar()
        ttk.Checkbutton(notify, text="启用停批及完工通知", variable=self.notification_enabled).pack(side="left")
        ttk.Combobox(notify, textvariable=self.notification_provider, values=["wecom", "dingtalk"], state="readonly", width=10).pack(side="left", padx=6)
        ttk.Entry(notify, textvariable=self.notification_url, show="•", width=42).pack(side="left", padx=6)
        ttk.Button(notify, text="保存通知设置", command=self.save_notification_settings).pack(side="left")
        self.shop_settings_label = ttk.Label(tab, textvariable=self.shop_binding, wraplength=950)
        self.data_path_var = tk.StringVar()
        ttk.Label(tab, textvariable=self.data_path_var, wraplength=1000).pack(anchor="w", pady=20)
        ttk.Button(tab, text="打开当前模式数据目录", command=lambda: self.open_path(self.service.db_path.parent)).pack(anchor="w")
        ttk.Label(tab, text="程序会记住上次工作模式、素材根目录、有效方案和窗口大小。\n"
                  "真实模式会修改正在出售的链接。尺寸表目前只在一个类目、一个链接上验证过。",
                  wraplength=1000).pack(anchor="w", pady=20)
        self._browser_connection_changed()

    def run_env_check(self):
        self._send("env_check", callback=lambda report: messagebox.showinfo(
            "运行环境自检", report['text'], parent=self.root))

    def _browser_connection_changed(self):
        self.browser_address_entry.configure(state="normal" if self.browser_connection.get() == "cdp" else "disabled")

    def save_notification_settings(self):
        if not self._idle():
            return
        def saved(settings):
            self.settings = settings
            self.notification_url.set(settings["notification"]["url"])
            self.status.set("通知设置已保存")
        self._send("settings_save", saved, settings={"notification": {
            "enabled": self.notification_enabled.get(), "provider": self.notification_provider.get(),
            "url": self.notification_url.get()}})

    def _shops_loaded(self, result):
        self.shop = result.get("shop", getattr(self, "shop", None))
        self.shops = result.get("shops", getattr(self, "shops", []))
        if hasattr(self, "shop_combo"):
            self.shop_combo.configure(values=[row["display_name"] for row in self.shops])
            self.shop_var.set(self.shop["display_name"] if self.shop else "")
            self.shop_binding.set(("绑定淘宝店铺：" + self.shop["bound_shop_name"]
                                   if self.shop.get("bound_shop_name") else "首次自检后绑定店铺") if self.shop else "")
            self._shop_controls()

    def _shops_changed_view(self, result):
        self._shops_loaded(result)
        self._update_mode_view()

    def _shop_controls(self):
        if hasattr(self, "mode_switch_button"):
            idle = not self.running and not self.mode_switching and not self.closing
            self.mode_switch_button.configure(state="normal" if idle else "disabled")
        if not hasattr(self, "shop_combo"):
            return
        available = self.driver_mode == "real" and not self.running and not self.mode_switching and not self.closing
        self.shop_combo.configure(state="readonly" if available else "disabled")
        for button in (self.shop_add_button, self.shop_rename_button):
            button.configure(state="normal" if available else "disabled")

    def _shop_idle(self):
        if not self._idle() or self.driver_mode != "real":
            return False
        if self.review_window and not self.review_window.closed:
            self._error("请先完成或关闭尺码审核窗口，再修改店铺空间。")
            return False
        return True

    def switch_shop(self):
        if not self._shop_idle():
            self._shops_loaded({})
            return
        row = next((row for row in self.shops if row["display_name"] == self.shop_var.get()), None)
        if row and row["shop_id"] != self.shop["shop_id"]:
            self.mode_switching = True
            self._shop_controls()
            self._send("shop_switch", self._switched_mode, shop_id=row["shop_id"])

    def create_shop(self):
        if self._shop_idle():
            name = simpledialog.askstring("新增店铺空间", "空间显示名（首次自检确认后绑定淘宝店铺）", parent=self.root)
            if name:
                self._send("shop_create", self._shops_changed_view, display_name=name)

    def rename_shop(self):
        if self._shop_idle() and self.shop:
            name = simpledialog.askstring("重命名空间", "新的空间显示名（淘宝店铺绑定不变）", parent=self.root)
            if name:
                self._send("shop_rename", self._shops_changed_view, shop_id=self.shop["shop_id"], display_name=name)

    def save_browser_settings(self):
        if not self._idle():
            return
        try:
            browser = browser_form(self.browser_connection.get(), self.browser_address.get())
        except ValueError as exc:
            self.browser_error.set(str(exc))
            return
        def saved(settings):
            self.settings = settings
            self.browser_error.set("")
            self.confirmed_shop = ""
            self._update_mode_view()
            self._invalidate()
            self.status.set("浏览器设置已保存，下次运行先自检并确认店铺。")
        self._send("settings_save", saved, settings=dict(self.settings, browser=browser))

    def quick_switch_mode(self):
        target = "fake" if getattr(self, "driver_mode", "fake") == "real" else "real"
        self.driver_var.set(target)
        self.switch_mode()

    def switch_mode(self):
        current = getattr(self, "driver_mode", "fake")
        requested = self.driver_var.get()
        if requested == current:
            return
        if not self._idle():
            self.driver_var.set(current)
            return
        if self.review_window and not self.review_window.closed:
            self.driver_var.set(current)
            self._error("请先完成或关闭尺码审核窗口，再切换模式。")
            return
        confirmed = requested != "real" or messagebox.askyesno("切换到真实模式", REAL_MODE_CONFIRMATION, parent=self.root)
        if not confirmed:
            self.driver_var.set(current)
            return
        self.mode_switching = True
        self._send("mode_switch", self._switched_mode, driver=requested, confirmed=confirmed)

    def _switched_mode(self, result):
        self.mode_switching = False
        self.driver_mode = result["driver"]
        self.settings["driver"] = self.driver_mode
        if "active_shop_id" in result:
            self.settings["active_shop_id"] = result["active_shop_id"]
        self._shops_loaded(result)
        if hasattr(self, "auto_var"):
            self.auto_var.set(False)
        self.confirmed_shop = ""
        for window in getattr(self, "task_windows", []):
            if window.winfo_exists():
                window.destroy()
        self.task_windows = []
        if self.reader:
            self.reader.close()
        self.reader = GuiReader(result["db_path"], require_real=self.driver_mode == "real")
        self.current_run = None
        self.report_path = None
        self.processed = set()
        self.last_selection = ()
        self.pending_review_ids = []
        self.pending_reviews_state = "unknown"
        self._pending_reviews_inflight = False
        self._pending_reviews_dirty = False
        self._pending_reviews_open_after = False
        self._pending_reviews_seq = getattr(self, "_pending_reviews_seq", 0) + 1
        self.last_run_id = None
        self.last_run_attempt_seq = getattr(self, "last_run_attempt_seq", 0) + 1
        self.last_run_scope_label = None
        self.last_run_selected_ids = []
        if hasattr(self, "quick_review_button"):
            self.quick_review_button.configure(text="② 一键审核待审尺码表")
        self.tasks_tree.selection_set([])
        self.precheck_result = None
        self._invalidate()
        self._render_precheck()
        self.run_var.set("")
        self.summary_var.set("")
        self.progress_var.set("尚未开始")
        self.countdown_var.set("下一个：无等待")
        self._set_alert("")
        self.log_formatter = EventLogFormatter()
        set_text(self.run_log, "")
        set_text(self.import_log, "已切换任务数据源，请在当前模式下导入要处理的链接。")
        self._update_mode_view()
        self.refresh()
        self._send("capabilities", self._capabilities_loaded)
        self.status.set(mode_identity(self.driver_mode)["tasks"] + "；请重新预检。")

    def _capabilities_loaded(self, result):
        self.capability_states = result.get("modules", {})
        self.registry_error = result.get("registry_error", "")
        removed = []
        for name, control in self.module_checks.items():
            state = self.capability_states.get(name, "unavailable") if self.driver_mode == "real" else "verified"
            suffix = {"unavailable": "（尚未接入）", "dry": "（仅演练）", "authorized": "", "verified": ""}.get(state, "（尚未接入）")
            control.configure(text=MODULE_LABELS[name] + suffix, state="disabled" if state == "unavailable" else "normal")
            if state == "unavailable" and self.module_vars[name].get():
                self.module_vars[name].set(False)
                removed.append(name)
        if removed:
            self.plan_error.set("已取消尚未接入的模块：" + "、".join(MODULE_LABELS[name] for name in removed))
        elif self.registry_error and self.driver_mode == "real":
            self.plan_error.set(self.registry_error + "；已接入模块仍可演练。")
        self._invalidate()

    def _update_mode_view(self):
        identity = mode_identity(self.driver_mode, self.confirmed_shop, getattr(self, "shop", None))
        self.root.title(identity["title"])
        self.mode_banner.configure(text=identity["banner"], background=identity["background"], foreground=identity["foreground"])
        if hasattr(self, "banner_frame"):
            self.banner_frame.configure(background=identity["background"])
        if hasattr(self, "mode_switch_button"):
            self.mode_switch_button.configure(text="切回模拟模式" if self.driver_mode == "real" else "切换到真实模式")
        self.task_mode_var.set(identity["tasks"])
        self.driver_var.set(self.driver_mode)
        self.data_path_var.set("当前模式数据目录：{}\n状态库、运行记录、留底、报告和预传台账分别保存；方案、窗口设置共用。".format(self.service.db_path.parent))
        if self.driver_mode == "real":
            self.practice_frame.pack_forget()
            self.browser_frame.pack(fill="x", pady=12)
            if hasattr(self, "shop_bar"):
                anchor = getattr(self, "banner_frame", self.mode_banner)
                self.shop_bar.pack(fill="x", after=anchor)
                self.shop_settings_label.pack(anchor="w", pady=6)
        else:
            self.practice_frame.pack(fill="x", after=self.run_controls, pady=(0, 6))
            self.browser_frame.pack_forget()
            if hasattr(self, "shop_bar"):
                self.shop_bar.pack_forget()
                self.shop_settings_label.pack_forget()
        self._shops_loaded({})
        self.start_button.configure(text="按当前方案开始运行（先自检）" if self.driver_mode == "real" else "按当前方案开始模拟运行")
        self.auto_label.configure(text="我确认使用自动模式：本批符合条件的{}链接将自动提交".format("真实店铺" if self.driver_mode == "real" else "模拟"))
        help_text = ATTENTION_HELP
        if self.driver_mode == "real":
            help_text = help_text.replace("本阶段为模拟模式，提示和保存结果均来自假驱动。", "真实模式：请在浏览器核对店铺和提交结果，不确定时不要登记已保存。")
        self.attention_help_label.configure(text=help_text)

    def _selfcheck_confirmation(self, event):
        evidence = event["evidence"]
        win = tk.Toplevel(self.root)
        self.confirm_window = win
        self.confirm_request_id = event["request_id"]
        win.title("真实模式 · 确认店铺及只读自检结果")
        win.geometry("800x570")
        win.transient(self.root)
        set_text(text_box(win, 21), selfcheck_text(evidence))
        self.status.set("只读自检已通过，等待确认店铺后开始运行。")
        def answer(confirmed):
            if confirmed:
                self.confirmed_shop = evidence.get("shop_name", "")
                self._update_mode_view()
            self._send("selfcheck_confirm", lambda result: None, request_id=event["request_id"], confirmed=confirmed)
            win.destroy()
            if self.confirm_request_id == event["request_id"]:
                self.confirm_window = None
                self.confirm_request_id = None
        bar = ttk.Frame(win, padding=12)
        bar.pack(fill="x")
        ttk.Button(bar, text="确认店铺，开始本批运行", command=lambda: answer(True)).pack(side="left", padx=8)
        ttk.Button(bar, text="取消，不运行", command=lambda: answer(False)).pack(side="left")
        win.protocol("WM_DELETE_WINDOW", lambda: answer(False))

    def _restore_settings(self, settings):
        self.settings = settings
        if hasattr(self, "notification_url"):
            notification = settings.get("notification", {})
            self.notification_enabled.set(notification.get("enabled", False))
            self.notification_provider.set(notification.get("provider", "wecom"))
            self.notification_url.set(notification.get("url", ""))
        if hasattr(self, "driver_var"):
            self.driver_mode = settings.get("driver", getattr(self, "driver_mode", "fake"))
            self._update_mode_view()
            browser = settings.get("browser", {})
            self.browser_connection.set(browser.get("connection", "launch"))
            self.browser_address.set(browser.get("cdp_url") or "")
            self._browser_connection_changed()
        self.last_root = settings.get("material_root", "")
        geometry = settings.get("geometry", "")
        if geometry:
            try:
                self.root.geometry(geometry)
            except tk.TclError:
                pass
        if settings.get("plan"):
            try:
                self._load_form(settings["plan"])
            except (PlanError, KeyError, TypeError, ValueError) as exc:
                self._load_form(default_plan())
                self.status.set("上次方案无法恢复，已使用默认方案：" + str(exc))

    def open_path(self, path):
        if not path:
            self._error("还没有可打开的报告，请先完成一批运行。")
            return
        self._send("open_path", lambda result: None, path=str(path))

    def request_close(self):
        if self.closing:
            return
        if self.running and not messagebox.askyesno("停止并退出", "当前仍在运行。确认请求停止并等待安全收尾后退出？\n已进入提交的链接会完成保存确认与回读，请勿强制结束程序。", parent=self.root):
            return
        if self.review_window and not self.review_window.closed:
            self.review_window.close()
            if not self.review_window.closed:
                return
        settings = dict(self.settings, material_root=self.last_root, geometry=self.root.geometry())
        try:
            settings["plan"] = self._plan()
        except PlanError:
            pass
        self.close_settings_future = self.service.submit("settings_save", settings=settings)
        self.closing = True
        if self.confirm_window:
            self.confirm_window.destroy()
            self.confirm_window = None
            self.confirm_request_id = None
        self.status.set("正在等待安全收尾后退出…")
        # 等设置写入完成再关闭服务，避免 closing 标记拒绝已排队的保存命令。



class StudioLauncherApp:
    """Tk 负责原生对话框和进程寿命，工作台负责 Web 状态与事件。"""

    PICKER_TIMEOUT = 180
    PICKER_BUSY = "已有系统文件选择窗口正在打开，请先完成选择"

    def __init__(self, root, service, *, open_browser=True, browser_opener=None):
        from toolbox.gui.web_console import StudioWebServer

        self.root, self.service = root, service
        self.browser_opener = browser_opener or webbrowser.open
        self.picker_queue = Queue()
        self._picker_lock = Lock()
        self._picker_active = None
        self._picker_showing = False
        self._picker_blocked = False
        self.closing = False
        self.handoff = None
        self.shutdown = None
        self.started = service.ready
        root.title("淘宝工具箱 · Studio")
        root.geometry("440x240")
        root.configure(background="#F5F4F1")
        root.protocol("WM_DELETE_WINDOW", self.request_close)
        configure_display(root)
        card = ttk.Frame(root, padding=18)
        card.pack(fill="both", expand=True)
        ttk.Label(card, text="淘宝链接优化工具", font="TkHeadingFont").pack(anchor="w")
        self.status = tk.StringVar(master=root, value="正在启动本地工作台…")
        ttk.Label(card, textvariable=self.status, wraplength=390).pack(anchor="w", pady=(5, 12))
        ttk.Button(card, text="打开 Web 主控台", command=self.open_console).pack(fill="x", pady=2)
        ttk.Button(card, text="打开素材整理台", command=lambda: self.open_console("#organizer")).pack(fill="x", pady=2)
        ttk.Button(card, text="切换为经典桌面窗口（备用）", command=self.request_classic).pack(fill="x", pady=2)
        ttk.Button(card, text="安全退出", command=self.request_close).pack(fill="x", pady=2)
        self.auto_open = open_browser
        self.root.after(40, self._poll)
        self.studio = StudioWebServer(service, path_picker=self.pick_path)

    def open_console(self, fragment=""):
        if self.closing or self.handoff is not None:
            return
        try:
            opened = self.browser_opener(self.studio.mint_bootstrap_url(fragment))
        except Exception:
            opened = False
        if opened is False:
            self.status.set("默认浏览器未打开，请再次点击或切换为经典桌面窗口。")

    def pick_path(self, kind, purpose=None):
        answer = Future()
        with self._picker_lock:
            if self._picker_blocked:
                return ""
            if self._picker_active is not None or self._picker_showing:
                raise RuntimeError(self.PICKER_BUSY)
            self._picker_active = answer
            self.picker_queue.put((kind, purpose, answer))
        try:
            return answer.result(timeout=self.PICKER_TIMEOUT)
        except TimeoutError:
            with self._picker_lock:
                if not answer.done():
                    answer.set_exception(RuntimeError("等待系统文件选择超时，请关闭选择窗口后重试"))
                    self._clear_picker_queue()
            return answer.result()
        finally:
            with self._picker_lock:
                if self._picker_active is answer:
                    self._picker_active = None

    def _clear_picker_queue(self):
        while True:
            try:
                _, _, answer = self.picker_queue.get_nowait()
            except Empty:
                return
            if not answer.done():
                answer.set_result("")

    def _drain_pickers(self):
        with self._picker_lock:
            self._picker_blocked = True
            answer, self._picker_active = self._picker_active, None
            if answer is not None and not answer.done():
                answer.set_result("")
            self._clear_picker_queue()

    def _resume_commands(self):
        self.studio.resume_commands()
        with self._picker_lock:
            self._picker_blocked = False

    def close(self):
        self._drain_pickers()
        self.studio.close()

    def _service_picker(self):
        with self._picker_lock:
            try:
                kind, purpose, answer = self.picker_queue.get_nowait()
            except Empty:
                return
            if answer.done():
                return
            self._picker_showing = True
        options = {"parent": self.root}
        if kind == "open":
            options["filetypes"] = [("任务表", "*.csv *.xlsx")]
        if kind == "save":
            suffix = ".zip" if purpose == "diagnostics" else ".xlsx"
            options.update(defaultextension=suffix, filetypes=[("导出文件", "*" + suffix)])
        value, error = "", None
        try:
            try:
                self.root.deiconify()
                self.root.lift()
                self.root.attributes("-topmost", True)
                self.root.update_idletasks()
            except tk.TclError:
                pass
            if not answer.done():
                picker = {"directory": filedialog.askdirectory, "open": filedialog.askopenfilename,
                          "save": filedialog.asksaveasfilename}[kind]
                value = picker(**options) or ""
        except Exception as exc:
            error = exc
        finally:
            try:
                self.root.attributes("-topmost", False)
            except tk.TclError:
                pass
            with self._picker_lock:
                self._picker_showing = False
                if not answer.done():
                    if error is None:
                        answer.set_result(value)
                    else:
                        answer.set_exception(error)

    def _poll(self):
        self._service_picker()
        if self.started is not None and self.started.done():
            try:
                self.started.result()
            except Exception as exc:
                self.status.set("启动失败：" + str(exc))
            else:
                self.status.set("本地工作台已就绪。请保留此窗口以便安全退出。")
                if self.auto_open:
                    self.open_console()
            self.started = None
        if self.handoff is not None and self.handoff.done():
            try:
                self.handoff.result()
            except Exception as exc:
                self.handoff = None
                self._resume_commands()
                self.status.set(str(exc))
            else:
                self.close()
                for widget in self.root.winfo_children():
                    widget.destroy()
                ToolboxApp(self.root, self.service, initial_ready=self.handoff)
                return
        if self.shutdown is not None and self.shutdown.done():
            try:
                self.shutdown.result()
            except Exception as exc:
                self.shutdown = None
                self.closing = False
                self._resume_commands()
                self.status.set("安全退出失败，请重试：" + str(exc))
            else:
                self.close()
                self.root.destroy()
                return
        self.root.after(60, self._poll)

    def request_classic(self):
        if self.closing or self.handoff is not None:
            return
        if self.service.is_running:
            self.status.set("请等待批次安全结束后再切换。")
            return
        self.studio.suspend_commands()
        self._drain_pickers()
        self.handoff = self.service.submit("studio_handoff")

    def request_close(self):
        if self.closing or self.handoff is not None:
            return
        if self.service.is_running and not messagebox.askyesno(
                "停止并退出", "确认停止并等待安全收尾后退出？已进入提交的链接会完成保存确认与回读。",
                parent=self.root):
            return
        self.closing = True
        self.studio.suspend_commands()
        self._drain_pickers()
        self.status.set("正在等待后台安全退出…")
        self.shutdown = self.service.close()


def main(argv=None):
    from toolbox.gui.service import ToolboxService

    parser = argparse.ArgumentParser(description="淘宝链接优化工具")
    parser.add_argument("--classic", action="store_true", help="启用经典桌面窗口")
    parser.add_argument("--no-browser", action="store_true", help="仅启动工作台，不自动打开浏览器")
    args = parser.parse_args(argv)
    classic = args.classic or os.environ.get("TOOLBOX_GUI_CLASSIC") == "1"
    enable_dpi()
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        if args.no_browser and not classic:
            return _headless_studio(ToolboxService())
        print("无法启动图形界面，请在有桌面显示的环境运行：{}".format(exc), file=sys.stderr)
        return 1
    service = ToolboxService()
    launcher = None
    try:
        if classic:
            ToolboxApp(root, service)
        else:
            launcher = StudioLauncherApp(root, service, open_browser=not args.no_browser)
        root.mainloop()
    finally:
        try:
            if launcher is not None:
                launcher.close()
        finally:
            if not service.is_closed:
                service.close().result()
    return 0


def _headless_studio(service):
    from toolbox.gui.web_console import StudioWebServer

    studio = StudioWebServer(service)
    try:
        service.ready.result()
        print("在本机浏览器打开 " + studio.bootstrap_url, flush=True)
        while not service.is_closed:
            studio._closed.wait(1)
    except KeyboardInterrupt:
        studio.suspend_commands()
    finally:
        try:
            service.close().result()
        finally:
            studio.close()
    return 0
