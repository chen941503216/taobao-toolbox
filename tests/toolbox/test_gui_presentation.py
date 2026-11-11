"""界面投影不依赖 Tk：保持安全状态和人工操作语义。"""
from pathlib import Path

import pytest

from toolbox.engine.plan import PlanError, default_plan, preset_plan
from toolbox.gui.presentation import (
    attention_rows, confirmation_text, filter_tasks, form_to_plan, plan_to_form,
    precheck_rows, precheck_summary, task_row, validate_attention_action,
)
from toolbox.models import MODULE_ORDER, Precheck, Task

A, B, C = "123456789", "123456790", "123456791"


def task(item_id=A):
    return Task(item_id, Path("素材") / item_id, "春装")


def states(item_id=A, status="no_material", **overrides):
    return [dict(item_id=item_id, module=m, status=overrides.get(m, status), fingerprint="same") for m in MODULE_ORDER]


def checks(**overrides):
    values = {m: Precheck(m, "no_material", ["没有素材"]) for m in MODULE_ORDER}
    for m, status in overrides.items():
        values[m] = Precheck(m, status, ["宽高比不符合"] if status == "invalid" else [], [Path("1.jpg")], "same")
    return values


def test_task_row_includes_all_module_labels_and_historical_result():
    row = task_row(task(), states(images_11="done", video="attention"), {"status": "dry", "reason": "核对通过"})
    assert row["values"] == (A, "春装", "无素材", "完成", "无素材", "待人工", "无素材", "无素材", "无素材", "演练通过（未保存）：核对通过")
    assert row["tag"] == "attention"
    assert row["statuses"]["images_11"] == "done"


def test_filters_do_not_confuse_historical_attention_with_current_resolution():
    tasks = [task(A), task(B), task(C)]
    modules = states(A, "done") + states(B, "pending") + states(C, "no_material", images_11="invalid")
    latest = [{"item_id": A, "status": "attention", "submission_started": True},
              {"item_id": B, "status": "attention", "error_type": "captcha"}]
    assert filter_tasks(tasks, modules, latest, "attention") == [task(B)]
    assert filter_tasks(tasks, modules, latest, "failed") == [task(C)]
    assert filter_tasks(tasks, modules, latest, "unfinished") == [task(B), task(C)]
    assert filter_tasks(tasks, modules, latest, "attention", {A: {}}) == [task(A), task(B)]
    assert filter_tasks(tasks, modules, latest, "all") == tasks
    with pytest.raises(ValueError, match="未知筛选"):
        filter_tasks(tasks, modules, mode="other")


def test_unknown_modules_default_pending_and_unknown_result_is_not_lost():
    row = task_row(task(), [], {"status": "new_status", "reason": "原始原因"})
    assert row["tag"] == "pending"
    assert row["values"][2:9] == ("待办",) * 7
    assert row["values"][-1] == "new_status：原始原因"


@pytest.mark.parametrize("preset", ["只换主图", "只换视频", "只换详情", "只传尺码表", "全部更换"])
def test_plan_form_roundtrip_preserves_every_safe_default(preset):
    plan = preset_plan(preset)
    form = plan_to_form(plan)
    assert form_to_plan(form) == plan
    form["modules"]["video"] = not form["modules"]["video"]
    assert plan == preset_plan(preset)


@pytest.mark.parametrize("field,value,fragment", [
    ("gap_min", "nan", "有限"), ("gap_max", "-3", "非负"),
    ("backoff_seconds", "20,,60", "逗号"), ("backoff_seconds", "inf", "有限"),
    ("max_attempts", "1.5", "整数"), ("daily_limit", "0", "大于等于"),
    ("items_per_batch", True, "整数"), ("stop_after_consecutive_failures", "", "整数"),
])
def test_plan_form_rejects_invalid_inputs_with_chinese_errors(field, value, fragment):
    form = plan_to_form(default_plan())
    form[field] = value
    with pytest.raises(PlanError, match=fragment):
        form_to_plan(form)


def test_auto_needs_explicit_confirmation_at_start_even_when_loaded():
    form = plan_to_form(default_plan())
    form["run_mode"] = "auto"
    assert form_to_plan(form)["run_mode"] == "auto"
    with pytest.raises(PlanError, match="勾选"):
        form_to_plan(form, for_run=True)
    with pytest.raises(PlanError, match="勾选"):
        form_to_plan(form, auto_confirmed="yes", for_run=True)
    assert form_to_plan(form, auto_confirmed=True, for_run=True)["run_mode"] == "auto"
    form["backoff_seconds"] = "20，60"
    assert form_to_plan(form)["retry"]["backoff_seconds"] == [20, 60]


