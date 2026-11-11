"""主窗口的运行、报告与关闭桥接；只替换控件表面，不创建 Tk。"""
from concurrent.futures import Future
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from toolbox.engine.plan import PlanError, default_plan
from toolbox.gui.app import ToolboxApp


class Var:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class Root:
    def __init__(self):
        self.geometry_value = "1280x820+12+34"
        self.destroyed = False
        self.callbacks = []

    def geometry(self, value=None):
        if value is not None:
            self.geometry_value = value
        return self.geometry_value

    def after(self, milliseconds, callback):
        self.callbacks.append((milliseconds, callback))
        return str(len(self.callbacks))

    def destroy(self):
        self.destroyed = True


class Service:
    def __init__(self):
        self.events = Queue()
        self.calls = []
        self.futures = []
        self.closing = Future()
        self.is_closed = False

    def submit(self, command, **kwargs):
        future = Future()
        self.calls.append((command, kwargs))
        self.futures.append(future)
        return future

    def close(self):
        self.calls.append(("close", {}))
        return self.closing


class Window:
    def __init__(self):
        self.destroyed = False

    def destroy(self):
        self.destroyed = True


class Log:
    def __init__(self):
        self.lines = []

    def configure(self, **kwargs):
        pass

    def insert(self, where, text):
        self.lines.append(text)

    def index(self, where):
        return "{}.0".format(len(self.lines) + 1)

    def delete(self, *args):
        pass

    def see(self, where):
        pass


@pytest.fixture
def app(monkeypatch):
    value = ToolboxApp.__new__(ToolboxApp)
    value.root = Root()
    value.service = Service()
    value.pending = []
    value.reader = SimpleNamespace(close=lambda: None)
    value.settings = {"driver": "fake", "plan": default_plan()}
    value.last_root = "/素材/根目录"
    value.running = False
    value.closing = False
    value.close_future = None
    value.close_settings_future = None
    value.confirm_window = None
    value.confirm_request_id = None
    value.review_window = None
    value.status = Var()
    value.progress_var = Var()
    value.countdown_var = Var()
    value.alert_var = Var()
    value.alert_label = Mock()
    value.run_controls = object()
    value.summary_var = Var()
    value.run_var = Var()
    value.run_log = Log()
    value.errors = []
    value._error = value.errors.append
    value._plan = lambda **kwargs: default_plan()
    value.refresh = lambda: None
    value.current_run = None
    value.report_path = None
    value.processed = set()
    value.run_total = 0
    monkeypatch.setattr("toolbox.gui.app.messagebox.showwarning", lambda *args, **kwargs: None)
    return value


def test_settings_finish_before_close_then_wait_for_safe_shutdown(app):
    app.request_close()
    assert app.closing
    assert [name for name, args in app.service.calls] == ["settings_save"]
    settings = app.service.calls[0][1]["settings"]
    assert settings["geometry"] == "1280x820+12+34"
    assert settings["material_root"] == "/素材/根目录"
    assert settings["plan"] == default_plan()
    app._poll()
    assert [name for name, args in app.service.calls] == ["settings_save"]
    assert not app.root.destroyed
    app.close_settings_future.set_result(settings)
    app._poll()
    assert [name for name, args in app.service.calls] == ["settings_save", "close"]
    assert not app.root.destroyed
    app.service.closing.set_result(None)
    app._poll()
    assert app.root.destroyed


def test_running_close_cancel_does_not_stop_or_write_settings(app, monkeypatch):
    app.running = True
    monkeypatch.setattr("toolbox.gui.app.messagebox.askyesno", lambda *args, **kwargs: False)
    app.request_close()
    assert app.running and not app.closing
    assert app.service.calls == []
    assert not app.root.destroyed


def test_confirmed_running_close_dismisses_prompt_and_waits(app, monkeypatch):
    app.running = True
    window = Window()
    app.confirm_window, app.confirm_request_id = window, "pending-1"
    monkeypatch.setattr("toolbox.gui.app.messagebox.askyesno", lambda *args, **kwargs: True)
    app.request_close()
    assert window.destroyed
    assert app.confirm_window is None and app.confirm_request_id is None
    app.close_settings_future.set_result({})
    app._poll()
    assert app.service.calls[-1][0] == "close"
    assert app.running and not app.root.destroyed
    # 模拟后端直到提交确认、回读结束才完成关闭 Future。
    app.service.closing.set_result(None)
    app._poll()
    assert app.root.destroyed


