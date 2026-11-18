"""审核用：在临时数据目录里启动界面，模拟模式跑一遍，再切到真实模式看界面表现。不点「开始运行」，不启动浏览器。"""
import sys, shutil, json
from pathlib import Path
from PIL import Image
import tkinter as tk
base = Path(sys.argv[1]); mat = base / "素材"; data = base / "data"; SAMPLE = sys.argv[2]
def img(p, w, h): p.parent.mkdir(parents=True, exist_ok=True); Image.new("RGB", (w, h), (200, 120, 90)).save(p)
a = mat/"1095390295310_喀什衬衫"
for i in range(1, 3): img(a/"主图1x1"/f"{i}.jpg", 800, 800)
(a/"尺码表.png").parent.mkdir(parents=True, exist_ok=True); shutil.copy(SAMPLE, a/"尺码表.png")
b = mat/"1096941974745_local裤"; img(b/"主图1x1"/"1.jpg", 800, 800)
from toolbox.gui.app import ToolboxApp
from toolbox.gui.service import ToolboxService
root = tk.Tk()
service = ToolboxService(data, engine_options={"lock_path": base/"lock"})
app = ToolboxApp(root, service)
root.geometry("1240x850+40+40")
def dump(name, win=None, only=None):
    w = win or root; w.update_idletasks(); w.update()
    print("\n######## " + name + " | 标题：" + root.title())
    def walk(x):
        if not x.winfo_viewable() and x is not w: return
        cls = x.winfo_class()
        try:
            if cls == "Treeview":
                print("  [表格] " + " | ".join(x.heading(c)["text"] for c in x["columns"]))
                for iid in x.get_children()[:12]: print("     · " + str(x.item(iid)["text"]) + " " + " | ".join(str(v) for v in x.item(iid)["values"])[:200])
            elif cls == "Text":
                t = x.get("1.0", "end").strip()
                if t: print("  [文本框] " + t[:700].replace("\n", "\n            "))
            elif cls in ("TLabel", "Label", "TButton", "TCheckbutton", "TRadiobutton", "TLabelframe"):
                t = str(x.cget("text"))
                if not t and cls in ("TLabel", "Label"):
                    try: t = x.getvar(str(x.cget("textvariable")))
                    except Exception: t = ""
                st = ""
                if cls in ("TCheckbutton", "TRadiobutton", "TButton"):
                    try: st = "（禁用）" if "disabled" in x.state() else ""
                    except Exception: pass
                if t: print("  [%s] %s%s" % ({"TButton": "按钮", "TCheckbutton": "勾选", "TRadiobutton": "单选", "TLabelframe": "分组"}.get(cls, "文字"), t.replace("\n", " / ")[:260], st))
            elif cls in ("TCombobox", "TEntry", "Entry"): print("  [输入] " + x.get())
        except Exception as e: print("  ?", cls, e)
        for c in x.winfo_children(): walk(c)
    walk(w)
def wait(cond, then, n=0):
    if cond() or n > 250: root.after(350, then)
    else: root.after(100, lambda: wait(cond, then, n + 1))
steps = []
def nxt():
    if steps: steps.pop(0)()
def s_scan(): app.last_root = str(mat); app._send("scan", app._imported, root=str(mat)); wait(lambda: len(app.snapshot["tasks"]) >= 2, nxt)
def s_sim_run():
    app.tasks_tree.selection_set(app.tasks_tree.get_children()); app._load_form(__import__("toolbox.engine.plan", fromlist=["preset_plan"]).preset_plan("只换主图"))
    for k in ("gap_min", "gap_max", "batch_gap_min", "batch_gap_max"): app.form_vars[k].set("1")
    app.scope_var.set("全部"); app.precheck(); wait(lambda: app.receipt is not None, lambda: (app.seen_var.set(True), app.start_run(), wait(lambda: app.confirm_window is not None, nxt)))
def s_confirm_all():
    def loop():
        if app.confirm_window is not None and app.confirm_request_id:
            rid = app.confirm_request_id; app.confirm_request_id = None; app._send("confirm", lambda r: None, request_id=rid, decision="submit")
        if app.running: root.after(200, loop)
        else: root.after(600, nxt)
    loop()
def s_sim_tasks(): app.notebook.select(app.tabs["任务"]); root.after(400, lambda: (dump("A 模拟模式 · 任务（跑完后）"), nxt()))
def s_switch_real():
    app.driver_var.set("real"); app.mode_switching = True
    app._send("mode_switch", app._switched_mode, driver="real", confirmed=True); wait(lambda: getattr(app, "driver_mode", "fake") == "real" and bool(getattr(app, "capability_states", None)), nxt)
def s_real_tasks(): app.notebook.select(app.tabs["任务"]); root.after(500, lambda: (dump("B 真实模式 · 任务（刚切换）"), nxt()))
def s_real_import(): app._send("scan", app._imported, root=str(mat)); wait(lambda: len(app.snapshot["tasks"]) >= 2, nxt)
def s_real_tasks2(): root.after(400, lambda: (dump("C 真实模式 · 任务（导入同一批素材后）"), nxt()))
def s_real_plan():
    app.notebook.select(app.tabs["方案"]); app._load_form(__import__("toolbox.engine.plan", fromlist=["preset_plan"]).preset_plan("全部更换")); app._capabilities_loaded({"modules": app.capability_states, "registry_error": app.registry_error})
    app.validate_form(); root.after(400, lambda: (dump("D 真实模式 · 方案（载入「全部更换」、逐品确认）"), nxt()))
def s_real_plan_dry():
    app.mode_var.set("演练（不提交）"); app._mode_changed(); app.validate_form(); print("\n>> 改成演练后的校验结果:", app.plan_error.get())
    app.mode_var.set("逐品确认"); app._mode_changed()
    for m in ("images_34", "images_11", "long_image", "detail"): app.module_vars[m].set(False)
    app.validate_form(); print(">> 只留尺寸表、逐品确认:", app.plan_error.get())
    app.form_vars["gap_min"].set("10"); app.validate_form(); print(">> 链接间隔最小值改成 10 秒:", app.plan_error.get()); app.form_vars["gap_min"].set("90")
    nxt()
def s_real_settings(): app.notebook.select(app.tabs["设置"]); root.after(400, lambda: (dump("E 真实模式 · 设置"), nxt()))
def s_real_run_tab(): app.notebook.select(app.tabs["运行"]); root.after(400, lambda: (dump("F 真实模式 · 运行（未开跑）"), nxt()))
def s_back_fake():
    app.driver_var.set("fake"); app.mode_switching = True; app._send("mode_switch", app._switched_mode, driver="fake", confirmed=True)
    wait(lambda: getattr(app, "driver_mode", "") == "fake" and len(app.snapshot["tasks"]) >= 2, lambda: (app.notebook.select(app.tabs["任务"]), root.after(500, lambda: (dump("G 切回模拟模式 · 任务"), nxt()))))
def s_quit():
    print("\n数据目录结构:", sorted(str(p.relative_to(data)) for p in data.rglob("*") if p.is_file() and p.suffix in (".sqlite3", ".json", ".xlsx"))[:14]); app.request_close()
steps[:] = [s_scan, s_sim_run, s_confirm_all, s_sim_tasks, s_switch_real, s_real_tasks, s_real_import, s_real_tasks2, s_real_plan, s_real_plan_dry, s_real_settings, s_real_run_tab, s_back_fake, s_quit]
wait(lambda: app.reader is not None, nxt)
root.after(150000, root.destroy); root.mainloop(); print("exited")
