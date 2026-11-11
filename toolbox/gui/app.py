"""Tk 控件与后台服务的薄连接；所有文件处理及写入都发往服务。"""
import ctypes
import os
from pathlib import Path
from queue import Empty
import sys
import tkinter as tk
from tkinter import filedialog, font, messagebox, simpledialog, ttk

from toolbox.engine.plan import PRESETS, default_plan, preset_plan, PlanError
from toolbox.gui.presentation import (
    ATTENTION_HELP, attention_rows, confirmation_text, filter_tasks, form_to_plan,
    plan_to_form, task_row, validate_attention_action,
    import_result_text, pacing_warnings, PACING_FIELDS,
    EventLogFormatter, batch_result_text, recent_event_lines, run_status_text,
    PRECHECK_FILTER_LABELS, precheck_groups,
)
from toolbox.gui.reader import GuiReader
from toolbox.models import MODULE_LABELS, MODULE_ORDER, STATUS_LABELS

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
    def __init__(self, root, service):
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
        self.confirm_window = None
        self.confirm_request_id = None
        self.current_run = None
        self.report_path = None
        self.processed = set()
        self.log_formatter = EventLogFormatter()
        self.last_root = ""
        self.settings = {}
        root.title("淘宝链接优化工具 · 模拟模式")
        root.geometry("1240x850")
        root.minsize(960, 660)
        configure_display(root)
        tk.Label(root, text="模拟模式：不会操作真实店铺", background="#fff2cc", foreground="#754500",
                 anchor="w", padx=16, pady=10, font=font.nametofont("TkHeadingFont")).pack(fill="x")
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
        self.pending.append((service.ready, self._ready, "初始化"))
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
        self.reader = GuiReader(self.service.db_path)
        self.refresh()
        self._send("settings_get", self._restore_settings)
        self._send("plan_list", self._plans_loaded)
        self.status.set("已准备好，请添加任务并预检。")

    def _poll(self):
        pending, self.pending = self.pending, []
        for future, callback, command in pending:
            if not future.done():
                self.pending.append((future, callback, command))
                continue
            try:
                callback(future.result())
            except Exception as exc:
                if command == "start":
                    self.running = False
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
        bar = ttk.Frame(tab)
        bar.pack(fill="x")
        for label, callback in (("扫描素材根目录", self.scan), ("导入表格", self.import_table), ("手动添加", self.add_task), ("删除所选任务", self.delete_tasks), ("刷新", self.refresh)):
            ttk.Button(bar, text=label, command=callback).pack(side="left", padx=(0, 6))
        self.filter_var = tk.StringVar(value="全部")
        combo = ttk.Combobox(bar, textvariable=self.filter_var, values=list(FILTERS), state="readonly", width=9)
        combo.pack(side="right")
        ttk.Label(bar, text="筛选").pack(side="right", padx=(8, 5))
        combo.bind("<<ComboboxSelected>>", lambda event: self.refresh())
        ttk.Label(tab, text="用 Ctrl（Mac 用 Command）多选，Shift 连选；双击查看详情、追加备注或强制重跑模块。").pack(anchor="w", pady=5)
        columns = [("item_id", "宝贝ID", 140), ("note", "备注", 110)]
        columns += [(m, MODULE_LABELS[m], 92) for m in MODULE_ORDER]
        columns += [("latest", "最近结果", 230)]
        self.tasks_tree = table(tab, columns, 12)
        self.tasks_tree.bind("<Double-1>", lambda event: self.show_detail())
        self.tasks_tree.bind("<<TreeviewSelect>>", self._selection_changed)
        self.last_selection = ()
        buttons = ttk.Frame(tab)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="查看所选详情", command=self.show_detail).pack(side="left")
        ttk.Button(buttons, text="批量审核所选尺码表", command=lambda: self.open_review(False)).pack(side="left", padx=6)
        ttk.Button(buttons, text="修改已审核尺码表", command=lambda: self.open_review(True)).pack(side="left")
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
        if self.running:
            self._error("正在运行，请先停止并等待安全收尾。")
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

    def delete_tasks(self):
        ids = self.selected_ids()
        if not self._idle():
            return
        if not ids:
            self._error("请先选中要删除的任务。")
            return
        if messagebox.askyesno("删除任务", "将所选 {} 个任务移出列表？历史记录和素材保留。".format(len(ids)), parent=self.root):
            self._send("delete", self._changed, item_ids=ids)

    def _changed(self, result=None):
        self._invalidate()
        self.refresh()

    def refresh(self):
        if self.reader is None:
            return
        self.snapshot = self.reader.snapshot()
        selected = self.selected_ids()
        self.tasks_tree.delete(*self.tasks_tree.get_children())
        tasks = filter_tasks(self.snapshot["tasks"], self.snapshot["modules"], self.snapshot["latest"],
                             mode=FILTERS[self.filter_var.get()], unresolved=self.snapshot["unresolved"])
        latest = {row["item_id"]: row for row in self.snapshot["latest"]}
        for task in tasks:
            row = task_row(task, self.snapshot["modules"], latest.get(task.item_id))
            if task.item_id in self.snapshot["unresolved"]:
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

    def show_detail(self):
        ids = self.selected_ids()
        if len(ids) != 1:
            self._error("请只选中一个链接查看详情。")
            return
        item_id = ids[0]
        data = self.reader.detail(item_id)
        win = tk.Toplevel(self.root)
        win.title("链接详情 · " + item_id)
        win.geometry("850x650")
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        task = next(t for t in self.snapshot["tasks"] if t.item_id == item_id)
        ttk.Label(frame, text="素材目录：{}\n原备注：{}".format(task.material_dir, task.note), wraplength=780).pack(anchor="w")
        tree = table(frame, [("module", "模块", 140), ("status", "状态", 90), ("reason", "原因", 500)], 7)
        for row in data["modules"]:
            tree.insert("", "end", iid=row["module"], values=(MODULE_LABELS[row["module"]], STATUS_LABELS[row["status"]], row.get("reason", "")), tags=(row["status"],))
        ttk.Button(frame, text="将选中模块重置为待办（也用于强制重跑已完成模块）", command=lambda: self.manual_dialog(item_id, "reset", list(tree.selection()))).pack(anchor="w")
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
        bar = ttk.Frame(tab)
        bar.pack(fill="x")
        self.preset_var = tk.StringVar(value="全部更换")
        ttk.Combobox(bar, textvariable=self.preset_var, values=list(PRESETS), state="readonly", width=16).pack(side="left")
        ttk.Button(bar, text="载入预设", command=lambda: self._load_form(preset_plan(self.preset_var.get()))).pack(side="left", padx=6)
        self.saved_plan_var = tk.StringVar()
        self.saved_combo = ttk.Combobox(bar, textvariable=self.saved_plan_var, state="readonly", width=22)
        self.saved_combo.pack(side="left")
        ttk.Button(bar, text="读取已存方案", command=self.load_saved_plan).pack(side="left", padx=6)
        ttk.Button(bar, text="另存方案", command=self.save_plan).pack(side="left")
        self.form_vars = {}
        self.pacing_warning_labels = {}
        fields = (("name", "方案名称"), ("max_attempts", "总尝试次数（含第一次）"), ("backoff_seconds", "重试等待秒数（逗号分隔）"), ("gap_min", "链接间隔最小秒数"), ("gap_max", "链接间隔最大秒数"), ("items_per_batch", "每批实际开页数量"), ("batch_gap_min", "批次间隔最小秒数"), ("batch_gap_max", "批次间隔最大秒数"), ("daily_limit", "每日上限"), ("stop_after_consecutive_failures", "连续失败停批阈值"))
        grid = ttk.Frame(tab)
        grid.pack(fill="x", pady=14)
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
        modules = ttk.LabelFrame(tab, text="要更换的内容（固定顺序）", padding=10)
        modules.pack(fill="x", pady=6)
        self.module_vars = {}
        for i, module in enumerate(MODULE_ORDER):
            var = tk.BooleanVar(value=True)
            self.module_vars[module] = var
            ttk.Checkbutton(modules, text=MODULE_LABELS[module], variable=var, command=self._invalidate).grid(row=i // 4, column=i % 4, sticky="w", padx=15, pady=6)
        self.mode_var = tk.StringVar(value="逐品确认")
        self.no_entry_var = tk.StringVar(value="跳过并备注")
        for label, var, values in (("运行模式", self.mode_var, list(MODES)), ("没有入口时", self.no_entry_var, ["跳过并备注", "中止这个链接"])):
            row = ttk.Frame(tab)
            row.pack(fill="x", pady=6)
            ttk.Label(row, text=label, width=18).pack(side="left")
            combo = ttk.Combobox(row, textvariable=var, values=values, state="readonly", width=24)
            combo.pack(side="left")
            combo.bind("<<ComboboxSelected>>", lambda event: self._mode_changed())
        self.auto_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab, text="我确认使用自动模式：本批符合条件的模拟链接将自动提交", variable=self.auto_var).pack(anchor="w", pady=10)
        self.plan_error = tk.StringVar()
        tk.Label(tab, textvariable=self.plan_error, foreground="#b42318", justify="left", wraplength=1000).pack(anchor="w")
        ttk.Button(tab, text="校验方案", command=self.validate_form).pack(anchor="w", pady=5)
        ttk.Label(tab, text="默认节奏保留。方案保存到数据目录；关闭的模块不会执行或核对。", wraplength=1000).pack(anchor="w")
        for var in self.form_vars.values():
            var.trace_add("write", lambda *args: self._invalidate())
        for key in PACING_FIELDS:
            self.form_vars[key].trace_add("write", lambda *args: self._refresh_pacing_warnings())

    def _refresh_pacing_warnings(self):
        warnings = pacing_warnings({key: self.form_vars[key].get() for key in PACING_FIELDS})
        for key, label in self.pacing_warning_labels.items():
            if key in warnings:
                label.configure(text=warnings[key])
                label.grid()
            else:
                label.grid_remove()

    def _mode_changed(self):
        self.auto_var.set(False)
        self._invalidate()

    def _load_form(self, plan):
        form = plan_to_form(plan)
        for key, var in self.form_vars.items():
            var.set(form[key])
        for module, var in self.module_vars.items():
            var.set(form["modules"][module])
        self.mode_var.set(next(k for k, v in MODES.items() if v == form["run_mode"]))
        self.no_entry_var.set("跳过并备注" if form["no_entry"] == "skip_note" else "中止这个链接")
        self.auto_var.set(False)
        self.plan_error.set("")
        self._invalidate()

    def _plan(self, for_run=False):
        form = {key: var.get() for key, var in self.form_vars.items()}
        form.update(modules={key: var.get() for key, var in self.module_vars.items()},
                    run_mode=MODES.get(self.mode_var.get(), ""),
                    no_entry={"跳过并备注": "skip_note", "中止这个链接": "abort_item"}.get(self.no_entry_var.get(), ""))
        try:
            plan = form_to_plan(form, auto_confirmed=self.auto_var.get(), for_run=for_run)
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
        ttk.Label(bar, text="筛选").pack(side="left", padx=(20, 6))
        self.precheck_filter_var = tk.StringVar(value="全部")
        check_filter = ttk.Combobox(bar, textvariable=self.precheck_filter_var,
                                   values=list(PRECHECK_FILTER_LABELS.values()), state="readonly", width=16)
        check_filter.pack(side="left")
        check_filter.bind("<<ComboboxSelected>>", lambda event: self._render_precheck())
        self.check_summary = tk.StringVar(value="尚未预检。先在任务页选择链接、在方案页设置方案。")
        ttk.Label(tab, textvariable=self.check_summary, wraplength=1060).pack(anchor="w", pady=10)
        ttk.Label(tab, text="一行一个链接，点击左侧箭头展开模块；有问题的链接默认展开。筛选只改变显示，不改变运行范围。").pack(anchor="w")
        self.precheck_tree = table(tab, [("note", "备注", 110), ("status", "结论 / 预检", 100), ("reason", "原因 / 文件", 650)], 14)
        self.precheck_tree.configure(show="tree headings")
        self.precheck_tree.heading("#0", text="宝贝ID / 启用模块")
        self.precheck_tree.column("#0", width=210, minwidth=150)
        self.precheck_tree.bind("<<TreeviewSelect>>", self._show_precheck_detail)
        self.precheck_detail_rows = {}
        ttk.Label(tab, text="完整原因（点击链接或模块查看）").pack(anchor="w")
        self.precheck_details = text_box(tab, 3)
        self._show_precheck_detail()
        self.precheck_result = None
        self.seen_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(tab, text="我已查看本次预检结果，了解无素材、不合格和待人工链接会被跳过", variable=self.seen_var).pack(anchor="w", pady=8)
        ttk.Button(tab, text="按当前方案开始模拟运行", command=self.start_run).pack(anchor="w")

    def _invalidate(self):
        self.check_revision = getattr(self, "check_revision", 0) + 1
        self.receipt = None
        self.receipt_context = None
        if hasattr(self, "seen_var"):
            self.seen_var.set(False)
            self.check_summary.set("任务或方案已变动，请重新预检。")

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
            self.check_summary.set("共 {total} 个链接；可以跑 {runnable}；会跳过 {skipped}；不合格 {invalid}。素材改动后请重新预检，运行前引擎还会复查。".format(**summary))
            self.notebook.select(self.tabs["预检"])
            self.refresh()
        self._send("precheck", ready, **context)

    def _render_precheck(self):
        self.precheck_tree.delete(*self.precheck_tree.get_children())
        self.precheck_detail_rows = {}
        if not self.precheck_result:
            self._show_precheck_detail()
            return
        mode = next(key for key, label in PRECHECK_FILTER_LABELS.items()
                    if label == self.precheck_filter_var.get())
        for group in precheck_groups(self.precheck_result, mode):
            parent = self.precheck_tree.insert("", "end", iid=group["item_id"], text=group["text"],
                                              values=group["values"], open=group["open"], tags=(group["tag"],))
            note, conclusion, reason = group["values"]
            self.precheck_detail_rows[parent] = "宝贝ID：{}  备注：{}\n结论：{}\n{}".format(group["item_id"], note, conclusion, reason)
            for child in group["children"]:
                node = self.precheck_tree.insert(parent, "end", text=child["text"], values=child["values"], tags=(child["tag"],))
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
        bar = ttk.Frame(tab)
        self.run_controls = bar
        bar.pack(fill="x", pady=8)
        for label, command in (("暂停", "pause"), ("继续", "resume"), ("停止", "stop")):
            ttk.Button(bar, text=label, command=lambda cmd=command: self._control_run(cmd)).pack(side="left", padx=5)
        practice = ttk.LabelFrame(tab, text="仅模拟模式可用的练习选项", padding=8)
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

    def _set_alert(self, text):
        self.alert_var.set(text)
        if text:
            self.alert_label.pack(fill="x", before=self.run_controls)
        else:
            self.alert_label.pack_forget()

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
        self._invalidate()
        self.running = True
        self.processed = set()
        self.run_total = len(context["selected_ids"]) if context["scope"] == "selected" else len(self.snapshot["tasks"])
        self._set_alert("")
        self.log_formatter = EventLogFormatter()
        self.summary_var.set("")
        self.status.set("正在启动本批模拟运行…")
        self.current_run = None
        self.notebook.select(self.tabs["运行"])
        self._send("start", self._finished, **context, precheck_token=token, confirm_auto=self.auto_var.get(), scenario=SCENARIOS[self.scenario_var.get()])

    def _event(self, event):
        kind = event.get("type", "")
        if kind in ("ready", "closed"):
            return
        if kind == "confirmation" and (not self.running or self.closing):
            return
        status = run_status_text(event)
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
        if kind == "waiting":
            remaining = event.get("remaining_seconds")
            self.countdown_var.set("下一个：还需 {} 秒".format(int(remaining + 0.999)) if remaining is not None else "已暂停，等待继续")
            return
        if kind in ("wait_end", "resumed", "batch_end"):
            self.countdown_var.set("下一个：无等待")
        if kind in ("attention", "save_unknown", "close_failed"):
            self._set_alert("需要核查：{}\n提交前遇到验证码或登录问题：处理现场后重新预检运行。提交后结果不明：等待回读结果；仍待人工时到“待人工”登记核查结论。本次为模拟，无需打开真实店铺。".format(event.get("message") or event.get("reason") or "请查看日志"))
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
        win.title("逐品确认 · 仅模拟")
        win.geometry("780x580")
        win.transient(self.root)
        box = text_box(win, 22)
        set_text(box, confirmation_text(event["evidence"]))
        def answer(decision):
            self._send("confirm", lambda result: None, request_id=event["request_id"], decision=decision)
            win.destroy()
            if self.confirm_request_id == event["request_id"]:
                self.confirm_window = None
                self.confirm_request_id = None
        bar = ttk.Frame(win, padding=10)
        bar.pack(fill="x")
        ttk.Button(bar, text="提交", command=lambda: answer("submit")).pack(side="left", padx=10)
        ttk.Button(bar, text="跳过", command=lambda: answer("skip")).pack(side="left")
        win.protocol("WM_DELETE_WINDOW", lambda: answer("skip"))

    def _finished(self, result):
        self.running = False
        if self.confirm_window:
            self.confirm_window.destroy()
            self.confirm_window = None
            self.confirm_request_id = None
        self.current_run = result["run_id"]
        self.report_path = result.get("report_path")
        summary = batch_result_text(result)
        self.summary_var.set(summary)
        if not self.closing:
            self.status.set(summary)
        self.countdown_var.set("下一个：无等待")
        self.progress_var.set("本批结束 · 已记录 {} / {} 个链接".format(len(result.get("items", [])), getattr(self, "run_total", 0)))
        self.refresh()
        self.run_var.set(result["run_id"])

    def select_report(self):
        row = self.runs_by_id.get(self.run_var.get(), {})
        self.report_path = row.get("report_path")
        if row:
            result = self.reader.run_result(self.run_var.get())
            self.summary_var.set(batch_result_text(result))
        else:
            self.summary_var.set("")

    def export_report(self):
        run_id = self.run_var.get()
        if not run_id:
            self._error("请先完成一批模拟运行，再选择要导出的运行记录。")
            return
        self._send("export", lambda result: (setattr(self, "report_path", result["path"]), self.status.set("报告已导出")), run_id=run_id)

    def _build_attention(self):
        tab = self.tabs["待人工"]
        ttk.Label(tab, text=ATTENTION_HELP, wraplength=1040).pack(anchor="w")
        self.attention_tree = table(tab, [("item_id", "宝贝ID", 140), ("modules", "涉及模块", 200), ("reason", "原因", 360), ("platform", "平台原文", 300)], 14)
        bar = ttk.Frame(tab)
        bar.pack(fill="x")
        ttk.Button(bar, text="登记核查结论（已保存 / 未保存）", command=lambda: self.attention_action("resolve")).pack(side="left", padx=5)
        ttk.Button(bar, text="将模块重置为待办", command=lambda: self.attention_action("reset")).pack(side="left", padx=5)
        ttk.Button(bar, text="刷新", command=self.refresh).pack(side="left")

    def _refresh_attention(self):
        selected = self.attention_tree.selection()
        self.attention_tree.delete(*self.attention_tree.get_children())
        rows = attention_rows(self.snapshot["tasks"], self.snapshot["modules"], self.snapshot["latest"], self.snapshot["unresolved"])
        self.attention_by_id = {row["item_id"]: row for row in rows}
        for row in rows:
            values = list(row["values"])
            values[2] += "；" + row["guidance"]
            self.attention_tree.insert("", "end", iid=row["item_id"], values=values, tags=("attention",))
        self.attention_tree.selection_set([item for item in selected if self.attention_tree.exists(item)])

    def attention_action(self, action):
        ids = self.attention_tree.selection()
        if len(ids) != 1:
            self._error("请选择一个待人工链接。")
            return
        row = self.attention_by_id[ids[0]]
        if row["pre_submit"]:
            self._error("此链接在提交前中止，没有需要核查的提交结果。" + row["guidance"] + "本次是模拟场景，可切换到“正常成功”后重新预检运行。")
            return
        self.manual_dialog(ids[0], action, row["modules"])

    def manual_dialog(self, item_id, action, modules):
        if not self._idle():
            return
        if action == "reset" and item_id in self.snapshot["unresolved"]:
            self._error("上次提交结果未确认，请到“待人工”先登记已保存或未保存的核查结论，再决定是否重置。")
            return
        win = tk.Toplevel(self.root)
        win.title("登记核查结论" if action == "resolve" else "重置为待办")
        win.geometry("670x420")
        frame = ttk.Frame(win, padding=15)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="宝贝ID：" + item_id).pack(anchor="w")
        outcome = tk.StringVar(value="未保存")
        module_vars = {}
        if action == "resolve":
            ttk.Label(frame, text="已保存：按上次提交的素材标记完成。未保存：退回待办，下次重新预检。\n这里登记人工结论，不自动访问页面；模拟练习请根据场景选择。", wraplength=620).pack(anchor="w", pady=8)
            ttk.Combobox(frame, textvariable=outcome, values=["已保存", "未保存"], state="readonly").pack(anchor="w")
        else:
            ttk.Label(frame, text="勾选要重新更换的模块。不会立即保存页面；下次运行才处理。").pack(anchor="w", pady=8)
            group = ttk.Frame(frame)
            group.pack(fill="x")
            for i, module in enumerate(MODULE_ORDER):
                var = tk.BooleanVar(value=module in modules)
                module_vars[module] = var
                ttk.Checkbutton(group, text=MODULE_LABELS[module], variable=var).grid(row=i // 3, column=i % 3, sticky="w", padx=7, pady=4)
        ttk.Label(frame, text="核查依据 / 重置原因（必填）").pack(anchor="w", pady=(12, 4))
        reason = tk.Text(frame, height=4, width=65)
        reason.pack(fill="x")
        errors = tk.StringVar()
        tk.Label(frame, textvariable=errors, foreground="#b42318", wraplength=620).pack(anchor="w")
        def save():
            chosen = [m for m, var in module_vars.items() if var.get()]
            result = "saved" if outcome.get() == "已保存" else "not_saved"
            why = reason.get("1.0", "end").strip()
            problems = validate_attention_action(action, item_id, why, modules=chosen, outcome=result if action == "resolve" else None, unresolved=item_id in self.snapshot["unresolved"])
            if problems:
                errors.set("；".join(problems))
                return
            kwargs = {"item_id": item_id, "reason": why}
            kwargs.update(outcome=result) if action == "resolve" else kwargs.update(modules=chosen)
            self._send(action, lambda value: (win.destroy(), self._changed()), **kwargs)
        ttk.Button(frame, text="登记", command=save).pack(anchor="e", pady=8)

    def open_review(self, include_reviewed):
        if not self._idle():
            return
        if not self.selected_ids():
            self._error("请先在任务表选中有尺码截图的链接。")
            return
        if self.review_window and not self.review_window.closed:
            self.review_window.window.lift()
            return
        from toolbox.gui.review import ReviewWindow
        self.review_window = ReviewWindow(self.root, self.service, self.selected_ids(), on_saved=self._changed, include_reviewed=include_reviewed)

    def _build_settings(self):
        tab = self.tabs["设置"]
        ttk.Label(tab, text="页面驱动").pack(anchor="w", pady=5)
        driver = tk.StringVar(value="fake")
        ttk.Radiobutton(tab, text="模拟驱动", variable=driver, value="fake").pack(anchor="w")
        ttk.Radiobutton(tab, text="真实驱动 — 尚未接入", variable=driver, value="real", state="disabled").pack(anchor="w")
        ttk.Label(tab, text="数据目录：{}\n状态库、运行记录、报告、方案和窗口设置均保存在此。".format(self.service.db_path.parent), wraplength=1000).pack(anchor="w", pady=20)
        ttk.Button(tab, text="打开数据目录", command=lambda: self.open_path(self.service.db_path.parent)).pack(anchor="w")
        ttk.Label(tab, text="程序会记住上次素材根目录、有效方案和窗口大小。\n此版本供模拟练习；浏览器、真实店铺、系统通知和安装包尚未接入。", wraplength=1000).pack(anchor="w", pady=20)

    def _restore_settings(self, settings):
        self.settings = settings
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
            self._error("还没有可打开的报告，请先完成一批模拟运行。")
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


def main():
    from toolbox.gui.service import ToolboxService
    enable_dpi()
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print("无法启动图形界面，请在有桌面显示的环境运行：{}".format(exc), file=sys.stderr)
        return 1
    service = ToolboxService()
    ToolboxApp(root, service)
    root.mainloop()
    return 0
