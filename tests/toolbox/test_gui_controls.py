"""不创建 Tk 窗口，验证控件控制器到服务的边界与预检回执时效。"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from toolbox.engine.plan import PlanError, default_plan
from toolbox.gui.app import ToolboxApp
from toolbox.gui.presentation import plan_to_form
from toolbox.models import MODULE_ORDER, Task

A = "123456789"


class Variable:
    def __init__(self, value=None):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def controller():
    app = ToolboxApp.__new__(ToolboxApp)
    app.running = False
    app.reader = None
    app.receipt = None
    app.receipt_context = None
    app.check_revision = 0
    app.status = Variable("")
    app.seen_var = Variable(False)
    app.check_summary = Variable("")
    app.plan_error = Variable("")
    app.auto_var = Variable(False)
    app.scope_var = Variable("选中的链接")
    app.mode_var = Variable("逐品确认")
    app.no_entry_var = Variable("跳过并备注")
    app.smart_discount_var = Variable("放弃机会（默认）")
    app.notebook = Mock()
    app.tabs = {"方案": object(), "预检": object()}
    form = plan_to_form(default_plan())
    app.form_vars = {key: Variable(value) for key, value in form.items() if key not in ("modules", "run_mode", "no_entry", "smart_discount")}
    app.module_vars = {key: Variable(value) for key, value in form["modules"].items()}
    app.selected_ids = Mock(return_value=[A])
    app.last_selection = (A,)
    app._error = Mock()
    app._send = Mock()
    app.refresh = Mock()
    app.precheck_tree = Mock()
    app.precheck_tree.get_children.return_value = []
    app.precheck_tree.selection.return_value = []
    app.precheck_details = Mock()
    app.precheck_filter_var = Variable("全部")
    return app


def test_plan_controls_roundtrip_and_auto_confirmation_are_connected():
    app = controller()
    assert app._plan() == default_plan()
    app.mode_var.set("自动")
    with pytest.raises(PlanError, match="勾选"):
        app._plan(for_run=True)
    assert "自动运行前" in app.plan_error.get()
    app.auto_var.set(True)
    assert app._plan(for_run=True)["run_mode"] == "auto"
    app.no_entry_var.set("坏值")
    with pytest.raises(PlanError, match="无入口策略"):
        app._plan()


def test_discount_control_loads_saves_and_reaches_precheck():
    app = controller()
    plan = default_plan()
    plan["smart_discount"] = "enable"
    app._load_form(plan)
    assert app.smart_discount_var.get() == "开启（需本人同意平台协议）"
    assert app._plan() == plan
    app.precheck()
    assert app._send.call_args.kwargs["plan"]["smart_discount"] == "enable"
    app._send.call_args.args[1]({"token": "discount", "summary": {"total": 0, "runnable": 0, "skipped": 0, "invalid": 0}})
    assert "店铺智能优惠：开启（需本人同意平台协议）" in app.check_summary.get()
    app.smart_discount_var.set("放弃机会（默认）")
    app._mode_changed()
    assert app.receipt is None
    assert app._plan()["smart_discount"] == "decline"
    app.smart_discount_var.set("无效")
    with pytest.raises(PlanError, match="智能优惠"):
        app._plan()
    del plan["smart_discount"]
    app._load_form(plan)
    assert app.smart_discount_var.get() == "放弃机会（默认）"


def test_plan_change_while_precheck_in_flight_never_adopts_old_receipt():
    app = controller()
    app.precheck()
    callback = app._send.call_args.args[1]
    app.form_vars["daily_limit"].set("20")
    app._invalidate()
    callback({"token": "obsolete"})
    assert app.receipt is None
    assert app.receipt_context is None
    assert app.seen_var.get() is False
    app.precheck_tree.insert.assert_not_called()
    assert "发生变化" in app.status.get()


def test_selection_change_invalidates_precheck_but_same_selection_does_not():
    app = controller()
    app.receipt = "valid"
    app._selection_changed()
    assert app.receipt == "valid"
    app.selected_ids.return_value = [A, "123456790"]
    app._selection_changed()
    assert app.receipt is None
    assert app.seen_var.get() is False


def test_precheck_shows_link_skip_reason_in_addition_to_material_status():
    app = controller()
    app.precheck()
    callback = app._send.call_args.args[1]
    callback({"token": "fresh", "rows": [{"item_id": A, "module": "images_11", "status": "ready", "reasons": [], "files": ["素材/1.jpg"]}],
              "items": [{"item_id": A, "status": "skipped", "reason": "有素材的启用模块已完成，其余无素材"}],
              "summary": {"total": 1, "runnable": 0, "skipped": 1, "invalid": 0}})
    assert app.receipt == "fresh"
    assert app.receipt_context["selected_ids"] == [A]
    assert app.precheck_tree.insert.call_count == 2
    parent, child = app.precheck_tree.insert.call_args_list
    assert parent.kwargs["text"] == A
    assert parent.kwargs["values"] == ("", "会跳过", "有素材的启用模块已完成，其余无素材")
    assert parent.kwargs["open"] is True
    assert child.args[0] == app.precheck_tree.insert.return_value
    assert child.kwargs["text"] == "1:1 主图"
    assert child.kwargs["values"] == ("", "可做", "文件：1.jpg")
    assert app.seen_var.get() is False


def test_task_attention_filter_keeps_unresolved_submission_without_attention_module():
    app = controller()
    app.refresh = ToolboxApp.refresh.__get__(app, ToolboxApp)
    task = Task(A, Path("素材") / A)
    app.reader = SimpleNamespace(snapshot=lambda: {"tasks": [task], "modules": [], "latest": [], "unresolved": {A: {"expected_modules": {"images_11": "old"}}}}, runs=lambda: [])
    app.tasks_tree = Mock()
    app.tasks_tree.get_children.return_value = []
    app.tasks_tree.exists.return_value = True
    app.filter_var = Variable("待人工")
    app._refresh_attention = Mock()
    app.runs_combo = Mock()
    app.refresh()
    assert app.tasks_tree.insert.call_args.kwargs["iid"] == A
    assert app.tasks_tree.insert.call_args.kwargs["tags"] == ("attention",)


@pytest.mark.parametrize("action", ["resolve", "reset"])
def test_pre_submit_attention_buttons_explain_direct_resume(action):
    app = controller()
    app.attention_tree = Mock()
    app.attention_tree.selection.return_value = [A]
    app.attention_by_id = {A: {"pre_submit": True, "modules": [], "guidance": "处理现场后重新运行，无需登记结论。"}}
    app.manual_dialog = Mock()
    app.attention_action(action)
    app.manual_dialog.assert_not_called()
    assert "提交前中止" in app._error.call_args.args[0]
    assert "正常成功" in app._error.call_args.args[0]


def test_unresolved_submission_refuses_reset_before_opening_dialog():
    app = controller()
    app.snapshot = {"unresolved": {A: {}}}
    # 没有 root，不会创建窗口；这条控制路径必须先给明确错误。
    app.manual_dialog(A, "reset", ["images_11"])
    assert "先登记已保存或未保存" in app._error.call_args.args[0]


def test_delete_while_running_never_sends_mutation():
    app = controller()
    app.running = True
    app.delete_tasks()
    app._send.assert_not_called()
    assert "正在运行" in app._error.call_args.args[0]


@pytest.mark.parametrize("action", ["delete_tasks", "clear_tasks"])
@pytest.mark.parametrize("confirmed", [False, True])
def test_task_delete_confirmation_and_reviewer_sync(monkeypatch, action, confirmed):
    from toolbox.gui import app as module
    app = controller()
    app.root = object()
    app.snapshot = {"tasks": [Task(A, Path("a")), Task("123456790", Path("b"))]}
    app.review_window = Mock(closed=False, saving=False, invalidating=set())
    prompts = []
    monkeypatch.setattr(module.messagebox, "askyesno", lambda title, text, **kw: prompts.append(text) or confirmed)
    getattr(app, action)()
    ids = [A] if action == "delete_tasks" else [A, "123456790"]
    assert str(len(ids)) in prompts[0]
    if confirmed:
        assert app._send.call_args.args[0] == "delete"
        assert app._send.call_args.kwargs["item_ids"] == ids
        app._send.call_args.args[1]({"removed": len(ids)})
        app.review_window.remove_tasks.assert_called_once_with(ids)
    else:
        app._send.assert_not_called()
        app.review_window.remove_tasks.assert_not_called()


def test_select_all_confirms_visible_count_and_cancel_preserves_selection(monkeypatch):
    from toolbox.gui import app as module
    app = controller(); app.root = object(); app.tasks_tree = Mock()
    app.tasks_tree.get_children.return_value = (A, "123456790")
    monkeypatch.setattr(module.messagebox, "askyesno", lambda *a, **kw: False)
    app.select_all_tasks(); app.tasks_tree.selection_set.assert_not_called()
    monkeypatch.setattr(module.messagebox, "askyesno", lambda *a, **kw: True)
    app.select_all_tasks(); app.tasks_tree.selection_set.assert_called_once_with((A, "123456790"))


def test_main_delete_waits_for_reviewer_save(monkeypatch):
    app = controller(); app.root = object()
    app.review_window = Mock(closed=False, saving=True)
    app.delete_tasks()
    app._send.assert_not_called()
    assert "审核状态" in app._error.call_args.args[0]
