import asyncio, tempfile
from pathlib import Path
from datetime import datetime, timedelta
from PIL import Image
from toolbox.models import Task
from toolbox.state import StateStore
from toolbox.engine import Engine, FakeDriver
from toolbox.engine.plan import preset_plan

def mk(root, name, bad=False):
    d = root / name / "主图1x1"; d.mkdir(parents=True)
    Image.new("RGB", (800, 600 if bad else 800)).save(d / "1.jpg")
    return root / name
class Clock:
    def __init__(s): s.t = datetime(2026,11,12,9,0,0); s.waits=[]
    def now(s): return s.t
def make(tmp, driver):
    c = Clock()
    async def sleep(x): c.t += timedelta(seconds=x); c.waits.append(x)
    store = StateStore(tmp / "s.sqlite3")
    return Engine(driver, store, sleep=sleep, clock=c.now, lock_path=tmp/"lock", run_dir=tmp/"runs", confirm_callback=lambda e: "submit"), store, c
def plan():
    p = preset_plan("只换主图"); p["run_mode"] = "auto"; return p
show = lambda r: (r["status"], [(i["item_id"][-1], i["status"], i["reason"][:26]) for i in r["items"]])

print("== I. 删除时弹验证码，人工处理后重跑 ==")
with tempfile.TemporaryDirectory() as t:
    t = Path(t); root = t/"m"; root.mkdir()
    a = Task("1000000000001", mk(root, "1000000000001")); b = Task("1000000000002", mk(root, "1000000000002"))
    drv = FakeDriver(faults=[{"action":"delete","kind":"captcha","item_id":a.item_id,"times":1}])
    eng, store, c = make(t, drv)
    print(" 第1次:", show(asyncio.run(eng.run_batch([a, b], plan()))))
    print(" A 的 1:1 主图状态:", store.get_module(a.item_id, "images_11")["status"], "| A 已保存内容:", drv.saved[a.item_id]["images_11"])
    print(" 第2次:", show(asyncio.run(eng.run_batch([a, b], plan()))), "| A 打开次数", drv.count("open", a.item_id))

print("== J. 没开过页面的链接后面是否还等 90 秒 ==")
with tempfile.TemporaryDirectory() as t:
    t = Path(t); root = t/"m"; root.mkdir()
    tasks = [Task(f"100000000000{i}", mk(root, f"100000000000{i}", bad=(i < 4))) for i in range(1, 5)]
    drv = FakeDriver(); eng, store, c = make(t, drv)
    p = plan(); p["pacing"]["stop_after_consecutive_failures"] = 10
    r = asyncio.run(eng.run_batch(tasks, p))
    print(" 结果:", [(i["item_id"][-1], i["status"]) for i in r["items"]], "| 打开页面次数", drv.count("open"), "| 总等待秒数", round(sum(c.waits)))

print("== K. 每日上限：到上限后是否先白等一轮 ==")
with tempfile.TemporaryDirectory() as t:
    t = Path(t); root = t/"m"; root.mkdir()
    tasks = [Task(f"100000000000{i}", mk(root, f"100000000000{i}")) for i in range(1, 4)]
    drv = FakeDriver(); eng, store, c = make(t, drv)
    p = plan(); p["pacing"]["daily_limit"] = 1
    r = asyncio.run(eng.run_batch(tasks, p))
    print(" 结果:", show(r), "| 总等待秒数", round(sum(c.waits)))
