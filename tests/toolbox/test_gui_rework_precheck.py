"""审核第 4 条：链接分组、筛选和可执行的预检说明，不需要 Tk。"""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from toolbox.engine.plan import default_plan
from toolbox.gui.app import ToolboxApp
from toolbox.gui.presentation import precheck_groups
from toolbox.gui.service import ToolboxService

A, B, C = "123456789001", "123456789002", "123456789003"


def result():
    plan = default_plan()
    for module, values in plan["modules"].items():
        values["enabled"] = module in ("images_11", "size_chart")
    rows = []
    for item_id in (A, B, C):
        rows.extend([
            {"item_id": item_id, "module": "images_11", "status": "ready", "reasons": [],
             "files": ["C:\\素材\\主图1x1\\1.jpg"]},
            {"item_id": item_id, "module": "size_chart", "status": "invalid" if item_id == B else "no_material",
             "reasons": ["尺码表不合格：只有尺码截图，没有审核结果，请先人工审核"] if item_id == B else ["无素材，跳过"], "files": []},
        ])
    return {"plan": plan, "rows": rows,
            "items": [{"item_id": A, "status": "runnable", "reason": "可以运行"},
                      {"item_id": B, "status": "invalid", "reason": "启用模块素材不合格，不会打开编辑页"},
                      {"item_id": C, "status": "skipped", "reason": "有素材的启用模块已完成，其余无素材"}],
            "identities": [(A, "/素材/1", "春装"), (B, "/素材/2", "冬装"), (C, "/素材/3", "秋装")],
            "token": "unchanged", "summary": {"total": 3, "runnable": 1, "invalid": 1, "skipped": 1}}


def test_precheck_groups_conclusions_precede_children_and_preserve_notes():
    groups = precheck_groups(result())
    assert [row["text"] for row in groups] == [A, B, C]
    assert [row["values"][:2] for row in groups] == [("春装", "可以跑"), ("冬装", "不合格"), ("秋装", "会跳过")]
    assert [row["open"] for row in groups] == [False, True, True]
    assert [row["module"] for row in groups[0]["children"]] == ["images_11", "size_chart"]
    assert groups[0]["children"][0]["values"] == ("", "可做", "文件：1.jpg")
    assert groups[2]["values"][2] == "有素材的启用模块已完成，其余无素材"


@pytest.mark.parametrize("mode,ids", [("all", [A, B, C]), ("invalid", [B]), ("skipped", [C]), ("runnable", [A])])
def test_precheck_filters_preserve_original_result_and_scope(mode, ids):
    source = result()
    before = deepcopy(source)
    assert [row["item_id"] for row in precheck_groups(source, mode)] == ids
    assert source == before


def test_precheck_empty_filter_and_unknown_filter():
    source = result()
    source["items"] = source["items"][:1]
    assert precheck_groups(source, "invalid") == []
    with pytest.raises(ValueError, match="预检筛选"):
        precheck_groups(source, "bad")


def test_precheck_size_chart_summary_names_review_action_and_plan_alternative():
    group = precheck_groups(result())[1]
    reason = group["values"][2]
    assert "商品尺寸表还没审核" in reason
    assert "只有尺码截图，没有审核结果" not in reason
    assert "只有尺码截图，没有审核结果" in group["children"][1]["values"][2]
    assert "先到任务页审核尺码表" in reason
    assert "在方案里取消勾选商品尺寸表" in reason


def test_precheck_all_invalid_modules_are_named_with_original_reason_and_fix():
    source = result()
    source["rows"][2].update(status="invalid", reasons=["1.jpg 宽高比不合格（目标 1:1）"])
    reason = precheck_groups(source)[1]["values"][2]
    assert "1:1 主图不合格" in reason and "目标 1:1" in reason
    assert "修正该模块素材后重新预检" in reason
    assert "商品尺寸表还没审核" in reason
    assert "取消勾选1:1 主图" in reason


def test_precheck_disabled_modules_never_appear_in_children_or_reason():
    source = result()
    source["rows"].append({"item_id": B, "module": "video", "status": "invalid", "reasons": ["视频错误"]})
    group = precheck_groups(source)[1]
    assert len(group["children"]) == 2
    assert "视频" not in group["values"][2]


