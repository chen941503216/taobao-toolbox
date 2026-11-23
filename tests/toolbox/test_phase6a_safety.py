"""阶段 6a 安全增量：仅内存驱动、假页面、本地文件；绝不创建浏览器。"""
import ast
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from openpyxl import load_workbook

from toolbox.drivers.real import RealDriver
from toolbox.engine import Engine, FakeDriver
from toolbox.engine.plan import preset_plan
from toolbox.engine.real_gate import guard_driver_plan, real_pacing_errors
from toolbox.gui.reader import GuiReader
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


class WiredDriver(FakeDriver):
    is_fake = False
    implemented_modules = frozenset(("size_chart",))


def dry_plan():
    plan = preset_plan("只传尺码表")
    plan["run_mode"] = "dry"
    return plan


@pytest.mark.parametrize("key,low,label", [
    ("gap_seconds", 89, "链接间隔"), ("batch_gap_seconds", 119, "批次间隔")])
@pytest.mark.parametrize("mode", ["dry", "confirm", "auto"])
def test_real_gate_rejects_low_minimum_before_calls(tmp_path, key, low, label, mode):
    registry = tmp_path / "verified.json"
    registry.write_text('{"size_chart":{"verified":true,"verified_at":"test",'
                        '"evidence":"test-only"}}', encoding="utf-8")
    driver = WiredDriver()
    plan = dry_plan()
    plan["run_mode"] = mode
    plan["pacing"][key] = [low, 200]
    with pytest.raises(ValueError, match=label + "最小值不能低于默认值"):
        guard_driver_plan(driver, plan, registry)
    assert driver.calls == []


@pytest.mark.parametrize("gaps", [([90, 90], [120, 120]), ([100, 101], [140, 141])])
def test_exact_default_minimum_and_slower_are_allowed(gaps):
    plan = dry_plan()
    plan["pacing"]["gap_seconds"], plan["pacing"]["batch_gap_seconds"] = gaps
    guard_driver_plan(WiredDriver(), plan)
    assert real_pacing_errors(plan) == []


def test_fake_zero_pacing_is_still_allowed():
    plan = dry_plan()
    plan["pacing"].update(gap_seconds=[0, 0], batch_gap_seconds=[0, 0])
    guard_driver_plan(FakeDriver(), plan)
    assert len(real_pacing_errors(plan)) == 2


@pytest.mark.parametrize("filename", ["dry_size_chart.py", "dry_images.py", "first_real_submit_size_chart.py"])
def test_single_link_manual_checks_keep_default_pacing_without_running_them(filename):
    # 只解析源码；不导入、不调用 run/main，也不执行脚本中的纯函数。
    path = Path(__file__).resolve().parents[2] / "toolbox" / "manual_checks" / filename
    tree = ast.parse(path.read_text(encoding="utf-8"))
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert any(isinstance(node.func, ast.Name) and node.func.id in {"preset_plan", "default_plan"}
               for node in calls)
    assert not any(isinstance(node, ast.Constant) and node.value in {"gap_seconds", "batch_gap_seconds"}
                   for node in ast.walk(tree) if isinstance(getattr(node, "value", None), str))
    plan = dry_plan()
    guard_driver_plan(WiredDriver(), plan)


class Clock:
    def __init__(self):
        self.current = datetime(2026, 11, 12, 9)
        self.waits = []

    def now(self):
        return self.current

    async def sleep(self, seconds):
        self.waits.append(seconds)
        self.current += timedelta(seconds=seconds)


class ObservedDriver(WiredDriver):
    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.steps = []

    async def prepare_materials(self, task, materials):
        self.steps.append(("prepare", task.item_id, self.clock.now()))

    async def open(self, item_id):
        self.steps.append(("open", item_id, self.clock.now()))
        await super().open(item_id)


