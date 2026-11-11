"""第二轮审核 2、3：只对实际开页的链接计节奏，额度判断先于等待。"""
from datetime import datetime, timedelta

import pytest

from toolbox.engine import Engine, FakeDriver, Fault
from toolbox.engine.plan import default_plan
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


IDS = [str(1000000000001 + index) for index in range(7)]


class Clock:
    def __init__(self):
        self.start = datetime(2026, 11, 11, 9)
        self.current = self.start
        self.waits = []

    def now(self):
        return self.current

    def elapsed(self):
        return (self.current - self.start).total_seconds()

    async def sleep(self, seconds):
        self.waits.append(seconds)
        self.current += timedelta(seconds=seconds)


class TimedDriver(FakeDriver):
    def __init__(self, clock, faults=None):
        super().__init__(faults=faults)
        self.clock = clock
        self.opened = []

    async def open(self, item_id):
        await super().open(item_id)
        self.opened.append((item_id, self.clock.elapsed()))


def fingerprint(item_id):
    return "new-" + item_id


@pytest.fixture
def build(tmp_path):
    with StateStore(tmp_path / "state.sqlite3") as store:
        def factory(statuses=None, faults=None):
            statuses = statuses or {}
            clock = Clock()
            driver = TimedDriver(clock, faults=faults)
            plan = default_plan()
            plan["run_mode"] = "auto"
            for module in MODULE_ORDER:
                plan["modules"][module]["enabled"] = module == "images_11"
            plan["pacing"].update(gap_seconds=[93, 93], batch_gap_seconds=[127, 127],
                                  items_per_batch=2, stop_after_consecutive_failures=10)

            def precheck(task):
                return {module: Precheck(module, statuses.get(task.item_id, "ready"),
                                         fingerprint=fingerprint(task.item_id), reasons=["测试素材状态"])
                        for module in MODULE_ORDER}

            engine = Engine(driver, store, prechecker=precheck, clock=clock.now,
                            sleep=clock.sleep, random_uniform=lambda low, high: low,
                            lock_path=tmp_path / "run.lock", run_dir=tmp_path / "runs")
            return engine, driver, plan, clock, store
        yield factory


def tasks(ids):
    return [Task(item_id, "unused") for item_id in ids]


def waits_for(store, run_id):
    return [(event["action"], event["total_seconds"])
            for event in store.list_events(run_id) if event["type"] == "wait_start"]


@pytest.mark.asyncio
@pytest.mark.parametrize("skip_kind", ["invalid", "no_material", "done", "attention"])
async def test_round2_unopened_items_do_not_wait_or_count_toward_batch(build, skip_kind):
    skipped_ids = IDS[::2]
    opened_ids = IDS[1::2]
    statuses = {item_id: skip_kind for item_id in skipped_ids} if skip_kind in ("invalid", "no_material") else {}
    engine, driver, plan, clock, store = build(statuses=statuses)
    if skip_kind in ("done", "attention"):
        for task in tasks(skipped_ids):
            store.upsert_task(task)
            store.set_module(task.item_id, "images_11", skip_kind,
                             fingerprint=fingerprint(task.item_id), reason="历史状态")

    result = await engine.run_batch(tasks(IDS), plan)

    assert len(result["items"]) == len(IDS)
    assert all(driver.count("open", item_id) == 0 for item_id in skipped_ids)
    assert [driver.count("submit", item_id) for item_id in opened_ids] == [1, 1, 1]
    assert driver.opened == [(opened_ids[0], 0), (opened_ids[0], 0),
                             (opened_ids[1], 93), (opened_ids[1], 93),
                             (opened_ids[2], 220), (opened_ids[2], 220)]
    assert sum(clock.waits) == 220
    assert waits_for(store, result["run_id"]) == [("item_gap", 93), ("batch_gap", 127)]
    records = {row["item_id"]: row for row in store.list_run_items(result["run_id"])}
    for item_id, seconds in zip(skipped_ids, [0, 0, 93, 220]):
        assert records[item_id]["counted"] is False
        assert records[item_id]["finished_at"] == (clock.start + timedelta(seconds=seconds)).isoformat()


