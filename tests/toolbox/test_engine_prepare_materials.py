"""预传发生在编辑页之前，遵守原额度、节奏和提交安全边界。"""
from datetime import datetime, timedelta

import pytest

from toolbox.engine import Engine, FakeDriver, Fault
from toolbox.engine.driver import DriverError
from toolbox.engine.plan import default_plan
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


IDS = [str(1000000000001 + index) for index in range(3)]


class Clock:
    def __init__(self):
        self.start = self.current = datetime(2026, 11, 12, 9)
        self.waits = []

    def now(self):
        return self.current

    async def sleep(self, seconds):
        self.waits.append(seconds)
        self.current += timedelta(seconds=seconds)


class PreparingDriver(FakeDriver):
    def __init__(self, clock, store, failures=None, faults=None):
        super().__init__(faults=faults)
        self.clock = clock
        self.store = store
        self.failures = list(failures or [])
        self.preparations = []
        self.steps = []
        self.run_directory = None

    def set_run_directory(self, path):
        self.run_directory = path

    def preparation_uses_page(self, materials):
        return True

    async def prepare_materials(self, task, materials):
        assert self.working is None
        self.steps.append(("prepare", task.item_id))
        self.preparations.append({"item_id": task.item_id, "modules": list(materials),
                                  "fingerprints": [check.fingerprint for check in materials.values()],
                                  "counted": self.store.daily_count(self.clock.now().date()),
                                  "at": (self.clock.now() - self.clock.start).total_seconds()})
        failure = self.failures.pop(0) if self.failures else None
        if failure:
            raise failure

    async def open(self, item_id):
        self.steps.append(("open", item_id))
        await super().open(item_id)


@pytest.fixture
def build(tmp_path):
    with StateStore(tmp_path / "state.sqlite3") as store:
        def factory(failures=None, faults=None, mode="dry", modules=("images_34", "images_11"), statuses=None):
            clock = Clock()
            driver = PreparingDriver(clock, store, failures, faults)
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


def tasks(count=1):
    return [Task(item_id, "unused") for item_id in IDS[:count]]


def waits_for(store, result):
    return [(event["action"], event["total_seconds"])
            for event in store.list_events(result["run_id"]) if event["type"] == "wait_start"]


@pytest.mark.asyncio
async def test_fake_preparation_is_a_complete_noop():
    driver = FakeDriver()
    materials = {"images_11": Precheck("images_11", "ready")}
    assert driver.preparation_uses_page(materials) is False
    await driver.prepare_materials(tasks()[0], materials)
    assert driver.calls == []
    assert driver.item_id is None
    assert driver.working is None
    assert driver.saved == {}


@pytest.mark.asyncio
async def test_dry_prepares_before_edit_and_receives_only_ready_unfinished_modules(build):
    engine, driver, plan, clock, store = build(
        modules=("images_34", "images_11", "detail"), statuses={"detail": "no_material"})
    task = tasks()[0]
    store.upsert_task(task)
    store.set_module(task.item_id, "images_34", "done", fingerprint=task.item_id + "-images_34")
    result = await engine.run_batch([task], plan)

    assert result["items"][0]["status"] == "dry"
    assert driver.steps == [("prepare", task.item_id), ("open", task.item_id)]
    assert driver.preparations == [{"item_id": task.item_id, "modules": ["images_11"],
                                     "fingerprints": [task.item_id + "-images_11"], "counted": 1, "at": 0}]
    assert driver.count("submit") == 0
    assert driver.count("delete", module="images_34") == driver.count("delete", module="detail") == 0
    assert store.daily_count(clock.now().date()) == 1
    assert driver.run_directory == engine.run_dir / result["run_id"]