def build_engine(tmp_path, store, *, status=None, event_callback=None):
    clock = Clock()
    driver = ObservedDriver(clock)
    def precheck(task):
        return {m: Precheck(m, (status or {}).get(task.item_id, "ready"), fingerprint="new-" + m)
                for m in MODULE_ORDER}
    engine = Engine(driver, store, prechecker=precheck, clock=clock.now, sleep=clock.sleep,
                    random_uniform=lambda lo, hi: lo, event_callback=event_callback,
                    lock_path=tmp_path / "run.lock", run_dir=tmp_path / "runs")
    return engine, driver, clock


@pytest.mark.asyncio
async def test_selfcheck_startup_buffer_happens_once_before_first_preparation(tmp_path):
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine, driver, clock = build_engine(tmp_path, store)
        result = await engine.run_batch([Task("123456789", tmp_path)], dry_plan(),
                                        initial_gap=True, shop_name="已确认店铺")
        assert sum(clock.waits) == 3
        assert driver.steps[0] == ("prepare", "123456789", datetime(2026, 11, 12, 9, 0, 3))
        waits = [event for event in store.list_events(result["run_id"]) if event["type"] == "wait_start"]
        assert [(event["action"], event["total_seconds"]) for event in waits] == [("startup_buffer", 3)]
        assert store.daily_count(clock.now().date()) == 1
        run = store.get_run(result["run_id"])
        assert run["driver"] == result["driver"] == "real"
        assert run["shop_name"] == result["shop_name"] == "已确认店铺"
        book = load_workbook(result["report_path"])
        summary = dict(book["汇总"].values)
        assert summary["数据模式"] == "真实"
        assert summary["店铺名"] == "已确认店铺"
        assert summary["运行模式"] == "演练（不提交）"
        book.close()
        reader = GuiReader(store.path)
        try:
            assert reader.runs()[0]["shop_name"] == "已确认店铺"
        finally:
            reader.close()


@pytest.mark.asyncio
async def test_startup_buffer_skips_invalid_tasks_and_keeps_original_batch_boundaries(tmp_path):
    ids = ["123456789", "123456790", "123456791", "123456792"]
    plan = dry_plan()
    plan["pacing"]["items_per_batch"] = 2
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine, driver, clock = build_engine(tmp_path, store, status={ids[0]: "invalid"})
        result = await engine.run_batch([Task(item, tmp_path) for item in ids], plan, initial_gap=True)
        waits = [event for event in store.list_events(result["run_id"]) if event["type"] == "wait_start"]
        assert [(e["action"], e["total_seconds"]) for e in waits] == [
            ("startup_buffer", 3), ("item_gap", 90), ("batch_gap", 120)]
        assert driver.steps[0][1] == ids[1]
        assert store.daily_count(clock.now().date()) == 3


@pytest.mark.asyncio
async def test_startup_buffer_can_stop_before_any_platform_call(tmp_path):
    engine = None
    def callback(event):
        if event["type"] == "wait_start":
            engine.stop()
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine, driver, clock = build_engine(tmp_path, store, event_callback=callback)
        result = await engine.run_batch([Task("123456789", tmp_path)], dry_plan(), initial_gap=True)
        assert result["status"] == "stopped"
        assert not driver.steps
        assert not clock.waits
        assert store.daily_count(clock.now().date()) == 0


@pytest.mark.asyncio
async def test_startup_buffer_rechecks_materials_before_opening(tmp_path):
    item_id = "123456789"
    material_status = {item_id: "ready"}

    def callback(event):
        if event["type"] == "wait_start" and event["action"] == "startup_buffer":
            material_status[item_id] = "invalid"

    with StateStore(tmp_path / "state.sqlite3") as store:
        engine, driver, clock = build_engine(tmp_path, store, status=material_status, event_callback=callback)
        result = await engine.run_batch([Task(item_id, tmp_path)], dry_plan(), initial_gap=True)
        assert result["status"] == "failed"
        assert result["items"][0]["error_type"] == "material_changed"
        assert not driver.steps
        assert store.daily_count(clock.now().date()) == 0


@pytest.mark.asyncio
async def test_original_single_link_without_selfcheck_has_no_initial_wait(tmp_path):
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine, driver, clock = build_engine(tmp_path, store)
        await engine.run_batch([Task("123456789", tmp_path)], dry_plan())
        assert not clock.waits
        assert driver.count("open") == 1


