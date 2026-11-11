import json

import pytest

from toolbox.engine.plan import PlanError, default_plan, load_plan, preset_plan, save_plan, validate_plan
from toolbox.models import MODULE_ORDER


def test_default_plan_and_presets_are_independent():
    plan = default_plan()
    assert plan["run_mode"] == "confirm"
    assert not validate_plan(plan)
    assert plan["pacing"]["gap_seconds"] == [90, 150]
    assert plan["pacing"]["batch_gap_seconds"] == [120, 180]
    for name in ("只换主图", "只换视频", "只换详情", "只传尺码表", "全部更换"):
        assert not validate_plan(preset_plan(name))
    video = preset_plan("只换视频")
    assert [m for m in MODULE_ORDER if video["modules"][m]["enabled"]] == ["video"]
    video["modules"]["video"]["enabled"] = False
    assert preset_plan("只换视频")["modules"]["video"]["enabled"]
    with pytest.raises(PlanError, match="未知预设"):
        preset_plan("别的")


def test_plan_utf8_json_roundtrip(tmp_path):
    path = save_plan(tmp_path / "方案.json", default_plan())
    assert "全部更换" in path.read_text(encoding="utf-8")
    assert load_plan(path) == default_plan()


@pytest.mark.parametrize("section,key,value", [
    (None, "run_mode", "fast"), (None, "no_entry", "ignore"), (None, "name", ""),
    ("retry", "max_attempts", True), ("retry", "max_attempts", 0),
    ("retry", "backoff_seconds", []), ("retry", "backoff_seconds", [float("nan")]),
    ("pacing", "gap_seconds", [2, 1]), ("pacing", "gap_seconds", [1]),
    ("pacing", "batch_gap_seconds", [0, float("inf")]),
    ("pacing", "daily_limit", 1.1), ("pacing", "items_per_batch", 0),
])
def test_plan_rejects_bad_values_with_readable_errors(section, key, value):
    plan = default_plan()
    (plan[section] if section else plan)[key] = value
    errors = validate_plan(plan)
    assert errors
    assert all(isinstance(error, str) and len(error) > 4 for error in errors)


def test_plan_collects_errors_and_rejects_unknown_fields(tmp_path):
    plan = default_plan()
    plan["modules"]["video"]["enabled"] = 1
    plan["pacing"]["daily_limti"] = 3
    del plan["retry"]
    assert len(validate_plan(plan)) >= 3
    with pytest.raises(PlanError) as caught:
        save_plan(tmp_path / "bad.json", plan)
    assert len(caught.value.errors) >= 3
    assert not (tmp_path / "bad.json").exists()


@pytest.mark.parametrize("text", ["[]", "null", "{", '{"run_mode":"confirm"}'])
def test_plan_file_malformed(tmp_path, text):
    path = tmp_path / "bad.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(PlanError):
        load_plan(path)
