import asyncio

from PIL import Image

from toolbox.engine import Engine, FakeDriver
from toolbox.engine.plan import preset_plan
from toolbox.models import Task
from toolbox.state import StateStore


def test_completed_with_missing_enabled_material_has_clear_reason(tmp_path):
    directory = tmp_path / "1234567890123"
    (directory / "主图1x1").mkdir(parents=True)
    Image.new("RGB", (100, 100), "red").save(directory / "主图1x1" / "1.jpg")
    plan = preset_plan("只换主图")
    plan["run_mode"] = "auto"
    driver = FakeDriver()
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = Engine(driver, store, lock_path=tmp_path / "run.lock", run_dir=tmp_path / "runs")
        first = asyncio.run(engine.run_batch([Task(directory.name, directory)], plan))
        assert first["items"][0]["status"] == "done"
        opened_after_save_and_readback = driver.count("open")
        again = asyncio.run(engine.run_batch(plan=plan))
        assert "均已完成" in again["items"][0]["reason"]
        assert "无素材" in again["items"][0]["reason"]
        assert driver.count("open") == opened_after_save_and_readback
        assert driver.count("submit") == 1
        assert store.get_module(directory.name, "images_11")["status"] == "done"
        assert store.get_module(directory.name, "images_34")["status"] == "no_material"