@pytest.mark.asyncio
async def test_readonly_page_check_keeps_guard_target_and_never_clears_guides(tmp_path):
    calls = []
    class Driver(RealDriver):
        async def _guard(self):
            calls.append("guard")
        def _target(self):
            calls.append("target")
        async def _dismiss_overlays(self):
            calls.append("dismiss")
    # 构造惰性驱动不启动会话；page 仅是内存哨兵。
    driver = Driver(session=object(), output_dir=tmp_path)
    driver.page = object()
    await driver.check_page(readonly=True)
    assert calls == ["guard", "target"]
    assert driver._guides_cleared is False
    await driver.check_page()
    assert calls == ["guard", "target", "guard", "target", "dismiss"]
    assert driver._guides_cleared is True


def test_legacy_run_defaults_to_simulation_in_history_and_excel(tmp_path):
    from toolbox.report import export_report
    with StateStore(tmp_path / "state.sqlite3") as store:
        run_id = store.start_run(dry_plan())
        path = export_report(store, run_id, tmp_path / "report.xlsx")
        reader = GuiReader(store.path)
        try:
            run = reader.runs()[0]
            assert run["driver"] == "fake" and run["shop_name"] == ""
        finally:
            reader.close()
    book = load_workbook(path)
    assert dict(book["汇总"].values)["数据模式"] == "模拟"
    book.close()


def test_migrated_history_projects_evidence_paths_without_rewriting_audit(tmp_path):
    from toolbox.gui.data_layout import prepare_data_layout
    from toolbox.report import export_report
    old_baseline = tmp_path / "runs" / "old" / "before.json"
    old_shot = tmp_path / "runs" / "old" / "failure.png"
    old_report = tmp_path / "reports" / "old.xlsx"
    for path in (old_baseline, old_shot, old_report):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("evidence", encoding="utf-8")
    with StateStore(tmp_path / "state.sqlite3") as store:
        store.upsert_task(Task("123456789", tmp_path))
        run_id = store.start_run(dry_plan(), report_path=str(old_report))
        store.record_item(run_id, "123456789", "failed")
        store.set_module("123456789", "size_chart", "failed", run_id=run_id,
                         baseline_path=str(old_baseline), screenshot_path=str(old_shot))
        store.record_event({"type": "module_result", "run_id": run_id, "item_id": "123456789",
                            "module": "size_chart", "baseline_path": str(old_baseline),
                            "screenshot_path": str(old_shot)})
    prepare_data_layout(tmp_path)
    reader = GuiReader(tmp_path / "fake" / "state.sqlite3")
    try:
        details = reader.detail("123456789")
        assert details["events"][0]["baseline_path"] == str(tmp_path / "fake" / "runs" / "old" / "before.json")
        assert reader.runs()[0]["report_path"] == str(tmp_path / "fake" / "reports" / "old.xlsx")
        # 原始只追加事件不变，显示层与报告重导出才解析迁移后的路径。
        assert reader.store.list_events(run_id)[0]["baseline_path"] == str(old_baseline)
        target = export_report(reader.store, run_id, tmp_path / "fake" / "reports" / "new.xlsx")
    finally:
        reader.close()
    book = load_workbook(target)
    assert book["失败"]["H2"].value == str(tmp_path / "fake" / "runs" / "old" / "failure.png")
    assert book["失败"]["I2"].value == str(tmp_path / "fake" / "runs" / "old" / "before.json")
    book.close()


def test_real_report_never_resolves_a_path_into_fake_history(tmp_path):
    from toolbox.report.excel import relocated_report_paths
    fake = tmp_path / "fake" / "runs" / "old.png"
    fake.parent.mkdir(parents=True)
    fake.write_bytes(b"evidence")
    fields = {"screenshot_path": str(tmp_path / "runs" / "old.png")}
    with StateStore(tmp_path / "real" / "state.sqlite3") as store:
        assert relocated_report_paths(store, fields) == fields