def test_settings_error_does_not_skip_backend_safe_close(app):
    app.request_close()
    app.close_settings_future.set_exception(OSError("设置目录不可写"))
    app._poll()
    assert app.service.calls[-1][0] == "close"
    assert not app.root.destroyed
    app.service.closing.set_result(None)
    app._poll()
    assert app.root.destroyed


def test_failed_shutdown_after_thread_ended_can_close_window(app):
    app.request_close()
    app.close_settings_future.set_result({})
    app._poll()
    app.service.is_closed = True
    app.service.closing.set_exception(RuntimeError("后台最终清理异常"))
    app._poll()
    assert app.root.destroyed


def test_review_window_may_decline_close_without_stopping_engine(app):
    review = SimpleNamespace(closed=False, close=lambda: None)
    app.review_window = review
    app.request_close()
    assert not app.closing and app.service.calls == []


def test_late_confirmation_does_not_reopen_when_closing_or_finished(app):
    seen = []
    app._confirmation = seen.append
    app.running = True
    app.closing = True
    app._event({"type": "confirmation", "request_id": "late", "evidence": {}})
    assert seen == []
    assert app.status.get() == ""
    app.closing = False
    app.running = False
    app._event({"type": "confirmation", "request_id": "late", "evidence": {}})
    assert seen == []
    assert app.status.get() == ""
    app.running = True
    app._event({"type": "confirmation", "request_id": "current", "evidence": {}})
    assert seen[0]["request_id"] == "current"
    active = Window()
    app.confirm_window, app.confirm_request_id = active, "current"
    app._event({"type": "confirmation_closed", "request_id": "old"})
    assert not active.destroyed
    app._event({"type": "confirmation_closed", "request_id": "current"})
    assert active.destroyed and app.confirm_request_id is None


def test_report_export_uses_returned_path_and_empty_selection_is_explicit(app):
    app.export_report()
    assert app.errors and app.service.calls == []
    app.run_var.set("run-123")
    app.export_report()
    assert app.service.calls[-1] == ("export", {"run_id": "run-123"})
    app.service.futures[-1].set_result({"path": "/数据/reports/run-123.xlsx", "run_id": "run-123"})
    app._poll()
    assert app.report_path == "/数据/reports/run-123.xlsx"
    app.open_path(app.report_path)
    assert app.service.calls[-1] == ("open_path", {"path": app.report_path})


def test_finished_run_shows_result_and_clears_confirmation(app):
    app.running = True
    app.run_total = 2
    prompt = Window()
    app.confirm_window, app.confirm_request_id = prompt, "current"
    result = {"run_id": "run-end", "status": "stopped", "reason": "用户停止",
              "report_path": "/数据/runs/run-end/report.xlsx",
              "items": [{"item_id": "123456789", "status": "done"}]}
    app._finished(result)
    assert not app.running and prompt.destroyed and app.confirm_request_id is None
    assert app.report_path == result["report_path"]
    assert "完成 1" in app.summary_var.get() and "用户停止" in app.summary_var.get()
    assert "1 / 2" in app.progress_var.get()
    app._event({"type": "run_finished", "result": result})
    assert "本批中途停止（用户停止）" in app.run_log.lines[-1]
    assert "report_path" not in app.run_log.lines[-1]


def test_restore_settings_preserves_last_plan_geometry_and_root(app):
    restored = []
    app._load_form = restored.append
    plan = default_plan()
    plan["name"] = "上次方案"
    app._restore_settings({"material_root": "D:/素材", "geometry": "1100x700", "plan": plan})
    assert app.last_root == "D:/素材"
    assert app.root.geometry() == "1100x700"
    assert restored == [plan]


