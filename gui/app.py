# -*- coding: utf-8 -*-
"""尺码表生成器 — 批量界面。

流程（生成与上传分离，用户 2026-11-11 要求）：
  添加任务 → 开始处理 → [审核窗口: 任务栏逐个审核，绿=已审核；全部生成=仅本地文件]
  → 主窗口择机点「批量上传」→ 浏览器自动逐个上传（拟人化冷却）
"""
import ctypes
import logging
from logging.handlers import RotatingFileHandler
import os
import queue
import sys
import threading
import time
import tkinter as tk
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image as PILImage, ImageTk

TOOL_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL_ROOT))
LOG = logging.getLogger("sizechart")

from sizechart import settings
from sizechart.excel_writer import TEMPLATE_PATH
from sizechart.parse_chart import Chart, parse_image
from sizechart.xls_surgery import write_surgery

try:
    from uploader import upload as upload_file, uploader_ready, confirm_saved
except Exception:  # 上传模块未就绪也能用生成功能
    upload_file, uploader_ready = None, (lambda: False)
    confirm_saved = None

# 状态
S_PENDING = "待处理"
S_OCR = "识别中…"
S_REVIEW = "审核中"
S_GEN = "已生成"
S_UPLOAD = "上传中…"
S_SAVE = "待手动保存"
S_OK = "✅ 完成"
S_FAIL = "❌ 失败"
S_CANCEL = "已取消"

SUSPECT_BG = "#ffcccc"
GREEN = "#1a9c4e"
GRAY = "#999999"
ORANGE = "#d97706"

REVIEW_TAG_COLOR = {"已审核": GREEN, "已取消": GRAY, "识别中…": ORANGE,
                    "识别失败": "#d33", "待审核": "#222222"}


@dataclass
class Task:
    id: int
    product: str
    image: Path
    status: str = S_PENDING
    message: str = ""
    out_file: str = ""
    chart: Chart = None  # 识别+审核后的数据（生成/上传共用）
    approved: bool = False
    error_stage: str = ""
    pending_upload: object = None


try:  # Windows 高分屏：物理像素坐标系，布局缩放可预测
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass


