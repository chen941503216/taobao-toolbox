"""驱动专用离线检查必须早于开页、节奏等待和每日额度消费。"""
from datetime import datetime, timedelta

import pytest

from toolbox.engine import Engine, FakeDriver, Fault
from toolbox.engine.driver import DriverError
from toolbox.engine.plan import default_plan
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


IDS = [str(1000000000001 + index) for index in range(5)]


class Clock:
    def __init__(self):
        self.current = datetime(2026, 11, 12, 9)
        self.waits = []

    def now(self):
        return self.current

    async def sleep(self, seconds):
        self.waits.append(seconds)
        self.current += timedelta(seconds=seconds)


class CheckingDriver(FakeDriver):
    def __init__(self, clock, rejection=None, faults=None):
        super().__init__(faults=faults)
        self.clock = clock
        self.rejection = rejection
        self.checks = []

    async def validate_materials(self, task, materials):
        self.checks.append((task.item_id, dict(materials), self.clock.now()))
        if self.rejection:
            self.rejection(self, task, materials)


@pytest.fixture
def build(tmp_path):
    with StateStore(tmp_path / "state.sqlite3") as store:
        def factory(rejection=None, faults=None, statuses=None, modules=("images_34", "images_11"), mode="dry"):
            clock = Clock()
            driver = CheckingDriver(clock, rejection, faults)
            plan = default_plan()
            plan["run_mode"] = mode
            for module in MODULE_ORDER:
                plan["modules"][module]["enabled"] = module in modules
            plan["pacing"].update(gap_seconds=[93, 93], batch_gap_seconds=[127, 127],
                                  items_per_batch=2, stop_after_consecutive_failures=10)

            def precheck(task):
                return {module: Precheck(module, (statuses or {}).get(module, "ready"),
                                         fingerprint=task.item_id + "-" + module)
                        for module in MODULE_ORDER}

            engine = Engine(driver, store, prechecker=precheck, clock=clock.now,
                            sleep=clock.sleep, random_uniform=lambda low, high: low,
                            lock_path=tmp_path / "run.lock", run_dir=tmp_path / "runs")
            return engine, driver, plan, clock, store
        yield factory


def tasks(*ids):
    return [Task(item_id, "unused") for item_id in (ids or [IDS[0]])]


def reject_png(driver, task, materials):
    raise DriverError("invalid_material", "主图1x1/1.png：真实页面目前只支持 JPG，PNG 尚未验证", module="images_11")


@pytest.mark.asyncio
async def test_fake_material_check_has_no_effect_or_page_calls():
    driver = FakeDriver()
    await driver.validate_materials(Task(IDS[0], "unused"), {"images_11": Precheck("images_11", "ready")})
    assert driver.calls == []
    assert driver.item_id is None
    assert driver.working is None
    assert driver.saved == {}


@pytest.mark.asyncio
async def test_driver_rejection_is_invalid_before_any_page_or_wait(build):
    engine, driver, plan, clock, store = build(reject_png)
    result = await engine.run_batch(tasks(), plan)

    assert result["items"][0]["status"] == "invalid"
    assert result["items"][0]["attempts"] == 0
    assert "主图1x1/1.png" in result["items"][0]["reason"]
    assert driver.calls == []
    assert len(driver.checks) == 1
    assert list(driver.checks[0][1]) == ["images_34", "images_11"]
    assert store.get_module(IDS[0], "images_11")["status"] == "invalid"
    assert store.get_module(IDS[0], "images_34")["status"] == "pending"
    assert store.daily_count(clock.now().date()) == 0
    assert clock.waits == []
    record = store.list_run_items(result["run_id"])[0]
    assert record["counted"] is False
    assert record["error_type"] == "invalid_material"
    events = [event for event in store.list_events(result["run_id"])
              if event.get("action") == "driver_material_check"]
    assert len(events) == 1
    assert events[0]["module"] == "images_11"
    assert events[0]["result"] == "invalid"


@pytest.mark.asyncio
async def test_driver_rejection_without_module_marks_ready_modules_invalid(build):
    def reject(driver, task, materials):
        raise DriverError("deterministic", "本链接素材不适合此驱动")

    engine, driver, plan, _, store = build(reject)
    result = await engine.run_batch(tasks(), plan)
    assert result["items"][0]["status"] == "invalid"
    assert [store.get_module(IDS[0], module)["status"] for module in ("images_34", "images_11")] == ["invalid", "invalid"]
    assert driver.calls == []


