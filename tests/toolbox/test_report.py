import json

import pytest
from openpyxl import load_workbook

from toolbox.engine.plan import default_plan, preset_plan
from toolbox.models import Task
from toolbox.report import export_report, report_data, save_baseline
from toolbox.state import StateStore


def test_report_uses_history_and_never_injects_formulas(tmp_path):
    with StateStore(tmp_path / "state.db") as store:
        store.upsert_task(Task("123456789012345678", tmp_path))
        plan = default_plan()
        plan["name"] = "=HYPERLINK(\"example\")"
        run_id = store.start_run(plan)
        item_id = "123456789012345678"
        store.record_item(run_id, item_id, "attention")
        store.set_module(item_id, "video", "attention", run_id=run_id,
                         reason="=1+1", platform_text="请补填属性\x00", screenshot_path="shots/problem.png",
                         baseline_path="before.json", error_type="required_fields", attempt=1)
        store.set_module(item_id, "images_11", "done", run_id=run_id)
        store.finish_run(run_id, elapsed_seconds=2.5, verification_count=1)
        store.set_module(item_id, "video", "done")
        data = report_data(store, run_id)
        assert data["item_counts"]["待人工"] == 1
        assert data["failures"][0]["reason"] == "=1+1"
        target = export_report(store, run_id, tmp_path / "报告.xlsx")
    book = load_workbook(target, data_only=False)
    assert book.sheetnames == ["汇总", "明细", "失败"]
    failed = book["失败"]
    assert failed["A2"].value == item_id
    assert failed["D2"].value == "=1+1"
    assert failed["D2"].data_type == "s"
    assert failed["G2"].value == "请补填属性"
    assert failed["H2"].value == "shots/problem.png"
    assert failed["I2"].value == "before.json"
    assert book["汇总"]["B3"].data_type == "s"
    summary = dict(book["汇总"].values)
    assert summary["耗时（秒）"] == 2.5
    assert summary["出现验证次数"] == 1
    book.close()


def test_baseline_keeps_size_values_outside_logs_and_removes_credentials(tmp_path):
    image_url = "https://cdn.example/" + "a" * 64 + ".jpg?width=800"
    path = save_baseline(tmp_path, "run-test", "123456789", "size_chart",
                         {"rows": [["S", "88"]], "screenshot_path": "old.png", "cookie": "secret",
                          "image_url": image_url, "private_url": "https://name:password@cdn.example/a.jpg?token=secret&width=800"})
    value = json.loads(path.read_text(encoding="utf-8"))
    assert path == tmp_path / "run-test/baselines/123456789/size_chart-1.json"
    assert value["schema_version"] == 1
    assert value["data"]["rows"] == [["S", "88"]]
    assert value["data"]["cookie"] == "***"
    assert value["data"]["image_url"] == image_url
    assert "secret" not in value["data"]["private_url"]
    assert "password" not in value["data"]["private_url"]
    assert "width=800" in value["data"]["private_url"]
    with pytest.raises(FileExistsError):
        save_baseline(tmp_path, "run-test", "123456789", "size_chart", {"rows": []})
    assert json.loads(path.read_text(encoding="utf-8"))["data"]["rows"] == [["S", "88"]]


def test_baseline_rejects_path_traversal(tmp_path):
    with pytest.raises(ValueError):
        save_baseline(tmp_path, "../outside", "123456789", "video", {})
    with pytest.raises(ValueError):
        save_baseline(tmp_path, "run-test", "../../x", "video", {})


def test_missing_run_report_does_not_create_file(tmp_path):
    with StateStore(tmp_path / "state.db") as store:
        with pytest.raises(ValueError, match="找不到"):
            export_report(store, "missing", tmp_path / "report.xlsx")
    assert not (tmp_path / "report.xlsx").exists()


def test_item_failure_before_modules_is_in_report(tmp_path):
    with StateStore(tmp_path / "state.db") as store:
        store.upsert_task(Task("123456789", tmp_path))
        run_id = store.start_run(default_plan())
        store.record_item(run_id, "123456789", "attention", reason="登录已过期，请人工登录", action="check_page")
        report = report_data(store, run_id)
        assert len(report["failures"]) == 1
        assert report["failures"][0]["module"] == ""
        target = export_report(store, run_id, tmp_path / "report.xlsx")
    book = load_workbook(target)
    assert book["失败"]["B2"].value == "链接级检查"
    assert book["失败"]["D2"].value == "登录已过期，请人工登录"
    book.close()


def test_report_excludes_disabled_modules_old_failures(tmp_path):
    with StateStore(tmp_path / "state.db") as store:
        store.upsert_task(Task("123456789", tmp_path))
        store.set_module("123456789", "images_11", "failed", reason="上次主图失败")
        run_id = store.start_run(preset_plan("只换视频"))
        store.record_item(run_id, "123456789", "done")
        store.set_module("123456789", "video", "done", run_id=run_id)
        report = report_data(store, run_id)
        assert report["failures"] == []
        assert [row["module"] for row in report["details"]] == ["video"]
        assert report["module_counts"] == {"成功": 1}
        assert store.get_module("123456789", "images_11")["status"] == "failed"