def test_bad_saved_plan_really_restores_default(app):
    loaded = []

    def load(value):
        if value == {"bad": True}:
            raise PlanError(["无效方案"])
        loaded.append(value)

    app._load_form = load
    app._restore_settings({"plan": {"bad": True}})
    assert loaded == [default_plan()]
    assert "已使用默认方案" in app.status.get()


def test_bad_event_does_not_disable_close_polling(app):
    app.service.events.put({"type": "bad"})
    app._event = lambda event: (_ for _ in ()).throw(ValueError("显示事件格式不合格"))
    app._poll()
    assert str(app.errors[-1]) == "显示事件格式不合格"
    assert app.root.callbacks


def test_run_status_tracks_events_and_preserves_safe_close_message(app):
    for event, expected in [
        ({"type": "run_started", "total": 1}, "已开始"),
        ({"type": "paused", "result": "paused"}, "已暂停"),
        ({"type": "resumed", "result": "running"}, "已继续"),
        ({"type": "attention", "message": "模拟验证码"}, "需要人工"),
    ]:
        app._event(event)
        assert expected in app.status.get()
    assert "模拟验证码" in app.alert_var.get()
    app.alert_label.pack.assert_called_with(fill="x", before=app.run_controls)
    app._set_alert("")
    app.alert_label.pack_forget.assert_called_once()
    app.closing = True
    app.status.set("正在等待安全收尾后退出…")
    result = {"run_id": "safe-end", "status": "stopped", "reason": "用户停止", "items": []}
    app._finished(result)
    app._event({"type": "run_finished", "result": result})
    assert app.status.get() == "正在等待安全收尾后退出…"


def test_event_log_groups_empty_modules_and_never_displays_internal_fields(app):
    base = {"run_id": "test", "item_id": "123456789", "time": "2026-11-12T10:20:30.123456"}
    app._event(dict(base, type="item_start", result="running"))
    for module in ("video", "sku_images", "size_chart"):
        app._event(dict(base, type="module_result", module=module, result="no_material", action="precheck"))
    app._event(dict(base, type="module_start", module="images_11", action="read_current"))
    log = "".join(app.run_log.lines)
    assert log.count("无素材跳过：") == 1
    assert "主图视频、SKU 图片、商品尺寸表" in log
    assert "10:20:30" in log and "开始处理1:1 主图" in log
    for internal in ("T10", "123456\n", "item_start", "module_start", "no_material", "read_current", "running"):
        assert internal not in log


def test_control_request_waits_for_safe_point_without_claiming_already_paused(app):
    app.running = True
    app._control_run("pause")
    assert app.service.calls[-1] == ("pause", {})
    app.service.futures[-1].set_result(None)
    app._poll()
    assert app.status.get() == "已请求暂停，等待安全位置生效。"
    app._event({"type": "paused"})
    assert app.status.get() == "已暂停，等待继续。"


def test_history_report_uses_item_counts_instead_of_batch_failed_label(app):
    result = {"status": "failed", "items": [{"status": "done"}, {"status": "invalid"}]}
    app.runs_by_id = {"old": {"status": "failed", "report_path": "/reports/old.xlsx"}}
    app.run_var.set("old")
    app.reader = SimpleNamespace(run_result=lambda run_id: result)
    app.select_report()
    assert app.report_path == "/reports/old.xlsx"
    assert app.summary_var.get() == "本批结束：完成 1 个；素材不合格未处理 1 个。"


def test_fast_batch_pending_events_cannot_leave_progress_looking_active(app):
    app.run_total = 1
    result = {"run_id": "fast", "status": "completed", "items": [{"item_id": "123456789", "status": "done"}]}
    # Future可能先于队列排空而完成，与_poll实际处理顺序相同。
    app._finished(result)
    app._event({"type": "run_started", "total": 1, "item_ids": ["123456789"]})
    app._event({"type": "item_start", "item_id": "123456789", "result": "running"})
    app._event({"type": "module_start", "item_id": "123456789", "module": "images_11"})
    app._event({"type": "run_finished", "result": result})
    assert app.progress_var.get() == "本批结束 · 已记录 1 / 1 个链接"
    assert app.status.get() == "本批结束：完成 1 个。"
