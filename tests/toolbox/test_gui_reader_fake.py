"""GUI read models and simulated page summaries, without a display or network."""
import asyncio
import sqlite3
from pathlib import Path

import pytest

from toolbox.engine.plan import default_plan
from toolbox.gui.fake import GuiFakeDriver
from toolbox.gui.reader import GuiReader
from toolbox.models import Precheck, Task
from toolbox.state import StateStore


ITEM = "1234567890123"
OTHER = "9876543210123"


def test_gui_reader_is_readonly_and_sees_committed_changes(tmp_path):
    with StateStore(tmp_path / "state.db") as writer:
        writer.upsert_task(Task(ITEM, tmp_path, "原备注"))
        reader = GuiReader(tmp_path / "state.db")
        try:
            assert reader.snapshot()["tasks"][0].note == "原备注"
            writer.upsert_task(Task(ITEM, tmp_path, "新备注"))
            writer.set_module(ITEM, "images_11", "done", fingerprint="new-content")
            snapshot = reader.snapshot()
            assert snapshot["tasks"][0].note == "新备注"
            assert next(row for row in snapshot["modules"] if row["module"] == "images_11")["status"] == "done"
            with pytest.raises(PermissionError, match="只读"):
                reader.store.add_note(ITEM, "不能写")
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                reader.store.connection.execute("UPDATE tasks SET note='不能写'")
            assert writer.list_tasks()[0].note == "新备注"
        finally:
            reader.close()


def test_gui_reader_latest_is_per_item_and_does_not_rewrite_history(tmp_path):
    with StateStore(tmp_path / "state.db") as writer:
        for item_id in (ITEM, OTHER):
            writer.upsert_task(Task(item_id, tmp_path))
        first = writer.start_run(default_plan())
        writer.record_item(first, ITEM, "failed", reason="早先失败")
        writer.record_item(first, OTHER, "attention", reason="待核查", submission_started=True,
                           expected_modules={"images_11": "expected"})
        second = writer.start_run(default_plan())
        writer.record_item(second, ITEM, "done", reason="最新成功")
        writer.record_item(first, ITEM, "failed", reason="旧运行补记原因")
        reader = GuiReader(tmp_path / "state.db")
        try:
            snapshot = reader.snapshot()
            latest = {row["item_id"]: row for row in snapshot["latest"]}
            assert latest[ITEM]["run_id"] == second
            assert latest[ITEM]["reason"] == "最新成功"
            assert latest[OTHER]["run_id"] == first
            assert OTHER in snapshot["unresolved"]
            assert writer.list_run_items(first)[0]["reason"] == "旧运行补记原因"
        finally:
            reader.close()


def test_gui_reader_detail_limits_events_and_keeps_newest_first(tmp_path):
    with StateStore(tmp_path / "state.db") as writer:
        writer.upsert_task(Task(ITEM, tmp_path))
        writer.upsert_task(Task(OTHER, tmp_path))
        for index in range(70):
            writer.record_event({"item_id": ITEM, "action": "test", "sequence": index})
        writer.record_event({"item_id": OTHER, "action": "other-item"})
        writer.add_note(ITEM, "请核对红色主图")
        writer.add_note(OTHER, "其他备注")
        reader = GuiReader(tmp_path / "state.db")
        try:
            detail = reader.detail(ITEM)
            assert len(detail["events"]) == 60
            assert [event["sequence"] for event in detail["events"]] == list(range(69, 9, -1))
            assert all(event["item_id"] == ITEM for event in detail["events"])
            assert [note["text"] for note in detail["notes"]] == ["请核对红色主图"]
            assert len(writer.list_events()) == 71
        finally:
            reader.close()