@pytest.mark.asyncio
async def test_check_receives_only_enabled_ready_unfinished_modules(build):
    engine, driver, plan, _, store = build(statuses={"detail": "no_material"},
                                          modules=("images_34", "images_11", "detail"))
    task = tasks()[0]
    store.upsert_task(task)
    store.set_module(task.item_id, "images_34", "done", fingerprint=task.item_id + "-images_34")

    result = await engine.run_batch([task], plan)

    assert result["items"][0]["status"] == "dry"
    assert all(list(materials) == ["images_11"] for _, materials, _ in driver.checks)
    assert driver.count("delete", module="images_34") == 0
    assert driver.count("delete", module="detail") == 0
    assert driver.count("delete", module="images_11") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["invalid", "no_material"])
async def test_common_precheck_rejection_or_empty_skips_driver_check(build, status):
    engine, driver, plan, clock, _ = build(statuses={"images_11": status}, modules=("images_11",))
    await engine.run_batch(tasks(), plan)
    assert driver.checks == []
    assert driver.calls == []
    assert clock.waits == []


@pytest.mark.asyncio
async def test_invalid_items_do_not_consume_previous_gap_or_batch_slot(build):
    def reject(driver, task, materials):
        if task.item_id in (IDS[1], IDS[3]):
            reject_png(driver, task, materials)

    engine, driver, plan, clock, store = build(reject)
    result = await engine.run_batch(tasks(*IDS), plan)
    assert [item["status"] for item in result["items"]] == ["dry", "invalid", "dry", "invalid", "dry"]
    assert driver.count("open", IDS[1]) == driver.count("open", IDS[3]) == 0
    assert sum(clock.waits) == 93 + 127
    assert store.daily_count(clock.now().date()) == 3
    checks = {item_id: when for item_id, _, when in driver.checks if item_id in (IDS[1], IDS[3])}
    assert checks[IDS[1]] == datetime(2026, 11, 12, 9)
    assert checks[IDS[3]] == datetime(2026, 11, 12, 9) + timedelta(seconds=93)


@pytest.mark.asyncio
async def test_rejection_is_reported_even_after_daily_quota_without_wait(build):
    def reject(driver, task, materials):
        if task.item_id == IDS[1]:
            reject_png(driver, task, materials)

    engine, driver, plan, clock, store = build(reject)
    plan["pacing"]["daily_limit"] = 1
    result = await engine.run_batch(tasks(*IDS[:3]), plan)
    assert [item["status"] for item in result["items"]] == ["dry", "invalid", "pending"]
    assert store.daily_count(clock.now().date()) == 1
    assert clock.waits == []
    assert driver.count("open") == 1


@pytest.mark.asyncio
async def test_retry_rechecks_materials_before_open_and_does_not_retry_rejection(build):
    def reject_after_first_open(driver, task, materials):
        if driver.count("open", task.item_id):
            reject_png(driver, task, materials)

    engine, driver, plan, clock, store = build(reject_after_first_open, faults=[Fault("add", "timeout")])
    result = await engine.run_batch(tasks(), plan)
    assert result["items"][0]["status"] == "invalid"
    assert result["items"][0]["attempts"] == 1
    assert driver.count("open") == 1
    assert driver.count("submit") == 0
    assert sum(clock.waits) == 20  # 已发生的瞬态失败退避保留；拒绝后不再等。
    assert store.daily_count(clock.now().date()) == 1  # 已开过的页面不抹掉额度记录。


@pytest.mark.asyncio
async def test_material_check_runs_again_after_pacing_wait(build):
    def reject_after_gap(driver, task, materials):
        if task.item_id == IDS[1] and driver.clock.now() >= datetime(2026, 11, 12, 9, 1, 33):
            reject_png(driver, task, materials)

    engine, driver, plan, clock, store = build(reject_after_gap)
    result = await engine.run_batch(tasks(*IDS[:3]), plan)
    assert [item["status"] for item in result["items"]] == ["dry", "invalid", "dry"]
    assert driver.count("open", IDS[1]) == 0
    assert store.daily_count(clock.now().date()) == 2
    assert sum(clock.waits) == 93
    assert result["items"][1]["attempts"] == 0


@pytest.mark.asyncio
async def test_rejection_after_submit_preserves_unresolved_submission_and_stops(build):
    def reject_on_readback(driver, task, materials):
        if driver.count("submit", task.item_id):
            reject_png(driver, task, materials)

    engine, driver, plan, _, store = build(reject_on_readback, mode="auto")
    result = await engine.run_batch(tasks(*IDS[:2]), plan)
    assert result["status"] == "attention"
    assert result["items"][0]["status"] == "attention"
    assert driver.count("submit") == 1
    assert driver.count("open") == 1
    assert driver.count("open", IDS[1]) == 0
    assert IDS[0] in store.unresolved_submissions()
    assert store.get_module(IDS[0], "images_11")["status"] == "attention"