@pytest.mark.asyncio
async def test_round2_retry_and_readback_do_not_consume_extra_batch_slots(build):
    first, missing, second, third = IDS[:4]
    engine, driver, plan, clock, store = build(
        statuses={missing: "no_material"}, faults=[Fault("delete", "timeout", item_id=first)])

    result = await engine.run_batch(tasks(IDS[:4]), plan)

    assert [item["status"] for item in result["items"]] == ["done", "skipped", "done", "done"]
    assert driver.opened == [(first, 0), (first, 20), (first, 20),
                             (second, 113), (second, 113), (third, 240), (third, 240)]
    assert driver.count("submit", first) == 1
    assert sum(clock.waits) == 20 + 93 + 127
    assert waits_for(store, result["run_id"]) == [("retry_backoff", 20), ("item_gap", 93), ("batch_gap", 127)]
    assert store.daily_count(clock.now().date()) == 3


@pytest.mark.asyncio
async def test_round2_failed_open_does_not_create_a_gap(build):
    first, second = IDS[:2]
    engine, driver, plan, clock, store = build(faults=[Fault("open", "missing_item", item_id=first)])

    result = await engine.run_batch(tasks(IDS[:2]), plan)

    assert [item["status"] for item in result["items"]] == ["failed", "done"]
    assert driver.opened == [(second, 0), (second, 0)]
    assert sum(clock.waits) == 0
    assert waits_for(store, result["run_id"]) == []
    assert store.daily_count(clock.now().date()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["open_failed", "material_changed_while_waiting"])
async def test_round2_unopened_failure_does_not_repeat_the_previous_gap(build, failure):
    first, second, third = IDS[:3]
    statuses = {second: "ready"}
    faults = [Fault("open", "missing_item", item_id=second)] if failure == "open_failed" else []
    engine, driver, plan, clock, store = build(statuses=statuses, faults=faults)
    if failure == "material_changed_while_waiting":
        def replace_material(event):
            if event["type"] == "waiting":
                statuses[second] = "invalid"
        engine.event_callback = replace_material

    result = await engine.run_batch(tasks(IDS[:3]), plan)

    assert [item["status"] for item in result["items"]] == ["done", "failed", "done"]
    assert driver.opened == [(first, 0), (first, 0), (third, 93), (third, 93)]
    if failure == "material_changed_while_waiting":
        assert driver.count("open", second) == 0
    assert driver.count("delete", second) == driver.count("submit", second) == 0
    assert sum(clock.waits) == 93
    assert waits_for(store, result["run_id"]) == [("item_gap", 93)]
    assert store.daily_count(clock.now().date()) == 2


@pytest.mark.asyncio
async def test_round2_opened_but_failed_item_keeps_full_pacing_gap(build):
    first, second = IDS[:2]
    engine, driver, plan, clock, store = build(faults=[Fault("add", "add_failed", item_id=first)])
    plan["pacing"]["items_per_batch"] = 1

    result = await engine.run_batch(tasks(IDS[:2]), plan)

    assert [item["status"] for item in result["items"]] == ["failed", "done"]
    assert driver.opened == [(first, 0), (second, 127), (second, 127)]
    assert driver.count("submit", first) == 0
    assert driver.saved[first]["images_11"] == "旧内容:images_11"
    assert sum(clock.waits) == 127
    assert waits_for(store, result["run_id"]) == [("batch_gap", 127)]
    assert store.daily_count(clock.now().date()) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("items_per_batch", [1, 5])
async def test_round2_daily_limit_stops_before_item_or_batch_wait(build, items_per_batch):
    first, second, third = IDS[:3]
    engine, driver, plan, clock, store = build()
    plan["pacing"].update(daily_limit=1, items_per_batch=items_per_batch)

    result = await engine.run_batch(tasks(IDS[:3]), plan)

    assert result["status"] == "stopped"
    assert [(item["item_id"], item["status"]) for item in result["items"]] == [(first, "done"), (second, "pending")]
    assert result["items"][1]["reason"] == "已达到每日链接上限"
    assert driver.count("open", second) == driver.count("open", third) == 0
    assert driver.count("submit", first) == 1
    assert store.daily_count(clock.now().date()) == 1
    assert sum(clock.waits) == 0
    assert waits_for(store, result["run_id"]) == []
