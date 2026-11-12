"""Task management native cases, always launched in isolated subprocesses."""
from pathlib import Path
import runpy
_support = runpy.run_path(str(Path(__file__).with_name("_review_weight_native.py")))
reviewer, candidate = _support["reviewer"], _support["candidate"]


def test_review_delete_cancel_then_confirm_ignores_late_ocr(reviewer, monkeypatch):
    from tkinter import messagebox
    root, win, service, state, reads = reviewer
    win._candidates([{"item_id": "1"}, {"item_id": "2"}], None)
    win._ocr_loaded("1", win.ocr_generations["1"], candidate(), None)
    win.current = "1"
    old = win.drafts["1"]
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: False)
    count = len(service.calls)
    win.delete_button.invoke()
    assert len(service.calls) == count and win.drafts["1"] is old
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    win.delete_button.invoke()
    assert service.calls[-1][0:2] == ("delete", {"item_ids": ["1"]})
    service.calls[-1][2].set_result({"removed": 1}); win._poll()
    assert "1" not in win.ids and not win.tree.exists("1")
    late_generation = win.ocr_generations["2"]
    win.remove_tasks(["2"])
    win._ocr_loaded("2", late_generation, candidate("2"), None)
    assert not win.ids and not win.drafts


def test_main_delete_open_reviewer_and_save_error_recovery_notice(reviewer, monkeypatch):
    from unittest.mock import Mock
    from tkinter import messagebox
    from toolbox.gui.app import ToolboxApp
    root, win, service, state, reads = reviewer
    win._candidates([{"item_id": "1"}], None)
    generation = win.ocr_generations["1"]
    app = ToolboxApp.__new__(ToolboxApp)
    app.root = root; app.running = False; app.review_window = win
    app.selected_ids = lambda: ["1"]; app._changed = Mock()
    app._send = Mock(); app._error = Mock()
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    app.delete_tasks(); assert win.saving
    app._send.call_args.args[1]({"removed": 1})
    win._ocr_loaded("1", generation, candidate(), None)
    assert not win.saving and not win.ids and not win.drafts
    # Saved callback error explicitly names the required reopen path.
    win._saved("1", 0, ValueError("保存期间尺码截图发生变化"))
    assert "关闭后重新打开审核" in win.message.get()


def _kept_ocr_delete(reviewer, monkeypatch, fail=False, finish_first=True):
    from unittest.mock import Mock
    from queue import Queue
    from tkinter import messagebox
    from toolbox.gui.app import ToolboxApp
    root, win, service, state, reads = reviewer
    win._candidates([{"item_id": "1"}, {"item_id": "2"}], None)
    win.current = "1"
    generation = win.ocr_generations["1"]
    app = ToolboxApp.__new__(ToolboxApp)
    app.root = root; app.running = False; app.review_window = win
    app.selected_ids = lambda: ["2"]; app._changed = Mock(); app._error = Mock()
    app.service = service; service.events = Queue(); app.pending = []; app.closing = False
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    app.delete_tasks()
    future = service.calls[-1][2]
    assert win.saving
    if finish_first:
        win._ocr_loaded("1", generation, candidate(), None)
        assert all(entry.cget("state") == "disabled" for entry in win.entries)
    if fail:
        future.set_exception(ValueError("未解决提交意图"))
    else:
        future.set_result({"removed": 1})
    app._poll()
    root.after_cancel(app.poll_id)
    assert not win.saving
    assert win.current == "1"
    assert ("2" in win.ids) is fail
    if not finish_first:
        assert str(win.approve_button.cget("state")) == "disabled"
        win._ocr_loaded("1", generation, candidate(), None)
    assert win.entries and all(entry.cget("state") == "normal" for entry in win.entries)
    assert str(win.approve_button.cget("state")) == "normal"
    assert str(win.reload_button.cget("state")) == "normal"


def test_kept_ocr_finished_before_other_task_delete_refreshes_controls(reviewer, monkeypatch):
    _kept_ocr_delete(reviewer, monkeypatch)


def test_delete_rejection_refreshes_kept_ocr_controls(reviewer, monkeypatch):
    _kept_ocr_delete(reviewer, monkeypatch, fail=True)


def test_delete_release_keeps_ongoing_ocr_busy(reviewer, monkeypatch):
    _kept_ocr_delete(reviewer, monkeypatch, finish_first=False)


def test_reviewer_delete_rejection_refreshes_finished_ocr_controls(reviewer, monkeypatch):
    from tkinter import messagebox
    root, win, service, state, reads = reviewer
    win._candidates([{"item_id": "1"}], None)
    win.current = "1"; generation = win.ocr_generations["1"]
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    win.delete_current(); future = service.calls[-1][2]
    win._ocr_loaded("1", generation, candidate(), None)
    assert all(entry.cget("state") == "disabled" for entry in win.entries)
    future.set_exception(ValueError("未解决提交意图")); win._poll()
    assert not win.saving and "1" in win.ids
    assert all(entry.cget("state") == "normal" for entry in win.entries)
    assert str(win.approve_button.cget("state")) == "normal"
