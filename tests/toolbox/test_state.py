import sqlite3
import threading

import pytest

from toolbox.engine.plan import default_plan
from toolbox.models import Task
from toolbox.state import StateStore


def test_reopen_preserves_tasks_modules_events_notes(tmp_path):
    path = tmp_path / "state.sqlite3"
    with StateStore(path) as store:
        store.upsert_task(Task("123456789", tmp_path / "素材", "备注"))
        store.set_module("123456789", "images_11", "done", reason="已回读", fingerprint="a" * 64)
        store.record_event({"item_id": "123456789", "module": "images_11", "action": "readback", "result": {"ok": True}})
        store.add_note("123456789", "请人工检查")
    with StateStore(path) as store:
        assert store.list_tasks()[0].note == "备注"
        assert store.get_module("123456789", "images_11")["status"] == "done"
        assert store.get_module("123456789", "images_11")["fingerprint"] == "a" * 64
        assert store.get_module("123456789", "video")["status"] == "pending"
        assert store.list_events()[0]["result"] == {"ok": True}
        assert store.list_notes("123456789")[0]["text"] == "请人工检查"


def test_task_material_path_survives_working_directory_change(tmp_path, monkeypatch):
    folder = tmp_path / "素材"
    folder.mkdir()
    path = tmp_path / "state.db"
    monkeypatch.chdir(tmp_path)
    with StateStore(path) as store:
        store.upsert_task(Task("123456789", "素材"))
    monkeypatch.chdir(tmp_path.parent)
    with StateStore(path) as store:
        assert store.list_tasks()[0].material_dir == folder.resolve()
        assert store.list_tasks()[0].material_dir.is_dir()


def test_fingerprint_change_resets_only_that_module(tmp_path):
    with StateStore(tmp_path / "state.db") as store:
        store.upsert_task(Task("123456789", tmp_path))
        for module in ("images_11", "video"):
            store.set_module("123456789", module, "done", fingerprint="old")
        assert not store.sync_fingerprint("123456789", "images_11", "old")
        assert store.get_module("123456789", "images_11")["status"] == "done"
        assert store.sync_fingerprint("123456789", "images_11", "new")
        assert store.get_module("123456789", "images_11")["status"] == "pending"
        assert store.get_module("123456789", "video")["status"] == "done"


def test_run_snapshots_are_immune_to_later_state_and_plan_changes(tmp_path):
    with StateStore(tmp_path / "state.db") as store:
        store.upsert_task(Task("123456789", tmp_path))
        plan = default_plan()
        run_id = store.start_run(plan, started_at="2026-11-11T10:00:00+08:00")
        plan["run_mode"] = "auto"
        store.record_item(run_id, "123456789", "running", started_at="2026-11-11T10:00:00+08:00")
        store.set_module("123456789", "video", "done", run_id=run_id, fingerprint="a" * 64, baseline_path="before.json")
        store.record_item(run_id, "123456789", "done", attempts=2)
        store.finish_run(run_id, finished_at="2026-11-11T10:01:00+08:00", elapsed_seconds=60)
        store.sync_fingerprint("123456789", "video", "b" * 64)
        assert store.get_run(run_id)["plan"]["run_mode"] == "confirm"
        assert store.get_run(run_id)["elapsed_seconds"] == 60
        snapshots = {row["module"]: row for row in store.list_run_modules(run_id)}
        assert snapshots["video"]["status"] == "done"
        assert snapshots["video"]["fingerprint"] == "a" * 64
        assert snapshots["video"]["baseline_path"] == "before.json"
        assert store.get_module("123456789", "video")["status"] == "pending"


def test_daily_limit_counts_items_once_per_run_and_across_runs(tmp_path):
    with StateStore(tmp_path / "state.db") as store:
        store.upsert_task(Task("123456789", tmp_path))
        first = store.start_run(default_plan())
        store.record_item(first, "123456789", "running", started_at="2026-11-11T23:59:00+08:00", counted=True, opened_at="2026-11-11T23:59:00+08:00")
        store.record_item(first, "123456789", "done", started_at="2026-11-12T00:01:00+08:00", attempts=3)
        second = store.start_run(default_plan())
        store.record_item(second, "123456789", "running", started_at="2026-11-11T23:59:30+08:00", counted=True, opened_at="2026-11-11T23:59:30+08:00")
        third = store.start_run(default_plan())
        store.record_item(third, "123456789", "skipped", started_at="2026-11-11T23:59:59+08:00", counted=False)
        assert store.daily_count("2026-11-11") == 2
        assert store.daily_count("2026-11-12") == 0