def test_precheck_rows_include_only_enabled_modules_and_name_invalid_reason():
    plan = preset_plan("只换主图")
    result = precheck_rows({A: checks(images_11="invalid")}, plan)
    assert len(result) == 2
    assert result[0]["values"] == (A, "3:4 主图", "无素材", "没有素材")
    assert result[1]["values"] == (A, "1:1 主图", "不合格", "宽高比不符合")
    assert result[1]["files"] == ["1.jpg"]


def test_precheck_summary_distinguishes_done_no_material_invalid_and_attention():
    plan = preset_plan("只换主图")
    data = {A: checks(images_11="ready"), B: checks(images_11="invalid"), C: checks(images_11="ready")}
    modules = states(A, images_11="done") + states(B) + states(C)
    assert precheck_summary(data, plan, modules) == {"total": 3, "runnable": 1, "skipped": 1, "invalid": 1, "attention": 0, "done": 1}
    modules[1]["fingerprint"] = "old"
    assert precheck_summary(data, plan, modules)["runnable"] == 2
    summary = precheck_summary(data, plan, modules, {C: {}})
    assert summary["attention"] == 1 and summary["runnable"] == 1
    assert summary["total"] == summary["runnable"] + summary["skipped"] + summary["invalid"]


def test_precheck_missing_enabled_results_are_invalid_all_disabled_skips():
    plan = default_plan()
    assert precheck_summary({A: {}}, plan)["invalid"] == 1
    assert all(row["status"] == "invalid" for row in precheck_rows({A: {}}, plan))
    for module in plan["modules"].values():
        module["enabled"] = False
    assert precheck_summary({A: {}}, plan)["skipped"] == 1
    assert precheck_rows({A: {}}, plan) == []


def test_confirmation_uses_explicit_counts_and_does_not_invent_fake_count():
    text = confirmation_text({"item_id": A, "modules": [
        {"module": "images_11", "current_summary": {"images": ["a", "b", "c"]},
         "material_count": 2, "material_files": ["1.jpg", "2.jpg"], "verified": True},
        {"module": "images_34", "current_summary": {"value": "旧内容:images_34", "source": "fake"},
         "material_count": 1, "material_files": ["新图.jpg"], "verified": False},
    ]})
    assert "现有 3 张 → 换成 2 张" in text
    assert "数量未知" in text and "1.jpg、2.jpg" in text
    assert "未通过，请跳过" in text
    assert "浏览器里的编辑页" in text and "不会打开浏览器" in text
    assert "不会操作真实店铺" in text


def test_confirmation_size_chart_does_not_call_two_data_files_two_pictures():
    text = confirmation_text({"item_id": A, "modules": [
        {"module": "size_chart", "current_summary": {"value": "old"}, "material_count": 2,
         "material_files": ["尺码表.png", "尺码表.json"], "verified": True}]})
    assert "换成 2 个素材文件" in text
    assert "换成 2 张" not in text


def test_attention_rows_cover_module_hold_unresolved_and_pre_submit():
    modules = states(A, images_11="attention") + states(B) + states(C)
    modules[1].update(reason="平台要求补属性", platform_text="面料不能为空")
    latest = [{"item_id": C, "status": "attention", "error_type": "login_expired", "reason": "登录过期", "platform_text": "请登录"}]
    pending = {B: {"expected_modules": {"video": "old"}, "reason": "上次提交未确认"}}
    rows = attention_rows([task(A), task(B), task(C)], modules, latest, pending)
    assert len(rows) == 3
    assert rows[0]["platform_text"] == "面料不能为空"
    assert rows[0]["modules"] == ["images_11"]
    assert rows[1]["unresolved"] and rows[1]["modules"] == ["video"]
    assert "先核查" in rows[1]["guidance"]
    assert rows[2]["pre_submit"] and "无需登记" in rows[2]["guidance"]
    assert rows[2]["values"] == (C, "链接级检查", "登录过期", "请登录")


@pytest.mark.parametrize("action,kwargs,expected", [
    ("resolve", {"outcome": "saved"}, []),
    ("resolve", {"outcome": "not_saved"}, []),
    ("resolve", {"outcome": "guess"}, ["请选择已保存或未保存"]),
    ("reset", {"modules": ["images_11"]}, []),
    ("reset", {"modules": ["images_11"], "unresolved": True}, ["上次提交结果未确认，请先登记核查结论，不能直接重置"]),
    ("reset", {"modules": []}, ["请至少选择一个要重置的模块"]),
    ("reset", {"modules": ["images_11", "images_11"]}, ["重置模块必须有效且不能重复"]),
])
def test_manual_actions_require_explicit_outcome_or_modules_and_preserve_isolation(action, kwargs, expected):
    assert validate_attention_action(action, A, "已核对上次内容", **kwargs) == expected
    assert validate_attention_action(action, A, "  ", **kwargs)[0].startswith("请填写原因")


def test_manual_action_missing_selection_and_unknown_action_are_errors():
    assert validate_attention_action("anything", "", "原因") == ["请先选择一个链接", "未知人工操作"]
