import asyncio, sys, tempfile, json
from pathlib import Path
from datetime import datetime, timedelta
from PIL import Image
from toolbox.models import Task
from toolbox.materials import scan_root, import_tasks, precheck_task
from toolbox.state import StateStore
from toolbox.engine import Engine, FakeDriver
from toolbox.engine.plan import preset_plan

def mk(root, name, n=2, extra=None):
    d = root / name / "主图1x1"; d.mkdir(parents=True)
    for i in range(1, n+1):
        Image.new("RGB", (800, 800), (i*20, 10, 10)).save(d / f"{i}.jpg")
    return root / name

class Clock:
    def __init__(s): s.t = datetime(2026,11,12,9,0,0)
    def now(s): return s.t
def make_engine(tmp, driver, name="s.sqlite3"):
    c = Clock()
    async def sleep(x): c.t += timedelta(seconds=x)
    store = StateStore(tmp / name)
    return Engine(driver, store, sleep=sleep, clock=c.now, lock_path=tmp/"lock", run_dir=tmp/"runs",
                  confirm_callback=lambda e: "submit"), store

def plan(mode="auto"):
    p = preset_plan("只换主图"); p["run_mode"] = mode; return p

print("== A. 一个结果不明的链接是否挡住后面所有链接 ==")
with tempfile.TemporaryDirectory() as t:
    t = Path(t); root = t/"m"; root.mkdir()
    a = Task("1000000000001", mk(root, "1000000000001")); b = Task("1000000000002", mk(root, "1000000000002"))
    drv = FakeDriver(faults=[{"action":"confirm_saved","kind":"unknown","item_id":a.item_id,"commit":False,"times":1}])
    eng, store = make_engine(t, drv)
    r1 = asyncio.run(eng.run_batch([a, b], plan()))
    print(" 第1次:", r1["status"], [(i["item_id"][-1], i["status"]) for i in r1["items"]], "| B 打开次数", drv.count("open", b.item_id))
    for k in range(2, 4):
        r = asyncio.run(eng.run_batch([a, b], plan()))
        print(f" 第{k}次:", r["status"], [(i["item_id"][-1], i["status"]) for i in r["items"]], "| B 打开次数", drv.count("open", b.item_id))

print("== B. 平台要求补必填项是否停整批 ==")
with tempfile.TemporaryDirectory() as t:
    t = Path(t); root = t/"m"; root.mkdir()
    a = Task("1000000000001", mk(root, "1000000000001")); b = Task("1000000000002", mk(root, "1000000000002"))
    drv = FakeDriver(faults=[{"action":"confirm_saved","kind":"mandatory_fields","item_id":a.item_id,"message":"风格为必填项","times":1}])
    eng, store = make_engine(t, drv)
    r = asyncio.run(eng.run_batch([a, b], plan()))
    print(" 结果:", r["status"], [(i["item_id"][-1], i["status"]) for i in r["items"]], "| B 打开次数", drv.count("open", b.item_id))
    r = asyncio.run(eng.run_batch([a, b], plan()))
    print(" 再跑:", r["status"], [(i["item_id"][-1], i["status"], i["reason"][:18]) for i in r["items"]], "| B 打开次数", drv.count("open", b.item_id))

print("== C. 默认节奏下事件日志写了多少条 ==")
with tempfile.TemporaryDirectory() as t:
    t = Path(t); root = t/"m"; root.mkdir()
    tasks = [Task(f"100000000000{i}", mk(root, f"100000000000{i}")) for i in range(1, 4)]
    eng, store = make_engine(t, FakeDriver())
    r = asyncio.run(eng.run_batch(tasks, plan()))
    ev = store.list_events(r["run_id"])
    from collections import Counter
    print(" 3 个链接:", len(ev), "条事件", dict(Counter(e["type"] for e in ev)))
    # 暂停 10 分钟
    eng2, store2 = make_engine(t, FakeDriver(), "s2.sqlite3")
    orig = eng2.sleep; n = {"k": 0}
    async def sleep(x):
        n["k"] += 1
        if n["k"] == 6000: eng2.resume()
        await orig(x)
    eng2.sleep = sleep; eng2.pause()
    r = asyncio.run(eng2.run_batch(tasks[:1], plan()))
    ev = store2.list_events(r["run_id"])
    print(" 暂停 10 分钟:", len(ev), "条事件", dict(Counter(e["type"] for e in ev)))

print("== D. 文件夹名识别宝贝ID ==")
with tempfile.TemporaryDirectory() as t:
    t = Path(t)
    for n in ["2024新款连衣裙", "1095390295310_喀什", "1095390295310春款", "12", "新款1095390295310"]:
        (t/n).mkdir()
    r = scan_root(t)
    print(" 识别为任务:", [(x.item_id, x.note) for x in r.tasks]); print(" 无法识别:", [Path(x).name for x in r.unrecognized]); print(" 错误:", r.errors)

print("== E. Windows 系统文件 / F. 排序 / H. 名字长度 ==")
with tempfile.TemporaryDirectory() as t:
    t = Path(t); d = mk(t, "1000000000001", 1)
    (d/"主图1x1"/"Thumbs.db").write_bytes(b"\xd0\xcf\x11\xe0junk"); (d/"主图1x1"/"desktop.ini").write_text("[x]")
    c = precheck_task(Task("1000000000001", d))["images_11"]; print(" 带 Thumbs.db:", c.status, c.reasons)
    d2 = t/"1000000000002"; dd = d2/"详情图"; dd.mkdir(parents=True)
    for i in range(1, 13): Image.new("RGB", (750, 1000)).save(dd/f"{i}.jpg")
    c = precheck_task(Task("1000000000002", d2))["detail"]; print(" 1..12.jpg 的顺序:", [p.stem for p in c.files])
    print(" 图片空间名:", c.payload["names"][0], "长度", len(c.payload["names"][0]))
    (d2/"长图.png").write_bytes(b""); Image.new("RGB",(800,1200)).save(d2/"长图.png")
    print(" 长图.png:", precheck_task(Task("1000000000002", d2))["long_image"].status)

print("== G. Excel 另存的 GBK 编码 CSV ==")
with tempfile.TemporaryDirectory() as t:
    t = Path(t); (t/"素材A").mkdir()
    (t/"任务.csv").write_bytes("宝贝ID,素材目录\r\n1095390295310,素材A\r\n".encode("gbk"))
    r = import_tasks(t/"任务.csv"); print(" 任务:", len(r.tasks), "错误:", r.errors)
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.append(["宝贝ID","素材目录"]); ws.append([1095390295310,"素材A"]); ws["D1"] = None; ws.column_dimensions["C"].width = 30; ws["C2"] = " "
    wb.save(t/"任务.xlsx"); r = import_tasks(t/"任务.xlsx"); print(" xlsx 第三列有空格:", len(r.tasks), r.errors)
