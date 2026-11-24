from unittest.mock import Mock

import pytest

from toolbox.engine.plan import preset_plan
from toolbox.gui.presentation import estimate_run_seconds
from tests.toolbox.test_web_console import ITEM, factory, service_factory, web


@pytest.mark.parametrize("n,driver,quota,effective,item,batch,seconds", [
    (0, "real", None, 0, 0, 0, [0, 0]),
    (1, "real", None, 1, 0, 0, [13, 23]),
    (1, "fake", None, 1, 0, 0, [10, 20]),
    (3, "real", None, 3, 2, 0, [213, 263]),
    (4, "real", None, 4, 2, 1, [343, 423]),
    (7, "fake", None, 7, 4, 2, [670, 820]),
    (8, "real", 4, 4, 2, 1, [343, 423]),
    (4, "real", 0, 0, 0, 0, [0, 0]),
])
def test_estimate_run_seconds(n, driver, quota, effective, item, batch, seconds):
    pacing = dict(items_per_batch=3, gap_seconds=[90, 100], batch_gap_seconds=[120, 140])
    result = estimate_run_seconds(n, pacing, [10, 20], driver, daily_remaining=quota)
    assert result["seconds"] == seconds
    assert (result["effective_count"], result["item_waits"], result["batch_waits"]) == (effective, item, batch)
    assert result["truncated"] is (n > effective)


def test_wait_estimate_keeps_future_batch_boundaries_and_daily_quota(web, monkeypatch):
    from toolbox.engine.plan import default_plan

    _, client = web
    studio = client.studio
    monkeypatch.setattr("toolbox.gui.web_console.time", lambda: 1_800_000_000)
    plan = default_plan()
    plan["pacing"].update(items_per_batch=2, daily_limit=5, gap_seconds=[90, 100], batch_gap_seconds=[120, 140])
    ids = ["12345678900" + str(i) for i in range(5)]
    studio._record(dict(type="run_accepted", driver="fake", total=5, plan=plan, runnable_ids=ids,
                        timing=dict(per_item=[10, 20], samples=4, daily_count=1)))
    studio._record(dict(type="run_started", total=5, item_ids=ids))
    # At item 2 there are three quota-eligible items and two future waits (batch, item).
    studio._record(dict(type="item_start", item_id=ids[1]))
    studio._record(dict(type="wait_start", action="item_gap", total_seconds=5))
    assert studio.runtime()["progress"]["remaining_seconds"] == [245, 305]
    studio._record(dict(type="wait_end", action="item_gap"))
    studio._record(dict(type="item_start", item_id=ids[2]))
    studio._record(dict(type="wait_start", action="batch_gap", total_seconds=7))
    assert studio.runtime()["progress"]["remaining_seconds"] == [117, 147]


@pytest.fixture
def single_item_timing(web, monkeypatch):
    _, client = web
    clock = Mock(return_value=1_800_000_000)
    monkeypatch.setattr("toolbox.gui.web_console.time", clock)

    def emit(kind, **fields):
        client.studio._record(dict(type=kind, driver="real", **fields))

    emit("run_accepted", total=1, plan=preset_plan("只换视频"), runnable_ids=[ITEM],
         timing=dict(per_item=[10, 20], samples=3, daily_count=0))

    def start_item():
        emit("run_started", item_ids=[ITEM], total=1)
        emit("item_start", item_id=ITEM)
        emit("wait_start", action="startup_buffer", total_seconds=3)
        clock.return_value += 3
        emit("wait_end", action="startup_buffer")

    return clock, emit, start_item, client


def test_retry_backoff_counts_down_then_restores_full_item_estimate(single_item_timing):
    clock, emit, start_item, client = single_item_timing
    start_item()
    clock.return_value += 19
    emit("wait_start", action="retry_backoff", total_seconds=20)
    assert client.state()["progress"]["remaining_seconds"] == [30, 40]
    # The engine can report a different tick than wall time (e.g. simulation).
    clock.return_value += 5
    emit("waiting", action="retry_backoff", remaining_seconds=10)
    clock.return_value += 2
    snapshot = client.state()
    assert snapshot["wait_state"]["remaining_seconds"] == 8
    assert snapshot["progress"]["remaining_seconds"] == [18, 28]
    assert snapshot["progress"]["eta_range_ms"] == [(clock.return_value + s) * 1000 for s in (18, 28)]
    clock.return_value += 8
    emit("wait_end", action="retry_backoff")
    clock.return_value += 1
    assert client.state()["progress"]["remaining_seconds"] == [9, 19]


def test_confirmations_freeze_estimate_until_all_waits_close(single_item_timing):
    clock, emit, start_item, client = single_item_timing
    emit("selfcheck_confirmation", request_id="shop")
    clock.return_value += 90
    progress = client.state()["progress"]
    assert progress["remaining_seconds"] == [13, 23]
    assert progress.get("eta_range_ms") is None
    emit("selfcheck_confirmation_closed", request_id="shop")
    start_item()
    clock.return_value += 3
    emit("confirmation", request_id="item")
    clock.return_value += 30
    emit("paused")
    clock.return_value += 30
    emit("resumed")
    clock.return_value += 30
    progress = client.state()["progress"]
    assert progress["remaining_seconds"] == [7, 17]
    assert progress.get("eta_range_ms") is None
    emit("confirmation_closed", request_id="item")
    clock.return_value += 1
    progress = client.state()["progress"]
    assert progress["remaining_seconds"] == [6, 16]
    assert progress["eta_range_ms"] == [(clock.return_value + s) * 1000 for s in (6, 16)]


def test_running_over_estimate_never_returns_a_past_eta(single_item_timing):
    clock, _, start_item, client = single_item_timing
    start_item()
    clock.return_value += 10.1234
    progress = client.state()["progress"]
    assert progress["remaining_seconds"] == [0, 10]
    assert progress["eta_range_ms"][0] >= clock.return_value * 1000
    clock.return_value += 10
    snapshot = client.state()
    assert snapshot["running"] and snapshot["progress"]["overrun"]
    assert snapshot["progress"].get("eta_range_ms") is None


def test_history_uses_real_single_attempts_without_pauses_or_confirmations(tmp_path):
    from datetime import datetime, timedelta
    from toolbox.gui.reader import GuiReader
    from toolbox.models import Task
    from toolbox.state import StateStore

    path = tmp_path / "state.sqlite3"
    chosen = dict(preset_plan("只换主图"), run_mode="auto")
    opened = datetime.now().replace(hour=1, minute=0, second=0, microsecond=0)
    with StateStore(path) as store:
        item = Task("900000000001", tmp_path)
        store.upsert_task(item)
        for driver, mode, duration, paused, counted in [
            ("real", "auto", 90, False, True), ("real", "auto", 100, False, True),
            ("real", "auto", 110, False, True), ("real", "auto", 800, True, True),
            ("real", "confirm", 600, False, True), ("fake", "auto", 2, False, True),
            ("real", "auto", 999, False, False),
        ]:
            run = store.start_run(dict(chosen, run_mode=mode), driver=driver)
            store.record_item(run, item.item_id, "done", counted=counted, attempts=1, opened_at=opened.isoformat(),
                              finished_at=(opened + timedelta(seconds=duration)).isoformat())
            if paused:
                store.record_event(dict(run_id=run, action="paused", type="paused"))
            store.finish_run(run, status="completed")
    reader = GuiReader(path)
    try:
        assert reader.processing_range(chosen) == ((75, 125), 3)
        assert reader.processing_range(dict(chosen, run_mode="confirm")) == ((35, 105), 0)
        assert reader.daily_count() == 6
    finally:
        reader.close()
