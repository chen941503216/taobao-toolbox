"""阶段 6a 模式规则及界面桥接：不用 Tk、不启动浏览器。"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from toolbox.engine.plan import PlanError, default_plan, preset_plan
from toolbox.gui.app import ToolboxApp
from toolbox.gui.mode_policy import (
    REAL_MODE_CONFIRMATION, module_states, filter_real_plan, validate_mode_plan,
    mode_identity, browser_form, selfcheck_text, attention_message, load_confirmation_chart,
)
from toolbox.gui.presentation import confirmation_text
from toolbox.models import MODULE_ORDER


class Var:
    def __init__(self, value=None):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def states():
    return module_states({"images_34", "images_11", "long_image", "detail", "size_chart"}, {"size_chart"})


def test_states_follow_capability_and_registration_not_module_name():
    current = states()
    assert current["size_chart"] == "verified"
    assert current["images_11"] == "authorized"
    assert current["video"] == "unavailable"
    changed = module_states(set(MODULE_ORDER), {"video"})
    assert changed["video"] == "verified"
    assert changed["size_chart"] == "dry"
    assert module_states(set(), set(MODULE_ORDER))["size_chart"] == "unavailable"


@pytest.mark.parametrize("name", ["全部更换", "只换视频", "只传尺码表"])
def test_preset_filter_removes_only_unimplemented_without_mutation(name):
    original = preset_plan(name)
    filtered, removed = filter_real_plan(original, states())
    for module in MODULE_ORDER:
        assert filtered["modules"][module]["enabled"] == (original["modules"][module]["enabled"] and states()[module] != "unavailable")
    assert all(original["modules"][name]["enabled"] for name in removed)
    assert not set(removed) & {"images_11", "size_chart"}


@pytest.mark.parametrize("run_mode", ["auto"])
def test_authorized_unregistered_images_allow_auto(run_mode):
    plan = preset_plan("只换主图")
    plan["run_mode"] = run_mode
    assert validate_mode_plan(plan, "real", states()) is plan
    assert states()["images_11"] != "verified"


def test_unregistered_images_can_use_confirm_without_becoming_verified():
    plan = preset_plan("只换主图")
    plan["run_mode"] = "confirm"
    assert validate_mode_plan(plan, "real", states()) is plan
    assert states()["images_11"] == "authorized"
    with pytest.raises(PlanError, match="登记损坏"):
        validate_mode_plan(plan, "real", states(), "登记损坏")


def test_verified_submit_and_unregistered_dry_allowed():
    assert validate_mode_plan(preset_plan("只传尺码表"), "real", states())
    plan = preset_plan("只换主图")
    plan["run_mode"] = "dry"
    assert validate_mode_plan(plan, "real", states(), "登记损坏")
    with pytest.raises(PlanError, match="尚未接入"):
        validate_mode_plan(preset_plan("只换视频"), "real", states())


@pytest.mark.parametrize("field,value", [("gap_seconds", 89), ("batch_gap_seconds", 119)])
def test_minimum_pacing_only_rejects_real(field, value):
    plan = preset_plan("只传尺码表")
    plan["pacing"][field][0] = value
    assert validate_mode_plan(plan, "fake")
    with pytest.raises(PlanError, match="最小"):
        validate_mode_plan(plan, "real", states())


def test_boundary_pacing_and_broken_registry():
    plan = preset_plan("只传尺码表")
    assert validate_mode_plan(plan, "real", states())
    with pytest.raises(PlanError, match="登记损坏"):
        validate_mode_plan(plan, "real", states(), "登记损坏")


def test_mode_badges_are_explicit_and_include_confirmed_shop():
    fake, real = mode_identity("fake"), mode_identity("real", "测试店")
    assert "模拟模式" in fake["title"] and "不会操作真实店铺" in fake["banner"]
    assert "真实模式：会修改店铺里的链接" in real["banner"]
    assert "测试店" in real["title"] and "测试店" in real["banner"]
    assert fake["background"] != real["background"]
    assert "尚未确认店铺" in mode_identity("real")["banner"]
    for word in ("打开浏览器", "千牛后台", "修改", "正在出售"):
        assert word in REAL_MODE_CONFIRMATION


def test_browser_form_uses_existing_validation():
    assert browser_form("launch", "ignored")["cdp_url"] is None
    assert browser_form("cdp", " http://127.0.0.1:9333 ")["cdp_url"] == "http://127.0.0.1:9333"
    with pytest.raises(ValueError, match="调试地址"):
        browser_form("cdp", "")
    with pytest.raises(ValueError, match="无用户名"):
        browser_form("cdp", "http://user:pass@localhost:9222")


def test_selfcheck_confirmation_shows_shop_id_count_mode_entries():
    text = selfcheck_text({"shop_name": "测试店", "item_id": "123456789", "total": 3, "run_mode": "confirm",
                          "modules": [{"module": "images_11", "current_summary": {"count": 5}, "entry": True}]})
    for fragment in ("只读", "测试店", "123456789", "3 个链接", "逐品确认", "入口存在", "现有 5 张"):
        assert fragment in text


@pytest.mark.parametrize("kind,expected", [("captcha", "完成验证"), ("slider", "完成验证"),
                                           ("login_expired", "扫码登录"), ("account_mismatch", "预期店铺：甲")])
def test_real_attention_is_actionable(kind, expected):
    text = attention_message({"error_type": kind, "message": "运行中止", "expected_shop_name": "甲", "current_shop_name": "乙"}, "real")
    assert expected in text
    assert "模拟" not in text
    if kind == "account_mismatch":
        assert "当前店铺：乙" in text


def test_real_confirmation_full_chart_is_loaded_only_for_display(tmp_path):
    source = {"approved": True, "headers": ["尺寸", "身高"], "rows": [["S", "155-160"], ["M", "160-165"]]}
    (tmp_path / "尺码表.json").write_text(json.dumps(source), encoding="utf-8")
    evidence = {"driver": "real", "shop_name": "测试店", "item_id": "123456789", "material_dir": str(tmp_path),
                "modules": [{"module": "size_chart", "current_summary": {"count": 6}, "verified": True}]}
    summary = confirmation_text(evidence)
    assert "测试店" in summary and "123456789" in summary and "现有 6 行" in summary
    assert "请同时看一眼浏览器里的编辑页" in summary
    for forbidden in ("仅模拟", "不会打开浏览器", "假驱动", "155-160"):
        assert forbidden not in summary
    table = load_confirmation_chart(tmp_path)
    for value in ("尺寸 | 身高", "S | 155-160", "M | 160-165"):
        assert value in table
    source["approved"] = False
    (tmp_path / "尺码表.json").write_text(json.dumps(source), encoding="utf-8")
    with pytest.raises(ValueError, match="审核"):
        load_confirmation_chart(tmp_path)


def switch_controller():
    app = ToolboxApp.__new__(ToolboxApp)
    app.driver_mode = "fake"
    app.driver_var = Var("real")
    app.running = False
    app.mode_switching = False
    app.review_window = None
    app.root = object()
    app._error = Mock()
    app._send = Mock()
    return app


def test_mode_switch_asks_once_and_cancellation_does_not_dispatch(monkeypatch):
    app = switch_controller()
    prompt = Mock(return_value=False)
    monkeypatch.setattr("toolbox.gui.app.messagebox.askyesno", prompt)
    app.switch_mode()
    assert app.driver_var.get() == "fake"
    app._send.assert_not_called()
    prompt.assert_called_once()
    prompt.return_value = True
    app.driver_var.set("real")
    app.switch_mode()
    assert app.mode_switching
    assert app._send.call_args.kwargs == {"driver": "real", "confirmed": True}


def test_mode_switch_running_or_review_active_never_dispatches(monkeypatch):
    app = switch_controller()
    prompt = Mock()
    monkeypatch.setattr("toolbox.gui.app.messagebox.askyesno", prompt)
    app.running = True
    app.switch_mode()
    assert app.driver_var.get() == "fake"
    app.running = False
    app.driver_var.set("real")
    app.review_window = SimpleNamespace(closed=False)
    app.switch_mode()
    app._send.assert_not_called()
    prompt.assert_not_called()


def test_mode_switch_rebinds_reader_and_invalidates_all_views(monkeypatch):
    app = switch_controller()
    app.settings = {}
    app.reader = Mock()
    old_reader = app.reader
    new_reader = Mock()
    monkeypatch.setattr("toolbox.gui.app.GuiReader", Mock(return_value=new_reader))
    for name in ("tasks_tree", "_invalidate", "_render_precheck", "_set_alert", "_update_mode_view", "refresh", "run_log", "import_log"):
        setattr(app, name, Mock())
    for name in ("run_var", "summary_var", "progress_var", "countdown_var", "status"):
        setattr(app, name, Var("old"))
    app.current_run, app.report_path, app.precheck_result = "old", "old.xlsx", {"token": "old"}
    app._switched_mode({"driver": "real", "db_path": "/tmp/isolated-real.sqlite3"})
    old_reader.close.assert_called_once()
    assert app.reader is new_reader and app.driver_mode == "real"
    assert app.current_run is None and app.report_path is None and app.precheck_result is None
    assert app.run_var.get() == "" and app.summary_var.get() == ""
    app._invalidate.assert_called_once()
    app._render_precheck.assert_called_once()
    app.refresh.assert_called_once()
    assert app._send.call_args.args[0] == "capabilities"


def test_mode_view_hides_practice_and_restores_without_confirmation(monkeypatch):
    app = switch_controller()
    app.root = Mock()
    app.service = SimpleNamespace(db_path=__import__("pathlib").Path("/tmp/real/state.sqlite3"))
    app.confirmed_shop = "测试店"
    app.driver_mode = "real"
    app.run_controls = object()
    for name in ("mode_banner", "practice_frame", "browser_frame", "start_button", "auto_label", "attention_help_label"):
        setattr(app, name, Mock())
    for name in ("task_mode_var", "data_path_var", "browser_connection", "browser_address"):
        setattr(app, name, Var())
    app._browser_connection_changed = Mock()
    prompt = Mock()
    monkeypatch.setattr("toolbox.gui.app.messagebox.askyesno", prompt)
    app._restore_settings({"driver": "real", "browser": {"connection": "cdp", "cdp_url": "http://localhost:9333"}})
    prompt.assert_not_called()
    app.practice_frame.pack_forget.assert_called_once()
    app.browser_frame.pack.assert_called_once()
    assert "真实模式" in app.root.title.call_args.args[0]
    assert "测试店" in app.mode_banner.configure.call_args.kwargs["text"]
    assert "模拟" not in app.auto_label.configure.call_args.kwargs["text"]
    assert "本阶段为模拟模式" not in app.attention_help_label.configure.call_args.kwargs["text"]


def test_missing_confirmation_chart_disables_submit_and_never_logs_cells(monkeypatch, tmp_path):
    app = switch_controller()
    app.confirm_window = None
    app.confirm_request_id = None
    app._append_log = Mock()
    monkeypatch.setattr("toolbox.gui.app.tk.Toplevel", Mock())
    monkeypatch.setattr("toolbox.gui.app.ttk.Frame", Mock())
    button = Mock()
    monkeypatch.setattr("toolbox.gui.app.ttk.Button", button)
    box = Mock()
    monkeypatch.setattr("toolbox.gui.app.text_box", Mock(return_value=box))
    evidence = {"driver": "real", "shop_name": "测试店", "material_dir": str(tmp_path),
                "modules": [{"module": "size_chart", "verified": True}]}
    app._confirmation({"request_id": "confirm-1", "evidence": evidence})
    assert button.call_args_list[0].kwargs["state"] == "disabled"
    assert "完整尺码表无法读取" in box.insert.call_args.args[1]
    app._append_log.assert_not_called()


def test_capability_refresh_changes_checkbox_state_without_static_table():
    app = switch_controller()
    app.driver_mode = "real"
    app.module_checks = {name: Mock() for name in MODULE_ORDER}
    app.module_vars = {name: Var(True) for name in MODULE_ORDER}
    app.plan_error = Var()
    app._invalidate = Mock()
    dynamic = module_states({"video", "images_11"}, {"video"})
    app._capabilities_loaded({"modules": dynamic, "registry_error": ""})
    assert app.module_checks["video"].configure.call_args.kwargs == {"text": "主图视频", "state": "normal"}
    assert app.module_checks["images_11"].configure.call_args.kwargs["text"] == "1:1 主图"
    assert app.module_checks["size_chart"].configure.call_args.kwargs["state"] == "disabled"
    assert app.module_vars["size_chart"].get() is False
    assert "商品尺寸表" in app.plan_error.get()


@pytest.mark.parametrize("driver,expected_scenario", [("real", None), ("fake", "captcha")])
def test_start_request_passes_practice_scenario_only_for_fake(driver, expected_scenario):
    app = switch_controller()
    app.driver_mode = driver
    plan = preset_plan("只传尺码表")
    context = {"plan": plan, "scope": "selected", "selected_ids": ["123456789"]}
    app._plan = Mock(return_value=plan)
    app._context = Mock(return_value=context)
    app._invalidate = Mock()
    app._set_alert = Mock()
    app.receipt = "precheck-token"
    app.receipt_context = context
    app.seen_var = Var(True)
    app.auto_var = Var(False)
    app.scenario_var = Var("提交前验证码")
    app.summary_var = Var()
    app.status = Var()
    app.notebook = Mock()
    app.tabs = {"运行": object(), "预检": object(), "方案": object()}
    app.start_run()
    assert app.running is True
    assert app._send.call_args.args[0] == "start"
    assert app._send.call_args.kwargs == dict(context, precheck_token="precheck-token",
                                            confirm_auto=False, scenario=expected_scenario)
    if driver == "real":
        assert "只读自检" in app.status.get()


@pytest.mark.parametrize("kind", ["no_entry", "template_missing", "close_failed", "selfcheck_failed"])
def test_selfcheck_failure_does_not_direct_user_to_submission_reconciliation(kind):
    text = attention_message({"error_type": kind, "action": "selfcheck", "submission_started": False, "message": "入口不可用"}, "real")
    assert "自检未通过" in text and "本批未开始" in text and "没有提交商品" in text
    assert "重新预检并运行" in text
    assert "登记已保存" not in text and "提交后结果不明" not in text


@pytest.mark.parametrize("kind,fragment", [("captcha", "完成验证"), ("slider", "完成验证"),
                                           ("login_expired", "扫码登录"), ("account_mismatch", "核对浏览器中的店铺")])
def test_selfcheck_keeps_specific_manual_guidance(kind, fragment):
    text = attention_message({"error_type": kind, "action": "selfcheck", "submission_started": False, "message": "本次自检失败"}, "real")
    assert fragment in text


def test_selfcheck_and_fake_mode_follow_explicit_submission_stage():
    for stage in (None, True):
        text = attention_message({"error_type": "no_entry", "action": "selfcheck", "submission_started": stage, "message": "阶段异常"}, "real")
        assert "本批未开始" not in text
        assert "没有提交商品" not in text
        assert "重新预检并运行" not in text
        assert "请勿直接重跑" in text

        fake_text = attention_message({"error_type": "captcha", "submission_started": stage, "message": "需要验证码"}, "fake")
        assert "重新预检运行" not in fake_text
        assert "请勿直接重跑" in fake_text and "待人工" in fake_text

    fake_pre = attention_message({"error_type": "captcha", "submission_started": False, "message": "需要验证码"}, "fake")
    assert "重新预检运行" in fake_pre and "请勿直接重跑" not in fake_pre

    generic_pre = attention_message({"type": "attention", "error_type": "attention", "submission_started": False, "message": "需要人工处理"}, "real")
    assert "尚未点提交" in generic_pre and "重新预检并运行" in generic_pre and "请勿直接重跑" not in generic_pre


def test_account_message_does_not_treat_last_confirmed_shop_as_current_shop():
    original = "账号不对：预期店铺「甲」，当前登录店铺「乙」，停止整批"
    text = attention_message({"error_type": "account_mismatch", "message": original, "shop_name": "甲"}, "real")
    assert original in text
    assert "当前店铺：甲" not in text and "预期店铺：未提供" not in text
    partial = attention_message({"error_type": "account_mismatch", "message": original,
                                 "expected_shop_name": "甲"}, "real")
    assert "当前店铺：未读到" not in partial


def chart_material(tmp_path):
    from PIL import Image
    from toolbox.materials.precheck import precheck_module, save_reviewed_chart
    from toolbox.models import Task
    screenshot = tmp_path / "尺码表.png"
    Image.new("RGB", (100, 100), "white").save(screenshot)
    save_reviewed_chart(screenshot, ["尺寸", "身高"], [["S", "155-160"]])
    check = precheck_module(Task("123456789", tmp_path), "size_chart")
    assert check.status == "ready", check.reasons
    return check


def test_actual_confirmation_chart_checks_engine_fingerprint(tmp_path):
    checked = chart_material(tmp_path)
    text = load_confirmation_chart(tmp_path, expected_fingerprint=checked.fingerprint, item_id="123456789")
    assert "S | 155-160" in text
    with pytest.raises(ValueError, match="上传后已变化"):
        load_confirmation_chart(tmp_path, expected_fingerprint="different", item_id="123456789")
    with pytest.raises(ValueError, match="指纹缺失"):
        load_confirmation_chart(tmp_path, expected_fingerprint="", item_id="123456789")


def test_display_uses_payload_from_matching_precheck_without_second_json_read(monkeypatch, tmp_path):
    from pathlib import Path
    from toolbox.models import Precheck
    checked = Precheck("size_chart", "ready", fingerprint="matching",
                       payload={"headers": ["尺寸", "身高"], "rows": [["S", "155-160"]]})
    monkeypatch.setattr("toolbox.materials.precheck.precheck_module", Mock(return_value=checked))
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=AssertionError("must not reread JSON")))
    assert "S | 155-160" in load_confirmation_chart(tmp_path, expected_fingerprint="matching", item_id="123456789")


def test_confirmation_window_disables_submit_for_changed_chart(monkeypatch, tmp_path):
    chart_material(tmp_path)
    app = switch_controller()
    app.confirm_window = None
    app.confirm_request_id = None
    monkeypatch.setattr("toolbox.gui.app.tk.Toplevel", Mock())
    monkeypatch.setattr("toolbox.gui.app.ttk.Frame", Mock())
    button = Mock()
    monkeypatch.setattr("toolbox.gui.app.ttk.Button", button)
    box = Mock()
    monkeypatch.setattr("toolbox.gui.app.text_box", Mock(return_value=box))
    evidence = {"driver": "real", "shop_name": "测试店", "material_dir": str(tmp_path), "item_id": "123456789",
                "modules": [{"module": "size_chart", "verified": True, "fingerprint": "other-uploaded-material"}]}
    app._confirmation({"request_id": "confirm-1", "evidence": evidence})
    assert button.call_args_list[0].kwargs["state"] == "disabled"
    assert "上传后已变化" in box.insert.call_args.args[1]
