from datetime import datetime, timedelta

import pytest

from toolbox.cli import main
from toolbox.engine import Engine, FakeDriver
from toolbox.engine.plan import default_plan
from toolbox.engine.runner import _Stopped
from toolbox.models import Task
from toolbox.state import StateStore


class Clock:
    def __init__(self):
        self.current = datetime(2026, 11, 11, 9)
        self.elapsed = 0

    def now(self):
        return self.current

    async def sleep(self, seconds):
        self.elapsed += seconds
        self.current += timedelta(seconds=seconds)


@pytest.mark.asyncio
async def test_countdown_ticks_stay_in_callback_and_log_only_boundaries(tmp_path):
    time = Clock()
    callbacks = []
    with StateStore(tmp_path / "state.sqlite3") as store:
        run_id = store.start_run(default_plan())
        engine = Engine(FakeDriver(), store, clock=time.now, sleep=time.sleep,
                        event_callback=callbacks.append)
        await engine._wait(120, run_id, "item_gap")
        persisted = store.list_events(run_id)
        assert [event["type"] for event in persisted] == ["wait_start", "wait_end"]
        assert persisted[0]["total_seconds"] == 120
        assert persisted[0]["reason"] == "item_gap"
        assert persisted[1]["result"] == "completed"
        ticks = [event for event in callbacks if event["type"] == "waiting"]
        assert len(ticks) == 120
        assert ticks[0]["remaining_seconds"] == 120
        assert ticks[-1]["remaining_seconds"] == 1
        assert time.elapsed == 120


@pytest.mark.asyncio
async def test_ten_minute_pause_logs_one_pause_and_one_resume(tmp_path):
    time = Clock()
    callbacks = []
    with StateStore(tmp_path / "state.sqlite3") as store:
        run_id = store.start_run(default_plan())

        async def sleep(seconds):
            await time.sleep(seconds)
            if time.elapsed >= 600:
                engine.resume()

        engine = Engine(FakeDriver(), store, clock=time.now, sleep=sleep,
                        event_callback=callbacks.append)
        engine.pause()
        await engine._safe_point(run_id)
        assert [event["type"] for event in store.list_events(run_id)] == ["paused", "resumed"]
        ticks = [event for event in callbacks if event["type"] == "waiting"]
        assert 599 <= len(ticks) <= 601
        assert 600 <= time.elapsed < 600.2


@pytest.mark.asyncio
async def test_stopped_countdown_still_logs_wait_end(tmp_path):
    time = Clock()
    with StateStore(tmp_path / "state.sqlite3") as store:
        run_id = store.start_run(default_plan())

        def callback(event):
            if event["type"] == "waiting":
                engine.stop()

        engine = Engine(FakeDriver(), store, clock=time.now, sleep=time.sleep,
                        event_callback=callback)
        with pytest.raises(_Stopped):
            await engine._wait(120, run_id, "item_gap")
        events = store.list_events(run_id)
        assert [event["type"] for event in events] == ["wait_start", "wait_end"]
        assert events[-1]["result"] == "stopped"
        assert events[-1]["remaining_seconds"] > 0


@pytest.mark.asyncio
async def test_broken_wait_callback_cannot_indirectly_flood_event_log(tmp_path):
    time = Clock()
    calls = []

    def broken_callback(event):
        calls.append(event)
        raise RuntimeError("界面队列已关闭")

    with StateStore(tmp_path / "state.sqlite3") as store:
        run_id = store.start_run(default_plan())
        engine = Engine(FakeDriver(), store, clock=time.now, sleep=time.sleep,
                        event_callback=broken_callback)
        await engine._wait(120, run_id, "item_gap")
        events = store.list_events(run_id)
        assert [event["type"] for event in events] == ["wait_start", "callback_error", "wait_end"]
        assert len(calls) == 122
        assert time.elapsed == 120


@pytest.mark.parametrize("outcome,status", [("saved", "done"), ("not_saved", "pending")])
def test_cli_resolve_records_manual_result_then_reset_forces_pending(tmp_path, outcome, status):
    item_id = "1234567890123"
    db = tmp_path / "state.sqlite3"
    expected = "a" * 64
    with StateStore(db) as store:
        store.upsert_task(Task(item_id, tmp_path))
        run_id = store.start_run(default_plan())
        store.record_item(run_id, item_id, "attention", submission_started=True,
                          submission_resolved=False,
                          expected_modules=[{"module": "images_11", "fingerprint": expected}])
        store.set_module(item_id, "images_11", "attention", fingerprint=expected)
    common = ["--db", str(db)]
    assert main(common + ["resolve", item_id, outcome, "--reason", "人工核对完成"]) == 0
    with StateStore(db, readonly=True) as store:
        assert store.get_module(item_id, "images_11")["status"] == status
        assert store.get_module(item_id, "images_11")["fingerprint"] == expected
        assert any(event.get("action") == "resolve" or event.get("type") == "resolve"
                   for event in store.list_events())
    assert main(common + ["reset", item_id, "--modules", "images_11", "--reason", "需要重新更换"]) == 0
    with StateStore(db, readonly=True) as store:
        assert store.get_module(item_id, "images_11")["status"] == "pending"


def test_cli_reset_cannot_bypass_unresolved_submission_or_blank_reason(tmp_path, capsys):
    item_id = "1234567890123"
    db = tmp_path / "state.sqlite3"
    with StateStore(db) as store:
        store.upsert_task(Task(item_id, tmp_path))
        run_id = store.start_run(default_plan())
        store.record_item(run_id, item_id, "attention", submission_started=True,
                          submission_resolved=False,
                          expected_modules=[{"module": "images_11", "fingerprint": "b" * 64}])
    common = ["--db", str(db)]
    assert main(common + ["reset", item_id, "--modules", "images_11", "--reason", "重跑"]) == 2
    assert "resolve" in capsys.readouterr().err
    assert main(common + ["resolve", item_id, "not_saved", "--reason", "  "]) == 2
    assert main(common + ["reset", item_id, "--modules", "images_11", "--reason", "  "]) == 2


def test_cli_min_item_id_digits_is_shared_by_scan_import_and_manual(tmp_path):
    root = tmp_path / "素材"
    folder = root / "123_测试"
    folder.mkdir(parents=True)
    db = tmp_path / "state.sqlite3"
    common = ["--db", str(db)]
    assert main(common + ["add", "123", str(folder)]) == 2
    assert main(common + ["scan", str(root)]) == 1
    table = tmp_path / "任务.csv"
    table.write_text("宝贝ID,素材目录\n123,素材/123_测试\n", encoding="utf-8")
    assert main(common + ["import", str(table)]) == 1
    configured = common + ["--min-item-id-digits", "3"]
    assert main(configured + ["scan", str(root)]) == 0
    assert main(configured + ["import", str(table)]) == 0
    assert main(configured + ["add", "456", str(folder)]) == 0
    assert main(configured + ["precheck"]) == 0
