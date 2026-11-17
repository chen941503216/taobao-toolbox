import json

import pytest

from toolbox.engine.plan import PlanError, checked_plan, default_plan, load_plan, save_plan, validate_plan
from toolbox.gui.presentation import confirmation_text, form_to_plan, plan_to_form


def test_legacy_plan_normalizes_without_mutation(tmp_path):
    legacy = default_plan()
    legacy.pop("smart_discount", None)
    assert validate_plan(legacy) == []
    assert checked_plan(legacy)["smart_discount"] == "decline"
    assert "smart_discount" not in legacy
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert load_plan(path)["smart_discount"] == "decline"
    save_plan(path, legacy)
    assert json.loads(path.read_text(encoding="utf-8"))["smart_discount"] == "decline"


@pytest.mark.parametrize("choice", ["decline", "enable"])
def test_discount_roundtrips_file_and_form(tmp_path, choice):
    assert default_plan()["smart_discount"] == "decline"
    plan = default_plan()
    plan["smart_discount"] = choice
    assert load_plan(save_plan(tmp_path / "plan.json", plan)) == plan
    assert form_to_plan(plan_to_form(plan)) == plan


@pytest.mark.parametrize("value", [None, True, "", "enabled", 1, []])
def test_invalid_discount_is_rejected(value):
    plan = default_plan()
    plan["smart_discount"] = value
    with pytest.raises(PlanError, match="智能优惠"):
        checked_plan(plan)


def test_legacy_exception_does_not_relax_other_keys():
    plan = default_plan()
    plan.pop("smart_discount", None)
    del plan["retry"]
    plan["smart_discont"] = "enable"
    errors = validate_plan(plan)
    assert any("缺少字段：retry" in error for error in errors)
    assert any("未知字段：smart_discont" in error for error in errors)


@pytest.mark.parametrize("choice,label", [("decline", "放弃机会（默认）"), ("enable", "开启（需本人同意平台协议）")])
def test_confirmation_shows_discount_choice(choice, label):
    assert "店铺智能优惠：" + label in confirmation_text({"smart_discount": choice})


def test_enable_confirmation_requires_personal_platform_consent():
    text = confirmation_text({"driver": "real", "smart_discount": "enable"})
    assert "需本人在千牛查看并同意平台活动协议" in text
    assert "软件只核验已选状态" in text
