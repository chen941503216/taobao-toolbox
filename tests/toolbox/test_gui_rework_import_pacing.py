"""阶段 3 返工：导入摘要去重与模拟节奏提醒，不需要 Tk 显示环境。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from toolbox.engine.plan import default_plan
from toolbox.gui.app import ToolboxApp
from toolbox.gui.presentation import (
    PACING_FIELDS, PACING_WARNING, form_to_plan, import_result_text,
    pacing_warnings, plan_to_form,
)
from toolbox.materials.scan import import_tasks, scan_root


def result_dict(scan):
    return {"imported": len(scan.tasks), "unrecognized": scan.unrecognized, "errors": scan.errors}


def test_scan_import_summary_names_each_invalid_directory_once_with_fix(tmp_path):
    for name in ("123456789_外套", "2024新款连衣裙", "12_短编号"):
        (tmp_path / name).mkdir()
    text = import_result_text(result_dict(scan_root(tmp_path)))
    assert text.startswith("已登记 1 个任务；2 个文件夹没识别。")
    assert text.count("2024新款连衣裙") == 1
    assert text.count("12_短编号") == 1
    assert "名称须为" in text and "最少 9 位" in text
    assert "请把文件夹改名为 宝贝ID_备注" in text
    assert str(tmp_path) not in text
    assert len(text.splitlines()) == 3


def test_windows_names_and_missing_reason_are_compact_and_repeated_paths_merge():
    folder = r"C:\很长的素材路径\2024新款连衣裙"
    text = import_result_text({"imported": 2, "unrecognized": [folder, folder]})
    assert text.startswith("已登记 2 个任务；1 个文件夹没识别。")
    assert text.count("2024新款连衣裙") == 1
    assert "C:" not in text
    assert "无法识别" in text and "请把文件夹改名" in text


def test_error_only_directory_reason_still_appears_once_and_is_counted():
    path = "/素材/2024新款"
    reason = "目录 {} 无法识别：名称须为宝贝ID".format(path)
    text = import_result_text({"imported": 0, "errors": [reason, reason]})
    assert "1 个文件夹没识别" in text
    assert text.count("2024新款") == 1
    assert text.count("名称须为宝贝ID") == 1


def test_same_basename_in_different_folders_does_not_merge_distinct_errors():
    paths = ["/目录甲/短名", "/目录乙/短名"]
    text = import_result_text({"imported": 0, "unrecognized": paths, "errors": [
        "目录 {} 无法识别：原因{}".format(path, i) for i, path in enumerate(paths)
    ]})
    assert "2 个文件夹没识别" in text
    assert "短名：原因0" in text and "短名：原因1" in text
    assert len(text.splitlines()) == 3


def test_duplicate_id_directories_keep_reason_without_full_paths(tmp_path):
    for name in ("123456789_甲", "123456789_乙"):
        (tmp_path / name).mkdir()
    text = import_result_text(result_dict(scan_root(tmp_path)))
    assert "已登记 0 个任务；0 个文件夹没识别" in text
    assert "另有 1 项导入问题" in text
    assert text.count("123456789_甲") == text.count("123456789_乙") == 1
    assert "宝贝ID 123456789 重复" in text
    assert "每个宝贝ID只保留一个" in text
    assert str(tmp_path) not in text


def test_spreadsheet_errors_keep_independent_row_numbers_and_short_directory(tmp_path):
    path = tmp_path / "任务.csv"
    path.write_text("宝贝ID,素材目录\n短编号,missing\n123456789,\n123456790,missing\n123456791,missing\n", encoding="utf-8")
    text = import_result_text(result_dict(import_tasks(path)))
    assert "另有 4 项导入问题" in text
    assert all("第 {} 行".format(row) in text for row in (2, 3, 4, 5))
    assert "素材目录不能为空" in text
    assert "missing：第 4 行素材目录不存在" in text
    assert "missing：第 5 行素材目录不存在" in text
    assert "请修正这一行的素材目录" in text
    assert str(tmp_path) not in text


def test_root_failure_and_success_summaries_remain_actionable(tmp_path):
    text = import_result_text(result_dict(scan_root(tmp_path / "不存在")))
    assert "不存在：素材根目录不存在或不是目录" in text
    assert "请重新选择素材根目录" in text
    assert str(tmp_path) not in text
    assert import_result_text({"imported": 3}) == "已登记 3 个任务；0 个文件夹没识别。"


@pytest.mark.parametrize("field", PACING_FIELDS)
def test_each_pacing_bound_warns_below_default_and_clears_at_or_above_default(field):
    form = plan_to_form(default_plan())
    default = float(form[field])
    assert pacing_warnings(form) == {}
    form[field] = str(default - 0.1)
    assert pacing_warnings(form) == {field: PACING_WARNING}
    form[field] = str(default)
    assert pacing_warnings(form) == {}
    form[field] = str(default + 1)
    assert pacing_warnings(form) == {}


@pytest.mark.parametrize("value", ["", "正在输入", "nan", "inf", None])
def test_unfinished_pacing_input_does_not_break_live_warning_refresh(value):
    form = plan_to_form(default_plan())
    form["gap_min"] = value
    assert pacing_warnings(form) == {}


def test_zero_intervals_warn_but_simulation_still_validates_and_defaults_are_unchanged():
    original = default_plan()
    form = plan_to_form(original)
    form.update({key: "0" for key in PACING_FIELDS})
    assert set(pacing_warnings(form)) == set(PACING_FIELDS)
    result = form_to_plan(form, for_run=True)
    assert result["pacing"]["gap_seconds"] == [0, 0]
    assert result["pacing"]["batch_gap_seconds"] == [0, 0]
    assert default_plan() == original
    assert original["pacing"]["gap_seconds"] == [90, 150]
    assert original["pacing"]["batch_gap_seconds"] == [120, 180]


def test_pacing_controller_shows_only_reduced_input_warning_then_hides_it():
    app = ToolboxApp.__new__(ToolboxApp)
    form = plan_to_form(default_plan())
    app.form_vars = {key: SimpleNamespace(get=lambda key=key: form[key]) for key in PACING_FIELDS}
    app.pacing_warning_labels = {key: Mock() for key in PACING_FIELDS}
    form["batch_gap_max"] = "0"
    app._refresh_pacing_warnings()
    warning = app.pacing_warning_labels["batch_gap_max"]
    warning.configure.assert_called_once_with(text=PACING_WARNING)
    warning.grid.assert_called_once_with()
    for key in PACING_FIELDS[:-1]:
        app.pacing_warning_labels[key].grid_remove.assert_called_once_with()
        app.pacing_warning_labels[key].grid.assert_not_called()
    form["batch_gap_max"] = "180"
    app._refresh_pacing_warnings()
    warning.grid_remove.assert_called_once_with()


def test_import_controller_uses_one_readable_result_and_invalidates_precheck(monkeypatch):
    import toolbox.gui.app as app_module
    set_text = Mock()
    monkeypatch.setattr(app_module, "set_text", set_text)
    app = ToolboxApp.__new__(ToolboxApp)
    app.import_log = object()
    app._invalidate = Mock()
    app.refresh = Mock()
    app._imported({"imported": 2, "unrecognized": ["/素材/旧名字"],
                   "errors": ["目录 /素材/旧名字 无法识别：名称须为宝贝ID"]})
    output = set_text.call_args.args[1]
    assert output.count("旧名字") == 1
    assert "/素材/" not in output and "请把文件夹改名" in output
    app._invalidate.assert_called_once_with()
    app.refresh.assert_called_once_with()
