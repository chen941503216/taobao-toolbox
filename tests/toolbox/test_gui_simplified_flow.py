"""流程简化与人工干预白话引导控制器测试（无需创建 Tk 显示环境）。"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from toolbox.engine.plan import PlanError, default_plan
from toolbox.gui.app import ToolboxApp
from toolbox.gui.mode_policy import REAL_MODE_CONFIRMATION
from toolbox.gui.presentation import plan_to_form
from toolbox.models import Task

A, B = "123456789001", "123456789002"


class Var:
    def __init__(self, value=None):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def make_app():
    app = ToolboxApp.__new__(ToolboxApp)
    app.running = False
    app.mode_switching = False
    app.closing = False
    app.driver_mode = "fake"
    app.driver_var = Var("fake")
    app.reader = None
    app.review_window = None
    app.pending_review_ids = []
    app.snapshot = {"tasks": [], "modules": [], "latest": [], "unresolved": {}}
    app.receipt = None
    app.receipt_context = None
    app.check_revision = 0
    app.status = Var("")
    app.seen_var = Var(False)
    app.check_summary = Var("")
    app.plan_error = Var("")
    app.auto_var = Var(False)
    app.scope_var = Var("选中的链接")
    app.mode_var = Var("逐品确认")
    app.no_entry_var = Var("跳过并备注")
    app.smart_discount_var = Var("放弃机会（默认）")
    app.weight_jin_to_kg = Var(False)
    app.notebook = Mock()
    app.tabs = {"任务": object(), "方案": object(), "预检": object(), "运行": object(), "待人工": object(), "设置": object()}
    form = plan_to_form(default_plan())
    app.form_vars = {key: Var(value) for key, value in form.items() if key not in ("modules", "run_mode", "no_entry", "smart_discount")}
    app.module_vars = {key: Var(value) for key, value in form["modules"].items()}
    app.selected_ids = Mock(return_value=[])
    app._error = Mock()
    app._send = Mock()
    app.refresh = Mock()
    app.precheck_tree = Mock()
    app.precheck_tree.get_children.return_value = []
    app.precheck_tree.selection.return_value = []
    app.precheck_details = Mock()
    app.precheck_filter_var = Var("全部")
    app.root = object()
    app.service = object()
    return app


def test_open_pending_review_without_manual_selection(monkeypatch):
    app = make_app()
    opened = []
    monkeypatch.setattr("toolbox.gui.review.ReviewWindow", lambda *args, **kwargs: opened.append((args, kwargs)) or SimpleNamespace(closed=False))

    app.open_pending_review()
    assert "没有待审核" in app._error.call_args.args[0]
    assert not opened

    # 已确认零待审时，即便本地有已审过但未跑批的尺码截图也不能误入审核
    app._error.reset_mock()
    app.pending_reviews_state = "loaded"
    app.pending_review_ids = []
    app.snapshot = {"tasks": [Task(A, Path("."))], "modules": [{"item_id": A, "module": "size_chart", "status": "pending"}], "latest": [], "unresolved": {}}
    app.open_pending_review()
    assert "没有待审核" in app._error.call_args.args[0]
    assert not opened

    app.pending_review_ids = [A, B]
    app.open_pending_review()
    assert len(opened) == 1
    assert opened[0][0][2] == [A, B]
    assert opened[0][1]["include_reviewed"] is False


def test_pending_reviews_deduplicates_discards_stale_and_updates_guide_bar():
    app = make_app()
    app.pending_reviews_state = "unknown"
    app._pending_reviews_inflight = False
    app._pending_reviews_dirty = False
    app._pending_reviews_open_after = False
    app._pending_reviews_seq = 0
    app._pending_reviews_futures = {}
    app.settings = {"active_shop_id": "shop-1"}
    app.service = SimpleNamespace(data_path=Path("/space/a"), active_shop_id="shop-1", submit=Mock())

    app._request_pending_reviews(open_after=False)
    assert app._send.call_count == 1
    assert app.pending_reviews_state == "loading"
    # 飞行中重复刷新只合并标记，不重复发送
    app._request_pending_reviews()
    assert app._send.call_count == 1
    assert app._pending_reviews_dirty is True

    first_cb = app._send.call_args.args[1]
    # 切空间并发起新请求后，旧成功回调先验身份再改状态，绝不能清掉新请求的 inflight / open_after
    app.settings["active_shop_id"] = "shop-2"
    app.service = SimpleNamespace(data_path=Path("/space/b"), active_shop_id="shop-2", submit=Mock())
    app._pending_reviews_inflight = True
    app._pending_reviews_open_after = True
    app._pending_reviews_seq += 1
    app.pending_reviews_state = "loading"
    first_cb({"item_ids": [A], "space_key": ["fake", "shop-1", "/space/a"]})
    assert app.pending_review_ids == []
    assert app._pending_reviews_inflight is True
    assert app._pending_reviews_open_after is True

    # 过期异常在 _poll 中先校验请求身份，绝不会清理新请求的 inflight / open_after
    from queue import Empty
    app.root = SimpleNamespace(after=Mock())
    app.service.events = SimpleNamespace(get_nowait=Mock(side_effect=Empty))
    app.close_settings_future = None
    app._shop_controls = Mock()
    stale_future = Mock(done=lambda: True, result=Mock(side_effect=RuntimeError("old failed")))
    app._pending_reviews_futures = {stale_future: (1, ["fake", "shop-1", "/space/a"])}
    app.pending = [(stale_future, first_cb, "pending_reviews")]
    app._poll()
    assert app._pending_reviews_inflight is True
    assert app._pending_reviews_open_after is True
    app._error.assert_not_called()

    # 新空间请求完成回调正常清理并生效
    app._pending_reviews_inflight = False
    app._pending_reviews_dirty = False
    app._pending_reviews_open_after = False
    app._request_pending_reviews()
    second_cb = app._send.call_args.args[1]
    new_future = Mock(done=lambda: True, result=lambda: {"item_ids": [B], "space_key": ["fake", "shop-2", "/space/b"]})
    app.pending = [(new_future, second_cb, "pending_reviews")]
    app._poll()
    assert app._pending_reviews_inflight is False
    assert app.pending_review_ids == [B]
    assert app.pending_reviews_state == "loaded"

    # organizer_synced 跨空间事件直接忽略；同空间同步事件保留一次全量补扫而不清 _pending_reviews_seq
    app._changed = Mock()
    seq_before_sync = app._pending_reviews_seq
    app._event({"type": "organizer_synced", "imported": 1, "unreviewed_chart_ids": [A], "space_key": ["fake", "shop-1", "/space/a"]})
    assert app.pending_review_ids == [B]
    app._changed.assert_not_called()
    app._event({"type": "organizer_synced", "imported": 1, "unreviewed_chart_ids": [A], "space_key": ["fake", "shop-2", "/space/b"]})
    assert app._pending_reviews_seq == seq_before_sync
    app._changed.assert_called_once_with()

    # 可运行数为 0 时引导栏必须提示可运行数为 0
    app.pending_review_ids = []
    app.attention_by_id = {}
    app.snapshot = {"tasks": [Task(A, Path("素材"))], "modules": [], "latest": [], "unresolved": {}}
    app.receipt = "tok-zero"
    app.precheck_result = {"summary": {"total": 1, "runnable": 0, "skipped": 0, "invalid": 1}}
    app.guide_bar = Mock()
    app.guide_hint_var = Var("")
    app.guide_review_btn = Mock()
    app.guide_attention_btn = Mock()
    app._update_guide_bar()
    assert "可运行数为 0" in app.guide_hint_var.get()


def test_resume_precheck_strictly_validates_original_selected_scope():
    app = make_app()
    app.precheck = Mock()
    app.last_run_scope_label = "选中的链接"
    app.last_run_selected_ids = [A]
    current_sel = [B]
    visible_ids = {B}
    app.filter_var = Var("待人工")
    app.tasks_tree = Mock()
    app.tasks_tree.exists.side_effect = lambda iid: iid in visible_ids
    def set_sel(ids):
        current_sel[:] = list(ids)
    app.tasks_tree.selection_set.side_effect = set_sel
    app.selected_ids = Mock(side_effect=lambda: list(current_sel))

    # 1. 原选中 A 当前在筛选外，即使切换为“全部”后仍不存在，必须中止而绝不对当前选中的 B 预检
    def mock_refresh_still_missing():
        visible_ids.clear()
        visible_ids.add(B)
    app.refresh = mock_refresh_still_missing
    app.scope_var.set("未完成的链接")
    app.resume_precheck()
    assert "已中止按原范围重检" in app._error.call_args.args[0]
    app.precheck.assert_not_called()

    # 2. 切换“全部”刷新后找回 A，正确选中 A 并同步 last_selection 后再预检，后续 _selection_changed 不误清回执
    app._error.reset_mock()
    app.filter_var.set("待人工")
    def mock_refresh_restores():
        visible_ids.update({A, B})
    app.refresh = mock_refresh_restores
    app.resume_precheck()
    assert app.filter_var.get() == "全部"
    assert app.scope_var.get() == "选中的链接"
    assert current_sel == [A]
    assert app.last_selection == (A,)
    app.precheck.assert_called_once_with()
    app.receipt = "tok-after-resume"
    app._selection_changed()
    assert app.receipt == "tok-after-resume"

    # 3. 后跑过 B 批后，按 A 批 source_run_id 恢复，必须回到 A 批而非沿用 B 批
    app.precheck.reset_mock()
    app.runs_by_id = {
        "run-a": {"run_id": "run-a", "scope": "selected", "selected_ids": [A]},
        "run-legacy": {"run_id": "run-legacy", "scope": "selected"},
    }
    app.last_run_id = "run-b"
    app.last_run_selected_ids = [B]
    current_sel[:] = [B]
    app.resume_precheck(source_run_id="run-a", require_run_id=True)
    assert current_sel == [A]
    app.precheck.assert_called_once_with()

    # 4. 缺少原选中列表的历史批次或重启后无原范围时，绝不落回当前选中的 B 发起预检
    app.precheck.reset_mock()
    app._error.reset_mock()
    current_sel[:] = [B]
    app.resume_precheck(source_run_id="run-legacy", require_run_id=True)
    assert "未记录原选中" in app._error.call_args.args[0]
    app.precheck.assert_not_called()

    app._error.reset_mock()
    app.last_run_scope_label = None
    app.last_run_selected_ids = []
    app.last_run_id = None
    app.resume_precheck()
    assert "无法确定上次运行" in app._error.call_args.args[0]
    app.precheck.assert_not_called()

    app._error.reset_mock()
    app.last_run_scope_label = "选中的链接"
    app.last_run_attempt_seq = 5
    app.resume_precheck(attempt_seq=4)
    assert "已失效" in app._error.call_args.args[0]
    app.precheck.assert_not_called()


def test_switched_mode_preserves_stale_future_identity_and_ignores_late_error(tmp_path):
    from queue import Empty
    from toolbox.state import StateStore

    db_path = tmp_path / "b.sqlite3"
    with StateStore(db_path):
        pass

    app = make_app()
    app.root = SimpleNamespace(after=Mock())
    app.service = SimpleNamespace(data_path=Path("/space/a"), active_shop_id="shop-a", submit=Mock(),
                                  events=SimpleNamespace(get_nowait=Mock(side_effect=Empty)))
    app.settings = {"active_shop_id": "shop-a"}
    app.pending = []
    app.pending_reviews_state = "unknown"
    app._pending_reviews_inflight = False
    app._pending_reviews_dirty = False
    app._pending_reviews_open_after = False
    app._pending_reviews_seq = 0
    app._pending_reviews_futures = {}
    app.close_settings_future = None
    app.task_windows = []
    app.auto_var = Var(True)
    app.confirmed_shop = "甲店"
    app.quick_review_button = Mock()
    app.tasks_tree = Mock()
    app._shops_loaded = Mock()
    app._invalidate = Mock()
    app._render_precheck = Mock()
    app._set_alert = Mock()
    app._update_mode_view = Mock()
    app._shop_controls = Mock()
    app.run_var = Var("")
    app.summary_var = Var("")
    app.progress_var = Var("")
    app.countdown_var = Var("")
    app.run_log = Mock()
    app.import_log = Mock()

    try:
        # 在空间 A 发起一次 pending_reviews 请求
        app._request_pending_reviews()
        stale_cb = app._send.call_args.args[1]
        stale_future = Mock(done=lambda: True, result=Mock(side_effect=RuntimeError("old scan boom")))
        app._pending_reviews_futures[stale_future] = (app._pending_reviews_seq, app._space_key())
        app.pending.append((stale_future, stale_cb, "pending_reviews"))

        # 通过真实 _switched_mode 切换到空间 B，然后开启空间 B 的扫描
        app.service = SimpleNamespace(data_path=Path("/space/b"), active_shop_id="shop-b", submit=Mock(),
                                      events=SimpleNamespace(get_nowait=Mock(side_effect=Empty)))
        app._switched_mode({"driver": "real", "active_shop_id": "shop-b", "db_path": str(db_path)})
        assert app.last_run_id is None
        assert app._pending_reviews_futures  # 旧 Future 元数据未被提前清空
        app._request_pending_reviews(open_after=True)
        assert app._pending_reviews_inflight is True
        assert app._pending_reviews_open_after is True
        assert app.pending_reviews_state == "loading"

        # 旧空间的 stale_future 随后在 _poll 中抛异常，绝不能污染空间 B 的状态或弹出错误
        app._poll()
        assert app._pending_reviews_inflight is True
        assert app._pending_reviews_open_after is True
        assert app.pending_reviews_state == "loading"
        app._error.assert_not_called()
    finally:
        if app.reader is not None:
            app.reader.close()


def test_goto_precheck_auto_switches_empty_selection_to_unfinished_and_expands_on_error():
    app = make_app()
    assert app.scope_var.get() == "选中的链接"
    app.snapshot = {"tasks": [Task(A, Path("素材"))]}
    app.precheck = Mock()
    app.goto_precheck()
    assert app.scope_var.get() == "未完成的链接"
    app.precheck.assert_called_once_with()

    app.precheck.reset_mock()
    app.advanced_plan_frame = Mock()
    app.advanced_plan_open = False
    app.toggle_advanced_plan = Mock()
    app.form_vars["daily_limit"].set("0")
    app.goto_precheck()
    app.toggle_advanced_plan.assert_called_once_with(True)
    app.precheck.assert_not_called()


def test_organizer_synced_event_auto_refreshes_and_tracks_pending_charts():
    app = make_app()
    app._changed = Mock()
    app.quick_review_button = Mock()
    app._event({"type": "organizer_synced", "imported": 3, "pending_reviews_deferred": True})
    app._changed.assert_called_once_with()
    assert app.pending_review_ids == []
    assert app.pending_reviews_state == "loading"
    assert "正在检查" in app.quick_review_button.configure.call_args.kwargs["text"]
    assert "后台检查" in app.status.get()

    app._changed.reset_mock()
    app._event({"type": "organizer_synced", "imported": 3, "unreviewed_chart_ids": [A, B]})
    app._changed.assert_called_once_with()
    assert app.pending_review_ids == [A, B]
    assert app.pending_reviews_state == "loaded"
    assert "2 个尺码表待审核" in app.status.get()

    app._event({"type": "organizer_synced", "imported": 2, "unreviewed_chart_ids": []})
    assert app.pending_review_ids == []
    assert "选更换内容" in app.status.get()


def test_quick_switch_mode_keeps_confirmation_gate(monkeypatch):
    from toolbox.gui import app as app_module
    app = make_app()
    prompts = []
    monkeypatch.setattr(app_module.messagebox, "askyesno", lambda title, text, **kw: prompts.append(text) or False)
    app.quick_switch_mode()
    assert prompts == [REAL_MODE_CONFIRMATION]
    assert app.driver_var.get() == "fake"
    app._send.assert_not_called()

    monkeypatch.setattr(app_module.messagebox, "askyesno", lambda title, text, **kw: True)
    app.quick_switch_mode()
    assert app.mode_switching is True
    assert app._send.call_args.kwargs == {"driver": "real", "confirmed": True}


def test_alert_action_bar_distinguishes_pre_and_post_submit(monkeypatch):
    from toolbox.gui import app as app_module
    from toolbox.gui.mode_policy import attention_message
    app = make_app()
    labels, buttons = [], []

    class FakeFrame:
        def winfo_children(self):
            return []

        def pack(self, **kwargs):
            pass

        def pack_forget(self):
            pass

    monkeypatch.setattr(app_module.ttk, "Label", lambda parent, **kw: labels.append(kw.get("text", "")) or Mock())
    monkeypatch.setattr(app_module.ttk, "Button", lambda parent, **kw: buttons.append(kw.get("text", "")) or Mock())
    app.alert_action_bar = FakeFrame()
    app.run_controls = object()

    # 提交前单品验证码：上方警告文案与下方动作条均限当前宝贝尚未提交、提示继续运行
    ev_pre = {"type": "attention", "error_type": "captcha", "action": "close", "submission_started": False, "run_id": "run-pre-1", "item_id": A, "message": "需要验证码"}
    msg_pre = attention_message(ev_pre, "real")
    assert "重新预检并运行" in msg_pre and "请勿直接重跑" not in msg_pre
    app.resume_precheck = Mock()
    app._show_alert_action(ev_pre)
    assert any(A in text and "尚未点提交" in text and "前面已完成的宝贝仍按原结果保留" in text for text in labels)
    assert "已处理好，按原范围重新预检" in buttons
    assert "改为检查全部未完成" in buttons
    btn_cmd = app_module.ttk.Button.call_args_list if hasattr(app_module.ttk.Button, "call_args_list") else None
    assert btn_cmd is None  # below validates exact callback arguments via captured kw
    # 改用按钮字典列表验证回调参数
    button_kws = []
    monkeypatch.setattr(app_module.ttk, "Button", lambda parent, **kw: button_kws.append(kw) or Mock())
    app._show_alert_action(ev_pre)
    resume_kw = next(kw for kw in button_kws if kw.get("text") == "已处理好，按原范围重新预检")
    resume_kw["command"]()
    app.resume_precheck.assert_called_once_with(source_run_id="run-pre-1", attempt_seq=0 if hasattr(app, "last_run_attempt_seq") else None, require_run_id=True)

    # 非 selfcheck 事件缺少 run_id 时严禁显示「按原范围重新预检」，避免回退到上一批范围
    app.resume_precheck.reset_mock()
    button_kws.clear()
    app._show_alert_action({"type": "attention", "error_type": "captcha", "action": "close", "submission_started": False, "item_id": A, "message": "缺少批次"})
    assert [kw.get("text") for kw in button_kws] == ["改为检查全部未完成"]

    # selfcheck 事件尚未创建批次，允许按 attempt_seq 且 require_run_id=False 恢复
    button_kws.clear()
    app.last_run_attempt_seq = 7
    app._show_alert_action({"type": "attention", "error_type": "captcha", "action": "selfcheck", "submission_started": False, "message": "自检验证码"})
    sc_resume = next(kw for kw in button_kws if kw.get("text") == "已处理好，按原范围重新预检")
    sc_resume["command"]()
    app.resume_precheck.assert_called_once_with(source_run_id=None, attempt_seq=7, require_run_id=False)
    monkeypatch.setattr(app_module.ttk, "Button", lambda parent, **kw: buttons.append(kw.get("text", "")) or Mock())

    # 同一错误类型在提交后关页：上方主警告与下方动作条同屏一致，严禁再提示“重新预检并运行”
    labels.clear()
    buttons.clear()
    ev_post = {"type": "attention", "error_type": "captcha", "action": "close", "submission_started": True, "item_id": A, "message": "关闭编辑页失败：需要验证码"}
    msg_post = attention_message(ev_post, "real")
    assert "重新预检并运行" not in msg_post and "请勿直接重跑" in msg_post
    app._show_alert_action(ev_post)
    assert any("已点过提交" in text for text in labels)
    assert "去「待人工」核对并登记 →" in buttons

    # 提交前必填项未满足：明确引导先在千牛补齐必填属性后按原范围重检，严禁提示等待回读或去待人工登记
    labels.clear()
    buttons.clear()
    ev_mandatory_pre = {"type": "attention", "error_type": "mandatory_fields", "action": "mandatory_fields", "submission_started": False, "run_id": "run-mand-1", "item_id": A, "message": "风格为必填项"}
    msg_mandatory = attention_message(ev_mandatory_pre, "real")
    assert "补齐必填属性" in msg_mandatory and "重新预检并运行" in msg_mandatory
    assert "等待回读" not in msg_mandatory and "登记已保存" not in msg_mandatory
    app._show_alert_action(ev_mandatory_pre)
    assert "已处理好，按原范围重新预检" in buttons
    assert "改为检查全部未完成" in buttons
    assert "去「待人工」核对并登记 →" not in buttons

    # 未携带 submission_started 字段时一律保守处理
    labels.clear()
    buttons.clear()
    ev_unknown = {"type": "attention", "error_type": "captcha", "item_id": A, "message": "需要验证码"}
    assert "重新预检并运行" not in attention_message(ev_unknown, "real")
    app._show_alert_action(ev_unknown)
    assert any("提交状态未明" in text for text in labels)
    assert "去「待人工」核对并登记 →" in buttons

    labels.clear()
    buttons.clear()
    app._show_alert_action({"type": "save_unknown", "item_id": B})
    assert any("已点过提交" in text for text in labels)
    assert "去「待人工」核对并登记 →" in buttons


def test_open_visual_report_sets_legacy_notice_when_unanchored():
    app = make_app()
    app.run_var = Var("run-legacy")
    app.open_visual_report(run_id="run-legacy", item_id=A)
    cb = app._send.call_args.args[1]
    cb({"path": "/tmp/visual_report.html", "anchored": False, "item_id": A})
    assert "已打开原批次画报顶部" in app.status.get()
    assert "无直达锚点" in app.status.get() and A in app.status.get()


def test_attention_guide_handles_pre_submit_unresolved_and_module_hold(monkeypatch):
    from toolbox.gui import app as app_module

    class FakeToolbarBtn:
        def __init__(self, name):
            self.name = name
            self.packed = True
            self.state = "normal"

        def pack_forget(self):
            self.packed = False

        def pack(self, **kw):
            self.packed = True
            self.pack_kw = kw

        def configure(self, **kw):
            if "state" in kw:
                self.state = kw["state"]

    app = make_app()
    button_calls = []
    monkeypatch.setattr(app_module.ttk, "Button", lambda parent, **kw: button_calls.append(kw) or Mock())
    app.attention_guide_frame = Mock()
    app.attention_guide_var = Var("")
    app.attention_guide_actions = SimpleNamespace(winfo_children=lambda: [])
    app.attention_tree = Mock()
    app.attention_resolve_btn = FakeToolbarBtn("resolve")
    app.attention_reset_btn = FakeToolbarBtn("reset")
    app.attention_refresh_btn = FakeToolbarBtn("refresh")
    app.run_var = Var("run-other")
    app.open_visual_report = Mock()
    app.resume_precheck = Mock()
    app.attention_by_id = {
        A: {"item_id": A, "pre_submit": True, "stage_unknown": False, "unresolved": False, "source_run_id": "run-pre", "modules": []},
        B: {"item_id": B, "pre_submit": False, "stage_unknown": False, "unresolved": True, "source_run_id": "run-origin", "modules": ["images_11"]},
        "123456789004": {"item_id": "123456789004", "pre_submit": False, "stage_unknown": False, "unresolved": True, "source_run_id": None, "modules": ["images_11"]},
        "123456789003": {"item_id": "123456789003", "pre_submit": False, "stage_unknown": False, "unresolved": False, "source_run_id": "run-mod", "modules": ["detail"]},
        "123456789011": {"item_id": "123456789011", "pre_submit": False, "stage_unknown": False, "unresolved": False, "source_run_id": None, "modules": ["detail"]},
        "123456789005": {"item_id": "123456789005", "pre_submit": True, "stage_unknown": False, "unresolved": False, "source_run_id": None, "modules": []},
        "123456789006": {"item_id": "123456789006", "pre_submit": False, "stage_unknown": True, "unresolved": False, "source_run_id": "run-unk", "modules": []},
        "123456789007": {"item_id": "123456789007", "pre_submit": False, "stage_unknown": True, "unresolved": False, "source_run_id": "run-unk2", "modules": ["images_11"]},
        "123456789012": {"item_id": "123456789012", "pre_submit": True, "error_type": "mandatory_fields", "stage_unknown": False, "unresolved": False, "source_run_id": "run-mand-1", "modules": []},
    }

    app.attention_tree.selection.return_value = []
    app._update_attention_guide()
    assert not app.attention_resolve_btn.packed and app.attention_resolve_btn.state == "disabled"
    assert not app.attention_reset_btn.packed and app.attention_reset_btn.state == "disabled"

    app.attention_tree.selection.return_value = [A]
    app._update_attention_guide()
    assert "无需登记结论" in app.attention_guide_var.get()
    assert [kw.get("text") for kw in button_calls] == ["已处理好，按原范围重新预检", "改为检查全部未完成"]
    assert not app.attention_resolve_btn.packed and app.attention_resolve_btn.state == "disabled"
    assert not app.attention_reset_btn.packed and app.attention_reset_btn.state == "disabled"
    button_calls[0]["command"]()
    app.resume_precheck.assert_called_once_with(source_run_id="run-pre", require_run_id=True)

    button_calls.clear()
    app.attention_tree.selection.return_value = ["123456789012"]
    app._update_attention_guide()
    assert "平台必填项" in app.attention_guide_var.get()
    assert [kw.get("text") for kw in button_calls] == ["复制宝贝 ID", "已处理好，按原范围重新预检", "改为检查全部未完成"]
    assert not app.attention_resolve_btn.packed and app.attention_resolve_btn.state == "disabled"
    assert not app.attention_reset_btn.packed and app.attention_reset_btn.state == "disabled"

    button_calls.clear()
    app.attention_tree.selection.return_value = ["123456789005"]
    app._update_attention_guide()
    assert [kw.get("text") for kw in button_calls] == ["改为检查全部未完成"]
    assert not app.attention_resolve_btn.packed and not app.attention_reset_btn.packed

    button_calls.clear()
    app.attention_tree.selection.return_value = [B]
    app._update_attention_guide()
    assert "千牛卖家后台核对" in app.attention_guide_var.get()
    assert "不含本次回读证据" in app.attention_guide_var.get()
    assert [kw.get("text") for kw in button_calls] == ["复制宝贝 ID", "去登记核查结论", "查看该批次辅助画报"]
    assert app.attention_resolve_btn.packed and app.attention_resolve_btn.state == "normal"
    assert not app.attention_reset_btn.packed and app.attention_reset_btn.state == "disabled"
    app._error.reset_mock()
    app.attention_action("reset")
    assert "禁止直接重置" in app._error.call_args.args[0]
    button_calls[-1]["command"]()
    app.open_visual_report.assert_called_once_with(run_id="run-origin", item_id=B)

    button_calls.clear()
    app.attention_tree.selection.return_value = ["123456789004"]
    app._update_attention_guide()
    assert [kw.get("text") for kw in button_calls] == ["复制宝贝 ID", "去登记核查结论"]
    assert app.attention_resolve_btn.packed and not app.attention_reset_btn.packed

    button_calls.clear()
    app.attention_tree.selection.return_value = ["123456789006"]
    app._update_attention_guide()
    assert "提交阶段未明" in app.attention_guide_var.get()
    assert [kw.get("text") for kw in button_calls] == ["复制宝贝 ID", "去登记核查结论", "查看该批次辅助画报"]
    assert app.attention_resolve_btn.packed and not app.attention_reset_btn.packed

    # stage_unknown 且缺 source_run_id 时：只保留「复制宝贝 ID」，固定工具栏也隐藏登记与重置入口
    app.attention_by_id["123456789008"] = {"item_id": "123456789008", "pre_submit": False, "stage_unknown": True, "unresolved": False, "source_run_id": None, "modules": ["images_11"]}
    button_calls.clear()
    app.attention_tree.selection.return_value = ["123456789008"]
    app._update_attention_guide()
    assert [kw.get("text") for kw in button_calls] == ["复制宝贝 ID"]
    assert not app.attention_resolve_btn.packed and app.attention_resolve_btn.state == "disabled"
    assert not app.attention_reset_btn.packed and app.attention_reset_btn.state == "disabled"
    app._error.reset_mock()
    app.attention_action("resolve")
    assert "缺少提交阶段标记与来源批次编号" in app._error.call_args.args[0]
    assert "重置" not in app._error.call_args.args[0]

    # 历史 stage_unknown 同时存在待人工模块时：可登记结论（弹窗会禁用已保存），但严禁直接重置
    button_calls.clear()
    app.attention_tree.selection.return_value = ["123456789007"]
    app._update_attention_guide()
    assert [kw.get("text") for kw in button_calls] == ["复制宝贝 ID", "去登记核查结论", "查看该批次辅助画报"]
    assert app.attention_resolve_btn.packed and not app.attention_reset_btn.packed
    app.attention_action("reset")
    assert "禁止直接重置" in app._error.call_args.args[0]
    app._error.reset_mock()
    app._idle = lambda: True
    app.manual_dialog("123456789007", "reset", ["images_11"])
    assert "不能直接重置" in app._error.call_args.args[0]

    button_calls.clear()
    app.attention_tree.selection.return_value = ["123456789003"]
    app._update_attention_guide()
    assert "去千牛处理后再重置" in app.attention_guide_var.get()
    assert [kw.get("text") for kw in button_calls] == ["复制宝贝 ID", "将模块重置为待办"]
    assert app.attention_resolve_btn.packed and app.attention_resolve_btn.state == "normal"
    assert app.attention_reset_btn.packed and app.attention_reset_btn.state == "normal"

    button_calls.clear()
    app.attention_tree.selection.return_value = ["123456789011"]
    app._update_attention_guide()
    assert not app.attention_resolve_btn.packed and app.attention_resolve_btn.state == "disabled"
    assert app.attention_reset_btn.packed and app.attention_reset_btn.state == "normal"


def test_manual_dialog_defaults_empty_outcome_and_pins_run_and_all_modules(monkeypatch):
    from toolbox.gui import app as app_module
    app = make_app()
    app.snapshot = {
        "tasks": [], "modules": [], "latest": [],
        "unresolved": {
            A: {
                "run_id": "run-origin",
                "expected_modules": [
                    {"module": "images_11", "fingerprint": "f1"},
                    {"module": "size_chart", "fingerprint": "f2"},
                    {"module": "video", "fingerprint": "f3"},
                ],
            }
        },
    }
    app.task_windows = []
    app._idle = lambda: True

    created_vars = []
    button_calls = []
    label_texts = []
    radio_calls = []

    class FakeText:
        def __init__(self, *a, **kw):
            self.content = ""

        def pack(self, **kw):
            pass

        def delete(self, *a):
            self.content = ""

        def insert(self, idx, text):
            self.content = text

        def get(self, *a):
            return self.content

    class FakeVar(Var):
        def __init__(self, value=None):
            super().__init__(value)
            created_vars.append(self)

    fake_text = FakeText()
    monkeypatch.setattr(app_module.tk, "Toplevel", lambda root: SimpleNamespace(title=lambda *a: None, geometry=lambda *a: None, destroy=lambda: None))
    monkeypatch.setattr(app_module.tk, "StringVar", FakeVar)
    monkeypatch.setattr(app_module.tk, "Text", lambda *a, **kw: fake_text)
    monkeypatch.setattr(app_module.tk, "Label", lambda *a, **kw: SimpleNamespace(pack=lambda **k: None))
    monkeypatch.setattr(app_module.ttk, "Frame", lambda *a, **kw: SimpleNamespace(pack=lambda **k: None))
    monkeypatch.setattr(app_module.ttk, "Label", lambda *a, **kw: label_texts.append(kw.get("text", "")) or SimpleNamespace(pack=lambda **k: None))
    monkeypatch.setattr(app_module.ttk, "Radiobutton", lambda *a, **kw: radio_calls.append(kw) or SimpleNamespace(pack=lambda **k: None))
    monkeypatch.setattr(app_module.ttk, "Button", lambda *a, **kw: button_calls.append(kw) or SimpleNamespace(pack=lambda **k: None))

    app.manual_dialog(A, "resolve", ["images_11"], source_run_id="run-origin")
    outcome_var = created_vars[1]
    assert outcome_var.get() == ""
    assert any("run-origin" in t for t in label_texts)
    assert any("1:1 主图、主图视频、商品尺寸表" in t for t in label_texts)
    assert any("上述全部模块" in (r.get("text") or "") for r in radio_calls)
    labels = [kw.get("text") for kw in button_calls]
    assert not any("画报" in text for text in labels)

    # 只填理由未选已保存/未保存时必须拦截，不能提交
    save_btn = next(kw for kw in button_calls if kw.get("text") == "登记")
    fake_text.content = "已核对说明"
    save_btn["command"]()
    errors_var = created_vars[2]
    assert "请选择已保存或未保存" in errors_var.get()
    app._send.assert_not_called()

    # 明确选中结论后提交，必须附带固定 source_run_id
    outcome_var.set("已保存")
    save_btn["command"]()
    assert app._send.call_args.args[0] == "resolve"
    assert app._send.call_args.kwargs == {
        "item_id": A,
        "outcome": "saved",
        "reason": "已核对说明",
        "source_run_id": "run-origin",
    }


def test_manual_dialog_uses_resolve_targets_for_partial_reset_and_disables_saved_when_uncertain(monkeypatch):
    from toolbox.gui import app as app_module

    app = make_app()
    app.task_windows = []
    app._idle = lambda: True

    created_vars = []
    button_calls = []
    label_texts = []
    radio_calls = []

    class FakeText:
        def __init__(self, *a, **kw):
            self.content = ""

        def pack(self, **kw):
            pass

        def delete(self, *a):
            self.content = ""

        def insert(self, idx, text):
            self.content = text

        def get(self, *a):
            return self.content

    class FakeVar(Var):
        def __init__(self, value=None):
            super().__init__(value)
            created_vars.append(self)

    fake_text = FakeText()
    monkeypatch.setattr(app_module.tk, "Toplevel", lambda root: SimpleNamespace(title=lambda *a: None, geometry=lambda *a: None, destroy=lambda: None))
    monkeypatch.setattr(app_module.tk, "StringVar", FakeVar)
    monkeypatch.setattr(app_module.tk, "Text", lambda *a, **kw: fake_text)
    monkeypatch.setattr(app_module.tk, "Label", lambda *a, **kw: SimpleNamespace(pack=lambda **k: None))
    monkeypatch.setattr(app_module.ttk, "Frame", lambda *a, **kw: SimpleNamespace(pack=lambda **k: None))
    monkeypatch.setattr(app_module.ttk, "Label", lambda *a, **kw: label_texts.append(kw.get("text", "")) or SimpleNamespace(pack=lambda **k: None))
    monkeypatch.setattr(app_module.ttk, "Radiobutton", lambda *a, **kw: radio_calls.append(kw) or SimpleNamespace(pack=lambda **k: None))
    monkeypatch.setattr(app_module.ttk, "Button", lambda *a, **kw: button_calls.append(kw) or SimpleNamespace(pack=lambda **k: None))

    # 1) mandatory_fields 部分重置后，弹窗必须从 resolve_targets 展示原批次全部模块并允许已保存
    app.snapshot = {
        "tasks": [], "modules": [], "latest": [], "unresolved": {},
        "resolve_targets": {
            A: {"run_id": "run-rej", "source_run_id": "run-rej", "module_names": ["images_11", "video"], "can_save": True},
            B: {"run_id": "run-unc", "source_run_id": None, "module_names": ["images_11"], "can_save": False},
        },
    }
    app.manual_dialog(A, "resolve", ["images_11"], source_run_id="run-rej")
    assert any("1:1 主图、主图视频" in t for t in label_texts)
    assert next(r for r in radio_calls if r.get("value") == "已保存")["state"] == "normal"

    # 2) 无源提交期望 (can_save=False) 时，「已保存」单选和快捷按钮必须禁用，且提交「已保存」被拦截
    created_vars.clear()
    button_calls.clear()
    label_texts.clear()
    radio_calls.clear()
    app.manual_dialog(B, "resolve", ["images_11"], source_run_id="run-unc")
    assert next(r for r in radio_calls if r.get("value") == "已保存")["state"] == "disabled"
    assert any("已禁用「已保存」" in t for t in label_texts)
    assert not any("全部已生效" in (b.get("text") or "") for b in button_calls)
    fake_text.content = "尝试误保存"
    created_vars[1].set("已保存")
    save_btn = next(kw for kw in button_calls if kw.get("text") == "登记")
    save_btn["command"]()
    assert "禁止登记「已保存」" in created_vars[2].get()
    app._send.assert_not_called()

    created_vars[1].set("未保存")
    save_btn["command"]()
    assert app._send.call_args.kwargs == {
        "item_id": B, "outcome": "not_saved", "reason": "尝试误保存", "source_run_id": "run-unc",
    }

    # 3) 哪怕仅在 snapshot["unknown_stage"] 且未刷新待人工页（attention_by_id 为空），从详情页直接点重置也必须拦截
    app.snapshot = {
        "tasks": [], "modules": [], "latest": [], "unresolved": {},
        "unknown_stage": {"123456789009": {"run_id": "run-unk-snap", "status": "attention", "error_type": "captcha"}},
        "resolve_targets": {
            "123456789009": {"run_id": "run-unk-snap", "module_names": ["images_11"], "can_save": True, "stage_unknown": True},
        },
    }
    app.attention_by_id = {}
    app._error.reset_mock()
    app.manual_dialog("123456789009", "reset", ["images_11"])
    assert "不能直接重置" in app._error.call_args.args[0]

    # 4) stage_unknown 打开 resolve 弹窗时强制禁用「已保存」且提示与缺批次报错均不得引导去重置
    created_vars.clear(); button_calls.clear(); label_texts.clear(); radio_calls.clear()
    app.manual_dialog("123456789009", "resolve", ["images_11"], source_run_id=None)
    assert next(r for r in radio_calls if r.get("value") == "已保存")["state"] == "disabled"
    assert any("禁止直接重置" in t for t in label_texts)
    assert not any("将模块重置为待办" in t for t in label_texts)
    created_vars.clear(); button_calls.clear(); label_texts.clear(); radio_calls.clear()
    app.snapshot["resolve_targets"]["123456789009"]["run_id"] = None
    app.snapshot["unknown_stage"]["123456789009"]["run_id"] = None
    app.manual_dialog("123456789009", "resolve", ["images_11"], source_run_id=None)
    fake_text.content = "尝试无批次未保存"
    created_vars[1].set("未保存")
    next(kw for kw in button_calls if kw.get("text") == "登记")["command"]()
    assert "缺少明确的核查批次编号" in created_vars[2].get()
    assert "重置" not in created_vars[2].get()

    # 5) 回退路径遇到历史混合 expected_modules 数组时完整列出模块且禁用「已保存」
    created_vars.clear(); button_calls.clear(); label_texts.clear(); radio_calls.clear()
    app.snapshot = {
        "tasks": [], "modules": [], "latest": [], "unknown_stage": {},
        "unresolved": {"123456789010": {"run_id": "run-mix", "expected_modules": [{"module": "images_11", "fingerprint": "f1"}, "detail"]}},
    }
    app.manual_dialog("123456789010", "resolve", ["images_11"], source_run_id="run-mix")
    assert any("1:1 主图、详情页图片" in t for t in label_texts)
    assert next(r for r in radio_calls if r.get("value") == "已保存")["state"] == "disabled"