def test_gui_reader_runs_are_newest_first_and_bounded(tmp_path):
    with StateStore(tmp_path / "state.db") as writer:
        ids = [writer.start_run(default_plan()) for _ in range(103)]
        reader = GuiReader(tmp_path / "state.db")
        try:
            rows = reader.runs()
            assert len(rows) == 100
            assert [row["run_id"] for row in rows] == list(reversed(ids[3:]))
            assert rows[0]["plan"]["run_mode"] == "confirm"
        finally:
            reader.close()


def test_gui_history_result_uses_run_snapshot_without_current_state_rewrites(tmp_path):
    with StateStore(tmp_path / "state.db") as writer:
        writer.upsert_task(Task(ITEM, tmp_path))
        run_id = writer.start_run(default_plan())
        writer.record_item(run_id, ITEM, "invalid", reason="当时素材不合格")
        writer.finish_run(run_id, status="failed", stopped_reason="")
        writer.set_module(ITEM, "images_11", "done", fingerprint="后来处理完成")
        reader = GuiReader(tmp_path / "state.db")
        try:
            result = reader.run_result(run_id)
            assert result["status"] == "failed"
            assert result["reason"] == ""
            assert result["items"][0]["status"] == "invalid"
            assert result["items"][0]["reason"] == "当时素材不合格"
            assert writer.get_module(ITEM, "images_11")["status"] == "done"
        finally:
            reader.close()


def material(module="images_11", count=3, fingerprint="first"):
    return Precheck(module, "ready", files=[Path("{}.jpg".format(i)) for i in range(1, count + 1)],
                    fingerprint=fingerprint)


def test_gui_fake_commit_preserves_new_count_and_material_names():
    async def scenario():
        driver = GuiFakeDriver()
        check = material()
        await driver.open(ITEM)
        before = await driver.read_current("images_11")
        assert before["count"] == 1 and before["simulated"] is True
        await driver.delete("images_11")
        assert (await driver.read_current("images_11"))["count"] == 0
        await driver.add("images_11", check)
        assert (await driver.read_current("images_11"))["count"] == 3
        assert driver.saved[ITEM]["images_11"] == "旧内容:images_11"
        await driver.submit()
        assert await driver.confirm_saved() == "success"
        await driver.close()
        await driver.open(ITEM)
        current = await driver.read_current("images_11")
        assert current["count"] == 3
        assert current["files"] == ["1.jpg", "2.jpg", "3.jpg"]
        assert await driver.readback("images_11", check)
        assert driver.count("submit", ITEM) == 1
        await driver.close()
    asyncio.run(scenario())


def test_gui_fake_discard_restores_old_summary_even_after_a_previous_save():
    async def scenario():
        driver = GuiFakeDriver()
        saved = material(count=2, fingerprint="saved")
        discarded = material(count=5, fingerprint="discarded")
        await driver.open(ITEM)
        await driver.delete("images_11")
        await driver.add("images_11", saved)
        await driver.submit()
        await driver.confirm_saved()
        await driver.close()
        await driver.open(ITEM)
        await driver.delete("images_11")
        await driver.add("images_11", discarded)
        assert (await driver.read_current("images_11"))["count"] == 5
        await driver.close()
        await driver.open(ITEM)
        summary = await driver.read_current("images_11")
        assert summary["count"] == 2
        assert summary["files"] == ["1.jpg", "2.jpg"]
        assert await driver.readback("images_11", saved)
        assert not await driver.readback("images_11", discarded)
        await driver.close()
    asyncio.run(scenario())


def test_gui_fake_size_chart_is_one_review_not_two_images():
    async def scenario():
        driver = GuiFakeDriver()
        chart = Precheck("size_chart", "ready", files=[Path("尺码表.png"), Path("尺码表.json")],
                         fingerprint="approved")
        await driver.open(ITEM)
        await driver.delete("size_chart")
        await driver.add("size_chart", chart)
        current = await driver.read_current("size_chart")
        assert current["count"] == 1
        assert current["files"] == ["尺码表.png", "尺码表.json"]
        await driver.close()
    asyncio.run(scenario())