@pytest.mark.asyncio
async def test_preparation_failures_consume_quota_and_pacing_without_open_or_delete(build):
    failure = DriverError("deterministic", "平台拒收 1 张", "/tmp/prepare-failed.png", module="images_11")
    engine, driver, plan, clock, store = build(failures=[failure])
    result = await engine.run_batch(tasks(3), plan)

    assert [item["status"] for item in result["items"]] == ["failed", "dry", "dry"]
    assert [entry["at"] for entry in driver.preparations] == [0, 93, 220]
    assert [entry["counted"] for entry in driver.preparations] == [1, 2, 3]
    assert driver.count("open", IDS[0]) == driver.count("delete", IDS[0]) == 0
    assert driver.count("submit") == 0
    assert waits_for(store, result) == [("item_gap", 93), ("batch_gap", 127)]
    assert store.daily_count(clock.now().date()) == 3
    module = store.get_module(IDS[0], "images_11")
    assert module["status"] == "failed"
    assert module["action"] == "prepare_materials"
    assert module["screenshot_path"] == "/tmp/prepare-failed.png"
    assert store.get_module(IDS[0], "images_34")["status"] == "pending"
    record = store.list_run_items(result["run_id"])[0]
    assert record["counted"] is True
    assert record["attempts"] == 1
    assert record["screenshot_path"] == "/tmp/prepare-failed.png"


@pytest.mark.asyncio
async def test_quota_stops_before_next_preparation_and_wait(build):
    engine, driver, plan, clock, store = build(failures=[DriverError("deterministic", "没传上")])
    plan["pacing"]["daily_limit"] = 1
    result = await engine.run_batch(tasks(3), plan)
    assert result["status"] == "stopped"
    assert [item["status"] for item in result["items"]] == ["failed", "pending"]
    assert len(driver.preparations) == 1
    assert driver.count("open") == 0
    assert clock.waits == []
    assert store.daily_count(clock.now().date()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["timeout", "transient"])
async def test_retry_repeats_preparation_but_counts_link_once(build, kind):
    engine, driver, plan, clock, store = build(failures=[DriverError(kind, "素材中心暂时不可用")], mode="auto")
    result = await engine.run_batch(tasks(2), plan)
    assert [item["status"] for item in result["items"]] == ["done", "done"]
    assert result["items"][0]["attempts"] == 2
    assert [(entry["item_id"], entry["at"], entry["counted"]) for entry in driver.preparations] == [
        (IDS[0], 0, 1), (IDS[0], 20, 1), (IDS[1], 113, 2)]
    assert driver.steps[:3] == [("prepare", IDS[0]), ("prepare", IDS[0]), ("open", IDS[0])]
    # 保存后的只读重开不预传；每链接仍只有一次提交。
    assert driver.count("open", IDS[0]) == 2
    assert driver.count("submit", IDS[0]) == 1
    assert waits_for(store, result) == [("retry_backoff", 20), ("item_gap", 93)]
    assert store.daily_count(clock.now().date()) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["captcha", "slider", "login_expired", "attention"])
async def test_preparation_intervention_stops_batch_before_any_edit(build, kind):
    failure = DriverError(kind, "请人工处理", "/tmp/attention.png", module="images_11")
    engine, driver, plan, clock, store = build(failures=[failure])
    result = await engine.run_batch(tasks(3), plan)
    assert result["status"] == "attention"
    assert result["verification_count"] == (1 if kind in ("captcha", "slider") else 0)
    assert len(result["items"]) == len(driver.preparations) == 1
    assert driver.count("open") == driver.count("delete") == driver.count("submit") == 0
    assert store.get_module(IDS[0], "images_11")["status"] == "pending"
    assert store.daily_count(clock.now().date()) == 1
    assert clock.waits == []


@pytest.mark.asyncio
async def test_failed_edit_open_after_preparation_still_counts_visit(build):
    engine, driver, plan, clock, store = build(faults=[Fault("open", "missing_item", item_id=IDS[0])])
    result = await engine.run_batch(tasks(2), plan)
    assert [item["status"] for item in result["items"]] == ["failed", "dry"]
    assert [entry["at"] for entry in driver.preparations] == [0, 93]
    assert store.daily_count(clock.now().date()) == 2


@pytest.mark.asyncio
async def test_stop_after_preparation_prevents_edit_but_preserves_visit(build):
    engine, driver, plan, clock, store = build()
    prepare = driver.prepare_materials

    async def stop_after_prepare(task, materials):
        await prepare(task, materials)
        engine.stop()

    driver.prepare_materials = stop_after_prepare
    result = await engine.run_batch(tasks(2), plan)
    assert result["status"] == "stopped"
    assert len(driver.preparations) == 1
    assert driver.count("open") == 0
    assert store.daily_count(clock.now().date()) == 1