class App:
    def __init__(self) -> None:
        if not LOG.handlers:
            (TOOL_ROOT / "logs").mkdir(exist_ok=True)
            handler = RotatingFileHandler(TOOL_ROOT / "logs" / "runtime.log",
                                          maxBytes=1_000_000, backupCount=2, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            LOG.addHandler(handler)
            LOG.setLevel(logging.INFO)
            LOG.propagate = False
        self.cfg = settings.load()
        self.tasks: list[Task] = []
        self._next_id = 1
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.stop_flag = threading.Event()
        self.save_check = threading.Event()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sizechart")
        self.worker: Future | None = None
        self._job_pending = False
        self._rv: dict | None = None  # 审核窗口状态

        self.root = tk.Tk()
        self.root.title("尺码表生成器 — 崔婶儿")
        self.root.geometry("920x500")
        self.skip_preview = tk.BooleanVar(value=self.cfg.get("skip_preview", False))
        self.auto_submit = tk.BooleanVar(value=self.cfg.get("auto_submit", False))
        self.output_dir = tk.StringVar(value=self.cfg.get("output_dir", ""))
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(120, self._poll)

    # ── UI ────────────────────────────────────────────────
    def _build_ui(self) -> None:
        top = ttk.Frame(self.root, padding=8)
        top.pack(fill="x")
        ttk.Button(top, text="添加任务", command=self.add_task).pack(side="left")
        ttk.Button(top, text="导入文件夹", command=self.import_folder).pack(side="left", padx=(6, 12))

        ttk.Label(top, text="输出到:").pack(side="left")
        ttk.Entry(top, textvariable=self.output_dir, width=34).pack(side="left", padx=4)
        ttk.Button(top, text="选目录", command=self.choose_dir).pack(side="left")
        ttk.Checkbutton(top, text="跳过审核", variable=self.skip_preview).pack(side="left", padx=(12, 0))

        bar2 = ttk.Frame(self.root, padding=(8, 0))
        bar2.pack(fill="x")
        self.btn_start = ttk.Button(bar2, text="▶ 开始处理（识别+审核+生成）", command=self.start)
        self.btn_start.pack(side="left")
        self.btn_upload = ttk.Button(bar2, text="⬆ 批量上传", command=self.start_upload)
        self.btn_upload.pack(side="left", padx=6)
        ttk.Button(bar2, text="■ 停止", command=self.stop).pack(side="left")
        ttk.Button(bar2, text="打开输出目录", command=self.open_outdir).pack(side="left", padx=6)
        ttk.Checkbutton(bar2, text="上传后自动提交", variable=self.auto_submit).pack(side="left", padx=6)
        self.btn_confirm = ttk.Button(bar2, text="检查保存并继续", command=self.save_check.set, state="disabled")
        self.btn_confirm.pack(side="left", padx=6)

        cols = ("product", "image", "status", "message")
        self.tree = ttk.Treeview(self.root, columns=cols, show="headings", height=13)
        for cid, text, w in (("product", "商品名", 190), ("image", "截图", 250),
                             ("status", "状态", 90), ("message", "说明", 250)):
            self.tree.heading(cid, text=text)
            self.tree.column(cid, width=w, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=8, pady=8)
        self.tree.bind("<Double-1>", lambda e: self.edit_task())
        self.tree.bind("<Button-3>", self._popup_menu)

        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="重试", command=self.retry_task)
        self.menu.add_command(label="重新识别", command=self.reidentify_task)
        self.menu.add_command(label="修改…", command=self.edit_task)
        self.menu.add_command(label="单独上传", command=lambda: self.start_upload(one=True))
        self.menu.add_command(label="放弃本次未保存上传", command=self.discard_upload)
        self.menu.add_command(label="移除", command=self.remove_task)

        self.statusbar = ttk.Label(self.root, relief="sunken", anchor="w", padding=(6, 3))
        self.statusbar.pack(fill="x", side="bottom")

    def _popup_menu(self, event) -> None:
        iid = self.tree.identify_row(event.y)
        if iid:
            self.tree.selection_set(iid)
            self.menu.post(event.x_root, event.y_root)

    def selected_task(self) -> Task | None:
        sel = self.tree.selection()
        if not sel:
            return None
        return next((t for t in self.tasks if str(t.id) == sel[0]), None)

    # ── 任务管理（主线程） ──────────────────────────────────
    def _insert_tree(self, t: Task) -> None:
        self.tree.insert("", "end", iid=str(t.id),
                         values=(t.product, t.image.name, t.status, t.message))

    def _update_tree(self, t: Task) -> None:
        self.tree.item(str(t.id), values=(t.product, t.image.name, t.status, t.message))

    def _refresh_summary(self) -> None:
        n_ok = sum(1 for t in self.tasks if t.status == S_OK)
        n_gen = sum(1 for t in self.tasks if t.status == S_GEN)
        n_fail = sum(1 for t in self.tasks if t.status == S_FAIL)
        n_open = sum(1 for t in self.tasks if t.status in (S_PENDING, S_OCR, S_REVIEW))
        self.statusbar.config(
            text=f"待处理 {n_open} · 已生成 {n_gen} · 上传成功 {n_ok} · 失败 {n_fail} · 共 {len(self.tasks)}")

    def add_task(self) -> None:
        files = filedialog.askopenfilenames(
            title="选择尺码表截图", filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp *.webp")])
        for f in files:
            name = self._ask_name(Path(f).stem)
            if name is None:
                return
            t = Task(id=self._next_id, product=name, image=Path(f))
            self._next_id += 1
            self.tasks.append(t)
            self._insert_tree(t)
        self._refresh_summary()

    def import_folder(self) -> None:
        d = filedialog.askdirectory(title="选择包含截图的文件夹")
        if not d:
            return
        imgs = [p for p in sorted(Path(d).iterdir())
                if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}]
        if not imgs:
            messagebox.showinfo("导入文件夹", "该文件夹里没有图片")
            return
        for p in imgs:
            t = Task(id=self._next_id, product=p.stem, image=p)
            self._next_id += 1
            self.tasks.append(t)
            self._insert_tree(t)
        messagebox.showinfo("导入文件夹", f"已导入 {len(imgs)} 张（文件名作商品名初值，双击可改）")
        self._refresh_summary()

    def _ask_name(self, initial: str) -> str | None:
        win = tk.Toplevel(self.root)
        win.title("商品名（用于文件命名与后台搜索）")
        win.transient(self.root)
        win.grab_set()
        var = tk.StringVar(value=initial)

        def ok():
            if var.get().strip():
                win.destroy()

        ttk.Label(win, text="商品名:").grid(row=0, column=0, padx=8, pady=10)
        ttk.Entry(win, textvariable=var, width=36).grid(row=0, column=1, padx=8)
        ttk.Button(win, text="确定", command=ok).grid(row=1, column=0, columnspan=2, pady=8)
        win.wait_window()
        return var.get().strip() or None

    def edit_task(self) -> None:
        if self._worker_alive() or self._rv:
            return
        t = self.selected_task()
        if not t or t.pending_upload or t.status == S_CANCEL:
            return
        name = self._ask_name(t.product)
        if name:
            t.product = name
            t.approved, t.out_file = False, ""
            t.status = S_REVIEW if t.chart else S_PENDING
            t.error_stage = ""
            self._update_tree(t)

    def remove_task(self) -> None:
        if self._worker_alive() or self._rv:
            return
        t = self.selected_task()
        if t and not t.pending_upload:
            self.tasks.remove(t)
            self.tree.delete(str(t.id))
            self._refresh_summary()

    def retry_task(self) -> None:
        if self._worker_alive() or self._rv:
            return
        t = self.selected_task()
        if not t:
            return
        if t.status == S_CANCEL:
            return
        if t.error_stage == "upload" or t.pending_upload:
            self.start_upload(one=True)
            return
        t.status = S_REVIEW if t.chart else S_PENDING
        t.message = ""
        self._update_tree(t)
        self._refresh_summary()
        self.start()

    def reidentify_task(self) -> None:
        if self._worker_alive() or self._rv:
            return
        t = self.selected_task()
        if t and not t.pending_upload:
            t.chart, t.out_file, t.approved = None, "", False
            t.status, t.message, t.error_stage = S_PENDING, "", ""
            self._update_tree(t)
            self.start()

    def discard_upload(self) -> None:
        if self._worker_alive() or self._rv:
            return
        t = self.selected_task()
        if t and t.pending_upload and messagebox.askokcancel(
                "放弃本次上传", "关闭本次编辑页并清除待保存状态？\n审核数据与本地文件会保留；后台已保存的内容不会撤销。"):
            self._submit_job(self._discard_upload, t.id)

    def _discard_upload(self, tid: int) -> None:
        t = self._task(tid)
        page = t.pending_upload.page
        if page is not None and not page.is_closed():
            page.close()
        self.q.put(("discarded", tid))

    def choose_dir(self) -> None:
        d = filedialog.askdirectory(title="选择输出目录", initialdir=self.output_dir.get() or str(Path.home()))
        if d:
            self.output_dir.set(d)
            settings.save(output_dir=d)

    def open_outdir(self) -> None:
        d = self.output_dir.get()
        if d and Path(d).exists():
            os.startfile(d)  # noqa: S606 — Windows 打开资源管理器

    # ── 阶段一：识别 + 审核 + 生成 ──────────────────────────
    def _worker_alive(self) -> bool:
        return getattr(self, "_job_pending", False) or (self.worker is not None and not self.worker.done())

    def _submit_job(self, fn, *args) -> None:
        self.btn_start.config(state="disabled")
        self.btn_upload.config(state="disabled")
        self._job_pending = True  # 直到主线程消费结果后才允许编辑或启动下一批
        self.worker = self.executor.submit(self._run_job, fn, args)

    def _run_job(self, fn, args) -> None:
        started = time.perf_counter()
        try:
            fn(*args)
        except Exception as exc:
            self.q.put(("note", f"处理失败: {exc}"))
        finally:
            LOG.info("batch phase=%s seconds=%.3f stopped=%s", fn.__name__, time.perf_counter() - started,
                     self.stop_flag.is_set())
            self.q.put(("batch_done",))

    def _close(self) -> None:
        if (self._worker_alive() or any(t.pending_upload for t in self.tasks)) and not messagebox.askokcancel(
                "退出", "仍有处理中的任务或待保存页面。退出会停止任务并关闭工具浏览器，是否继续？"):
            return
        self.stop()
        from uploader.browser import shutdown
        self.executor.submit(shutdown)  # Playwright 的关闭也在所属线程执行
        self.executor.shutdown(wait=False)
        self.root.destroy()

    def start(self) -> None:
        if self._worker_alive() or self._rv:
            messagebox.showinfo("处理中", "已有任务在处理，请等待或点停止")
            return
        pending = [t for t in self.tasks if t.status in (S_PENDING, S_FAIL, S_REVIEW)
                   and t.error_stage != "upload" and not t.pending_upload]
        if not pending:
            messagebox.showinfo("没有任务", "请先添加任务（商品名+截图）")
            return
        settings.save(skip_preview=self.skip_preview.get())
        self.stop_flag.clear()

        outdir = self.output_dir.get()  # tk 变量只能在主线程读
        if self.skip_preview.get():
            # 跳过审核：识别 → 直接本地生成（不上传）
            self._submit_job(self._ocr_and_generate, [t.id for t in pending], outdir)
        else:
            # 审核模式：先开审核窗口，后台逐张识别填充
            self._open_review_window([t.id for t in pending])
            need_ocr = [t.id for t in pending if t.chart is None]
            if need_ocr:
                self._submit_job(self._ocr_all, need_ocr)

    def _ocr_all(self, ids: list[int]) -> None:
        """阶段1a：逐张 OCR，结果送审核窗口。"""
        for tid in ids:
            if self.stop_flag.is_set():
                self.q.put(("ocr_fail", tid, "人工停止"))
                continue
            t = next((x for x in self.tasks if x.id == tid), None)
            if not t:
                continue
            self.q.put(("status", tid, S_OCR, ""))
            started = time.perf_counter()
            try:
                chart = parse_image(str(t.image))
                self.q.put(("ocr_done", tid, chart))
            except Exception as e:  # noqa: BLE001
                self.q.put(("ocr_fail", tid, str(e)))
            finally:
                LOG.info("ocr task=%s seconds=%.3f", tid, time.perf_counter() - started)
        self.q.put(("note", "识别完成，请在审核窗口核对后点「全部生成」"))

    def _ocr_and_generate(self, ids: list[int], outdir: str) -> None:
        """跳过审核路径：识别 → 本地生成（不上传）。"""
        for tid in ids:
            if self.stop_flag.is_set():
                break
            t = next((x for x in self.tasks if x.id == tid), None)
            if not t:
                continue
            try:
                self.q.put(("status", tid, S_OCR, ""))
                chart = t.chart or parse_image(str(t.image))
                self.q.put(("chart", tid, chart, True))
                path, dropped, unmatched = self._generate_file(t, chart, outdir)
                self.q.put(("generated", tid, str(path)))
            except Exception as e:  # noqa: BLE001
                self.q.put(("failed", tid, "generate", str(e)))

    def _generate_file(self, t: Task, chart: Chart, outdir: str):
        """本地生成：通用官方模板 + 手术（平台结构，含自定义列），秒级。"""
        started = time.perf_counter()
        try:
            return write_surgery(chart, t.product, Path(outdir), TEMPLATE_PATH)
        finally:
            LOG.info("generate task=%s seconds=%.3f", t.id, time.perf_counter() - started)

    # ── 审核窗口 ───────────────────────────────────────────
    def _open_review_window(self, ids: list[int]) -> None:
        win = tk.Toplevel(self.root)
        win.title("批量审核 — 逐个核对，绿=已审核，最后「开始生成模板」")
        win.transient(self.root)
        # 固定窗口（不可拖动）：按用户定稿布局 2030x1169 为基准，
        # 屏幕放不下时整体等比缩小 k，保证显示完整且比例不变
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        w, h = min(sw - 40, 2030), min(sh - 60, 1169)
        k = min(w / 2030, h / 1169)
        win.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 8)}")
        win.resizable(False, False)
        self._rv_scale = k

        main = ttk.Frame(win, padding=4)
        main.pack(fill="both", expand=True)

        # 左：任务栏 —— 250px×k 固定宽 + 14px×k 间隔（用户规格 1:4.5）
        left = tk.Frame(main, width=round(250 * k))
        left.pack(side="left", fill="y", padx=(0, round(14 * k)))
        left.pack_propagate(False)
        ttk.Label(left, text="任务（点击跳转）",
                  font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=8, pady=(12, 2))
        rstyle = ttk.Style()
        rstyle.configure("RV.Treeview", background="white", fieldbackground="white",
                         rowheight=round(20 * k), borderwidth=1, relief="solid")
        rstyle.configure("RV.Treeview.Heading", rowheight=round(23 * k))
        rtree = ttk.Treeview(left, columns=("name", "st"), show="headings",
                             style="RV.Treeview")
        rtree.heading("name", text="商品名")
        rtree.heading("st", text="状态")
        rtree.column("name", width=round(174 * k))                 # 70%
        rtree.column("st", width=round(74 * k), anchor="center")   # 30%
        rtree.pack(fill="both", expand=True, padx=0, pady=(0, 9))
        for tag, color in REVIEW_TAG_COLOR.items():
            rtree.tag_configure(tag, foreground=color)

        # 右：预览区
        right = ttk.Frame(main)
        right.pack(side="left", fill="both", expand=True)
        holder = ttk.Frame(right)
        holder.pack(fill="both", expand=True)

        # 底部按钮
        foot = ttk.Frame(win, padding=(8, 3))
        foot.pack(fill="x")
        btn_prev = ttk.Button(foot, text="◀ 上一个")
        btn_next = ttk.Button(foot, text="✓ 审核通过，下一个")
        btn_cancel = ttk.Button(foot, text="取消此任务")
        btn_gen = ttk.Button(foot, text="开始生成模板 ▶")
        btn_prev.pack(side="left")
        btn_next.pack(side="left", padx=8)
        btn_cancel.pack(side="left", padx=8)
        btn_gen.pack(side="right")
        lbl_info = ttk.Label(foot, text="", foreground=GRAY)
        lbl_info.pack(side="right", padx=10)

        self._rv = {
            "win": win, "tree": rtree, "holder": holder, "ids": list(ids),
            "current": None, "collect": None, "name_var": None,
        }

        for tid in ids:
            t = self._task(tid)
            state = self._review_status(t)
            rtree.insert("", "end", iid=str(tid), tags=(state,), values=(t.product, state))

        def on_select(_e):
            sel = rtree.selection()
            if sel:
                self._rv_load(int(sel[0]))

        def close_review():
            if not self._rv_save_current():
                return
            win.destroy()
            self._rv = None
            if not self._worker_alive():
                self.btn_start.config(state="normal")
            self._refresh_summary()

        rtree.bind("<<TreeviewSelect>>", on_select)
        btn_prev.config(command=self._rv_prev)
        btn_next.config(command=self._rv_approve_next)
        btn_cancel.config(command=self._rv_cancel)
        btn_gen.config(command=self._rv_generate_all)
        win.protocol("WM_DELETE_WINDOW", close_review)
        self._rv_jump(lambda t: t.chart is not None and t.status != S_CANCEL)

    def _task(self, tid: int) -> Task | None:
        return next((x for x in self.tasks if x.id == tid), None)

    @staticmethod
    def _review_status(t: Task) -> str:
        if t.status == S_CANCEL:
            return "已取消"
        if t.chart is None:
            return "识别失败" if t.status == S_FAIL else "识别中…"
        return "已审核" if t.approved else "待审核"

    def _rv_refresh_row(self, tid: int) -> None:
        rv = self._rv
        t = self._task(tid)
        if not t:
            return
        state = self._review_status(t)
        name = t.product if t else "?"
        if self._rv and "name_var" in rv and rv["current"] == tid and rv["name_var"]:
            name = rv["name_var"].get().strip() or name
        rv["tree"].item(str(tid), tags=(state,), values=(name, state))

    def _rv_save_current(self) -> bool:
        rv = self._rv
        if not rv or rv["current"] is None or rv["collect"] is None:
            return True
        tid = rv["current"]
        try:
            t = self._task(tid)
            if not t or t.status == S_CANCEL:
                return True
            chart = rv["collect"]()
            name = rv["name_var"].get().strip() if rv["name_var"] else t.product
            name = name or t.product
            if t.chart is None or chart.headers != t.chart.headers or chart.rows != t.chart.rows or name != t.product:
                t.approved, t.out_file = False, ""
                t.status = S_REVIEW
                t.error_stage = ""
            t.chart, t.product = chart, name
            self._update_tree(t)
            if "tree" in rv:
                self._rv_refresh_row(tid)
            return True
        except Exception as exc:
            messagebox.showerror("无法保存审核内容", str(exc))
            return False

    def _rv_load(self, tid: int) -> None:
        rv = self._rv
        if not rv or tid == rv["current"]:
            return
        t = self._task(tid)
        if not t or t.chart is None or t.status == S_CANCEL:
            return  # 未识别完成/已取消/失败 不可加载
        if not self._rv_save_current():
            return
        rv["current"] = tid
        collect, name_var = self._build_preview_body(
            rv["win"], rv["holder"], t, t.chart,
            k=getattr(self, "_rv_scale", 1.0))
        rv["collect"], rv["name_var"] = collect, name_var
        rv["tree"].selection_set(str(tid))
        rv["tree"].see(str(tid))
        self._task(tid).status = S_REVIEW
        self._update_tree(self._task(tid))

    def _rv_jump(self, pred) -> None:
        rv = self._rv
        ids = rv["ids"]
        cur = rv["current"]
        order = ids if cur is None else (ids[ids.index(cur):] + ids[:ids.index(cur)])
        for tid in order:
            t = self._task(tid)
            if t and pred(t):
                self._rv_load(tid)
                return

    def _rv_approve_next(self) -> None:
        rv = self._rv
        if rv["current"] is None:
            return
        if not self._rv_save_current():
            return
        tid = rv["current"]
        t = self._task(tid)
        if not t or t.status == S_CANCEL:
            return
        from sizechart.xls_surgery import validate_chart
        try:
            validate_chart(t.chart)
        except ValueError as exc:
            messagebox.showerror("请修正表格", str(exc))
            return
        t.approved = True
        self._rv_refresh_row(tid)
        self._rv_jump(lambda t: t.chart is not None and not t.approved and t.status != S_CANCEL)

    def _rv_prev(self) -> None:
        rv = self._rv
        ids = rv["ids"]
        if rv["current"] is None or not ids:
            return
        self._rv_save_current()
        i = ids.index(rv["current"])
        for k in range(len(ids) - 1):
            tid = ids[(i - 1 - k) % len(ids)]
            t = self._task(tid)
            if t and t.chart is not None and t.status != S_CANCEL:
                self._rv_load(tid)
                return

    def _rv_cancel(self) -> None:
        rv = self._rv
        if rv["current"] is None:
            return
        tid = rv["current"]
        self._task(tid).status = S_CANCEL
        self._task(tid).approved = False
        self._task(tid).message = "审核中取消"
        self._update_tree(self._task(tid))
        self._rv_refresh_row(tid)
        self._rv_jump(lambda t: t.chart is not None and not t.approved and t.status != S_CANCEL)

    def _rv_generate_all(self) -> None:
        """只生成本地文件（用户要求：生成≠上传）。"""
        rv = self._rv
        if self._worker_alive():
            messagebox.showinfo("识别中", "请等待本批识别结束后生成")
            return
        if not self._rv_save_current():
            return
        reviewed = [tid for tid in rv["ids"] if self._task(tid).approved
                    and self._task(tid).status != S_CANCEL]
        if not reviewed:
            messagebox.showinfo("没有已审核项", "请先审核通过至少一个任务（点「审核通过，下一个」）")
            return
        rv["win"].destroy()
        self._rv = None
        self.stop_flag.clear()
        self._submit_job(self._generate_local, reviewed, self.output_dir.get())

    # ── 预览区构建（审核窗口右侧复用） ──────────────────────
    def _build_preview_body(self, win, holder, t: Task, chart: Chart, k: float = 1.0):
        for w in holder.winfo_children():
            w.destroy()
        head = ttk.Frame(holder, padding=(2, 4))
        head.pack(fill="x")
        ttk.Label(head, text="商品名:").pack(side="left")
        name_var = tk.StringVar(value=t.product)
        ttk.Entry(head, textvariable=name_var, width=24).pack(side="left", padx=(6, 15))
        ttk.Label(head, text="红底=可疑，对照上方原图核对后可直接改").pack(side="left", padx=10)

        body = ttk.Frame(holder, padding=(2, 0))
        body.pack(fill="both", expand=True)
        # 用户定稿：图片区:表格区 = 61:39 固定比例（按用户指定截图像素级测量）
        body.grid_rowconfigure(0, weight=61, uniform="areas")
        body.grid_rowconfigure(1, weight=39, uniform="areas")
        body.grid_columnconfigure(0, weight=1)

        img_frame = tk.Frame(body, bg="white")
        img_frame.grid(row=0, column=0, sticky="nsew")

        table_wrap = ttk.Frame(body)
        table_wrap.grid(row=1, column=0, sticky="nsew")
        grid = ttk.Frame(table_wrap, padding=0)
        grid.pack(anchor="center", expand=True)

        try:
            pil0 = PILImage.open(str(t.image))
            img_label = ttk.Label(img_frame, anchor="center", background="white")
            img_label.pack(fill="both", expand=True)
            state = {"size": (0, 0)}

            def fit_image(_event=None):
                aw = max(60, img_frame.winfo_width() - 8)
                ah = max(60, img_frame.winfo_height() - 6)
                ratio = min(aw / pil0.width, ah / pil0.height)
                nw, nh = max(1, int(pil0.width * ratio)), max(1, int(pil0.height * ratio))
                if (nw, nh) == state["size"]:
                    return
                state["size"] = (nw, nh)
                disp = pil0.resize((nw, nh)) if (nw, nh) != pil0.size else pil0
                win._preview_photo = ImageTk.PhotoImage(disp)
                img_label.configure(image=win._preview_photo)

            img_frame.bind("<Configure>", fit_image)
            win.after(80, fit_image)
        except Exception:
            ttk.Label(img_frame, text="(原图加载失败)").pack()

        ncols = len(chart.headers)
        entries: list[list[tk.Entry]] = []

        cell_font = ("Microsoft YaHei UI", max(10, round(17 * k)))
        cell_w = max(8, round(28 * k))

        def make_cell(r: int, c: int, value: str, is_header: bool, suspect: bool) -> tk.Entry:
            e = tk.Entry(grid, width=cell_w, justify="center", relief="solid", bd=1,
                         highlightthickness=0,
                         font=cell_font, insertbackground="black")
            e.insert(0, value)
            e.grid(row=r, column=c, padx=round(4 * k), pady=round(3 * k),
                   ipady=round(2 * k))
            if suspect:
                e.config(bg=SUSPECT_BG)
            elif is_header:
                e.config(bg="#e8ecf2")
            return e

        for c, h in enumerate(chart.headers):
            make_cell(0, c, h, True, (-1, c) in chart.suspects)
        for i, row in enumerate(chart.rows, start=1):
            ents = []
            for j in range(ncols):
                v = row[j] if j < len(row) else ""
                ents.append(make_cell(i, j, v, False, (i - 1, j) in chart.suspects))
            entries.append(ents)

        def collect() -> Chart:
            header_vals = []
            for c in range(ncols):
                w = grid.grid_slaves(row=0, column=c)
                header_vals.append(w[0].get() if w else "")
            rows = [[e.get() for e in ents] for ents in entries]
            return Chart(headers=header_vals, rows=rows)

        return collect, name_var

    # ── 阶段二：批量上传（择机手动触发） ─────────────────────
    def start_upload(self, one: bool = False) -> None:
        if self._worker_alive() or self._rv:
            messagebox.showinfo("处理中", "已有任务在处理，请等待或点停止")
            return
        if not (uploader_ready() and upload_file is not None):
            messagebox.showinfo("上传模块不可用", "千牛上传流程未就绪")
            return
        if one:
            t = self.selected_task()
            targets = [t] if t and self._can_upload(t) else []
        else:
            targets = [t for t in self.tasks if self._can_upload(t)]
        # 上次停止留下的待保存页必须先处理，不允许开启另一个商品。
        pending = [t for t in self.tasks if t.pending_upload]
        if pending and (not targets or pending[0] not in targets):
            messagebox.showinfo("有待保存商品", "请先对待手动保存的任务点重试，检查保存结果")
            return
        targets.sort(key=lambda t: t.pending_upload is None)
        if not targets:
            messagebox.showinfo("没有可上传项", "先「开始处理」生成文件，再点批量上传")
            return
        settings.save(auto_submit=self.auto_submit.get())
        self.stop_flag.clear()
        cfg = {
            "auto_submit": self.auto_submit.get(),
            "output_dir": self.output_dir.get(),
            "gap_range": self.cfg.get("gap_range", (25, 70)),
        }
        self._submit_job(self._upload_batch, [t.id for t in targets], cfg)

    @staticmethod
    def _can_upload(t: Task) -> bool:
        return bool(t.chart and t.approved and t.out_file and
                    (t.status in (S_GEN, S_SAVE) or
                     (t.status == S_FAIL and t.error_stage == "upload")))

    def _upload_batch(self, ids: list[int], cfg: dict) -> None:
        import random as _random
        for idx, tid in enumerate(ids):
            t = self._task(tid)
            if not t or not self._can_upload(t):
                continue
            if self.stop_flag.is_set():
                break
            if idx > 0:
                gap = _random.uniform(*cfg.get("gap_range", (25, 70)))
                self.q.put(("note", f"批量间隔冷却 {gap:.0f}s（拟人化防风控）"))
                if self.stop_flag.wait(gap):
                    break
            try:
                def cb(msg: str, _tid=tid) -> None:
                    LOG.info("upload task=%s %s", _tid, msg)
                    self.q.put(("status", _tid, S_UPLOAD, msg))
                self.q.put(("status", tid, S_UPLOAD, ""))
                result = t.pending_upload or upload_file(
                    t.product, chart=t.chart, out_dir=Path(cfg.get("output_dir") or self.cfg.get("output_dir", ".")),
                    submit=cfg.get("auto_submit", False), status_cb=cb)
                if not result.saved:
                    self.save_check.clear()
                    self.q.put(("pending_upload", tid, result))
                    while not self.stop_flag.is_set():
                        if not self.save_check.wait(0.2):
                            continue
                        self.save_check.clear()
                        if self.stop_flag.is_set():
                            break
                        try:
                            result = confirm_saved(result)
                            if not result.saved:
                                raise ValueError("尚未验证保存成功")
                            break
                        except Exception as exc:
                            self.q.put(("status", tid, S_SAVE, str(exc)))
                    if not result.saved:
                        self.q.put(("status", tid, S_SAVE, "已暂停；编辑页保留，保存后点重试继续检查"))
                        break
                self.q.put(("saved", tid, result))
            except Exception as e:  # noqa: BLE001
                pending = getattr(e, "result", None)
                if pending is not None and not pending.saved:
                    self.q.put(("pending_upload", tid, pending))
                    self.q.put(("status", tid, S_SAVE, f"{e}；点重试检查保存，或右键放弃本次上传"))
                else:
                    self.q.put(("failed", tid, "upload", str(e)))
                break  # 未确认本项结果时，不推进到另一商品

    def stop(self) -> None:
        self.stop_flag.set()
        self.save_check.set()

    # ── 队列轮询（主线程） ──────────────────────────────────
    def _poll(self) -> None:
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "status":
                    _, tid, status, message = msg
                    t = self._task(tid)
                    if t:
                        t.status, t.message = status, message
                        self._update_tree(t)
                        self._refresh_summary()
                elif kind == "note":
                    self.statusbar.config(text=msg[1])
                elif kind == "chart":
                    _, tid, chart, approved = msg
                    t = self._task(tid)
                    if t:
                        t.chart, t.approved = chart, approved
                elif kind == "generated":
                    _, tid, path = msg
                    t = self._task(tid)
                    if t:
                        t.out_file, t.status, t.error_stage = path, S_GEN, ""
                        t.message = f"已生成 {Path(path).name}"
                        self._update_tree(t)
                elif kind == "pending_upload":
                    _, tid, result = msg
                    t = self._task(tid)
                    if t:
                        t.pending_upload, t.status, t.error_stage = result, S_SAVE, "upload"
                        t.message = result.message + "；在浏览器提交后点「检查保存并继续」"
                        self._update_tree(t)
                    self.btn_confirm.config(state="normal")
                elif kind == "saved":
                    _, tid, result = msg
                    t = self._task(tid)
                    if t:
                        t.pending_upload, t.status, t.error_stage = None, S_OK, ""
                        t.message = result.message
                        self._update_tree(t)
                    self.btn_confirm.config(state="disabled")
                elif kind == "discarded":
                    t = self._task(msg[1])
                    if t:
                        t.pending_upload, t.status, t.error_stage = None, S_GEN, ""
                        t.message = "已放弃本次上传，可重新上传"
                        self._update_tree(t)
                elif kind == "failed":
                    _, tid, stage, err = msg
                    LOG.info("failure phase=%s task=%s reason=%s", stage, tid, err)
                    t = self._task(tid)
                    if t:
                        t.status, t.error_stage, t.message = S_FAIL, stage, err
                        self._update_tree(t)
                elif kind == "ocr_done":
                    _, tid, chart = msg
                    t = self._task(tid)
                    if t:
                        t.chart = chart
                        t.approved = False
                        t.error_stage = ""
                        t.status = S_REVIEW
                        t.message = "待审核"
                        self._update_tree(t)
                    if self._rv and tid in self._rv["ids"]:
                        self._rv_refresh_row(tid)
                        if self._rv["current"] is None:
                            self._rv_load(tid)
                elif kind == "ocr_fail":
                    _, tid, err = msg
                    t = self._task(tid)
                    if t:
                        t.status = S_FAIL
                        t.error_stage = "ocr"
                        t.message = f"识别失败: {err}"
                        self._update_tree(t)
                    if self._rv and tid in self._rv["ids"]:
                        self._rv_refresh_row(tid)
                elif kind == "batch_done":
                    self._job_pending = False
                    self.btn_start.config(state="normal")
                    self.btn_upload.config(state="normal")
                    self.btn_confirm.config(state="disabled")
                    self._refresh_summary()
        except queue.Empty:
            pass
        self.root.after(120, self._poll)

    def _generate_local(self, ids: list[int], outdir: str) -> None:
        """阶段1b：全部生成 —— 仅本地文件（用户要求：生成≠上传）。"""
        for tid in ids:
            t = self._task(tid)
            if self.stop_flag.is_set():
                break
            if not t or not t.approved or t.status == S_CANCEL:
                continue
            try:
                path, _, _ = self._generate_file(t, t.chart, outdir)
                self.q.put(("generated", tid, str(path)))
            except Exception as e:  # noqa: BLE001
                self.q.put(("failed", tid, "generate", str(e)))

    def run(self) -> None:
        self._refresh_summary()
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