def test_evidence_paths_remain_openable_after_state_and_event_roundtrip(tmp_path):
    path = tmp_path / "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ.json"
    path.write_text("证据", encoding="utf-8")
    with StateStore(tmp_path / "state.db") as store:
        store.upsert_task(Task("123456789", tmp_path))
        store.set_module("123456789", "video", "failed", baseline_path=path, screenshot_path=str(path))
        store.record_event({"action": "baseline", "baseline_path": str(path), "screenshot_path": str(path), "report_path": str(path)})
        state = store.get_module("123456789", "video")
        event = store.list_events()[0]
        for record, keys in ((state, ("baseline_path", "screenshot_path")),
                             (event, ("baseline_path", "screenshot_path", "report_path"))):
            for key in keys:
                assert record[key] == str(path)
                assert type(path)(record[key]).read_text(encoding="utf-8") == "证据"


def test_event_log_is_append_only_and_sensitive_values_are_removed(tmp_path):
    with StateStore(tmp_path / "state.db") as store:
        store.record_event({"action": "error", "reason": "cookie=private token=secret",
                            "payload": {"rows": [["原始尺码数据"]]}, "headers": ["胸围"],
                            "cookie": {"sid": "private"}, "fingerprint": "a" * 64,
                            "nested": {"session": {"sid": "private-sid"}, "credential": "private-cred",
                                       "pwd": "private-password", "signature": "private-sig"}})
        event = store.list_events()[0]
        assert "private" not in repr(event)
        assert "secret" not in repr(event)
        assert "原始尺码数据" not in repr(event)
        assert event["fingerprint"] == "a" * 64
        with pytest.raises(sqlite3.IntegrityError, match="只允许追加"):
            store.connection.execute("DELETE FROM events")
        with pytest.raises(sqlite3.IntegrityError, match="只允许追加"):
            store.connection.execute("UPDATE events SET action='changed'")


def test_expected_modules_fingerprints_survive_recovery_record(tmp_path):
    with StateStore(tmp_path / "state.db") as store:
        store.upsert_task(Task("123456789", tmp_path))
        run_id = store.start_run(default_plan())
        expected = {"images_11": "abcdef0123456789" * 4}
        store.record_item(run_id, "123456789", "running", expected_modules=expected, submission_started=True)
        assert store.list_run_items(run_id)[0]["expected_modules"] == expected


def test_readonly_connection_rejects_writes_and_thread_sharing(tmp_path):
    path = tmp_path / "state.db"
    with StateStore(path) as store:
        store.upsert_task(Task("123456789", tmp_path))
        errors = []
        def other_thread():
            try:
                store.list_tasks()
            except sqlite3.ProgrammingError as exc:
                errors.append(str(exc))
        thread = threading.Thread(target=other_thread)
        thread.start()
        thread.join()
        assert errors
    with StateStore(path, readonly=True) as reader:
        assert reader.list_tasks()[0].item_id == "123456789"
        with pytest.raises(PermissionError, match="只读"):
            reader.set_module("123456789", "video", "done")
        with pytest.raises(sqlite3.OperationalError):
            reader.connection.execute("UPDATE tasks SET note='bad'")


def test_invalid_state_and_ids_do_not_silently_enter_store(tmp_path):
    with StateStore(tmp_path / "state.db") as store:
        with pytest.raises(ValueError, match="纯数字"):
            store.upsert_task(Task("商品", tmp_path))
        store.upsert_task(Task("123456789", tmp_path))
        with pytest.raises(ValueError, match="未知模块状态"):
            store.set_module("123456789", "video", "success")
        with pytest.raises(ValueError, match="未知模块"):
            store.set_module("123456789", "price", "done")