def test_two_hundred_runnable_links_are_collapsed_with_only_enabled_children():
    source = result()
    source["items"] = [{"item_id": str(123456789000 + i), "status": "runnable"} for i in range(200)]
    source["rows"] = [{"item_id": item["item_id"], "module": "images_11", "status": "ready", "reasons": []}
                      for item in source["items"]]
    groups = precheck_groups(source)
    assert len(groups) == 200
    assert all(not group["open"] and len(group["children"]) == 1 for group in groups)


def test_controller_places_children_under_links_and_filter_never_changes_receipt():
    app = ToolboxApp.__new__(ToolboxApp)
    app.precheck_tree = Mock()
    app.precheck_tree.get_children.return_value = ["old"]
    app.precheck_tree.selection.return_value = []
    app.precheck_details = Mock()
    app.precheck_tree.insert.side_effect = lambda *args, **kwargs: kwargs.get("iid", "child")
    app.precheck_result = result()
    app.precheck_filter_var = SimpleNamespace(get=lambda: "只看不合格")
    app.receipt = "valid"
    app.receipt_context = {"scope": "selected", "selected_ids": [A, B, C]}
    app._render_precheck()
    calls = app.precheck_tree.insert.call_args_list
    assert len(calls) == 3
    assert calls[0].args[0] == "" and calls[0].kwargs["iid"] == B
    assert calls[0].kwargs["open"] is True
    assert [call.args[0] for call in calls[1:]] == [B, B]
    assert app.receipt == "valid"
    assert app.receipt_context == {"scope": "selected", "selected_ids": [A, B, C]}


def test_precheck_selection_shows_full_parent_and_child_reasons_without_truncation():
    app = ToolboxApp.__new__(ToolboxApp)
    app.precheck_tree = Mock()
    app.precheck_tree.get_children.return_value = []
    app.precheck_tree.selection.return_value = []
    app.precheck_tree.insert.side_effect = [B, "image-child", "chart-child"]
    app.precheck_result = result()
    long_reason = "；".join("文件 {} 比例不符合要求".format(i) for i in range(50))
    app.precheck_result["rows"][2].update(status="invalid", reasons=[long_reason])
    app.precheck_filter_var = SimpleNamespace(get=lambda: "只看不合格")
    app.precheck_details = Mock()
    app._render_precheck()
    assert "点击一个链接或模块" in app.precheck_details.insert.call_args.args[1]

    app.precheck_tree.selection.return_value = [B]
    app._show_precheck_detail()
    parent_text = app.precheck_details.insert.call_args.args[1]
    assert long_reason in parent_text
    assert "商品尺寸表还没审核：先到任务页审核尺码表" in parent_text
    assert "取消勾选商品尺寸表" in parent_text

    app.precheck_tree.selection.return_value = ["image-child"]
    app._show_precheck_detail()
    child_text = app.precheck_details.insert.call_args.args[1]
    assert long_reason in child_text
    assert "文件：1.jpg" in child_text
    assert "商品尺寸表" not in child_text
    assert app.precheck_details.configure.call_args.kwargs["state"] == "disabled"

    app.precheck_tree.selection.return_value = ["chart-child"]
    app._show_precheck_detail()
    assert "只有尺码截图，没有审核结果" in app.precheck_details.insert.call_args.args[1]

    app.precheck_filter_var = SimpleNamespace(get=lambda: "只看可以跑")
    app.precheck_tree.selection.return_value = []
    app.precheck_tree.insert.side_effect = [A, "image-a", "chart-a"]
    app._render_precheck()
    assert B not in app.precheck_detail_rows
    assert "点击一个链接或模块" in app.precheck_details.insert.call_args.args[1]


def test_real_service_precheck_identity_and_unreviewed_chart_feed_tree(tmp_path):
    materials = tmp_path / (A + "_外套")
    materials.mkdir()
    Image.new("RGB", (50, 40), "white").save(materials / "尺码表.png")
    service = ToolboxService(tmp_path / "data", engine_options={"lock_path": tmp_path / "machine.lock"})
    try:
        service.ready.result(timeout=10)
        service.submit("add", item_id=A, material_dir=str(materials), note="外套").result(timeout=10)
        checked = service.submit("precheck", plan=default_plan()).result(timeout=10)
        group = precheck_groups(checked)[0]
        assert group["values"][:2] == ("外套", "不合格")
        assert "商品尺寸表还没审核" in group["values"][2]
        assert group["open"] is True
        assert len(group["children"]) == 7
        assert service._engine.driver.count("open") == 0
    finally:
        service.close().result(timeout=10)
