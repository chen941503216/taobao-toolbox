"""Review models can be checked without creating a Tk window or running OCR."""
from concurrent.futures import Future

import pytest

from toolbox.gui.review import ReviewDraft, ReviewWindow, chart_errors


def draft(approved=False):
    return ReviewDraft.from_result({
        "item_id": "1234567890123", "screenshot_sha256": "a" * 64,
        "headers": ["尺寸", "衣长"], "rows": [["S", "60"], ["M", "62"]],
        "suspicious_cells": [[0, 1], [-1, 1]], "approved": approved,
    })


def test_review_model_preserves_manual_text_and_suspicious_cells():
    model = draft()
    assert model.suspects == {(0, 1), (-1, 1)}
    model.set_cell(0, 1, "150-155")
    payload = model.approval_payload()
    assert payload["rows"][0][1] == "150-155"
    assert not model.approved
    payload["rows"][0][1] = "overwrite"
    assert model.rows[0][1] == "150-155"


@pytest.mark.parametrize("headers,rows,reason", [
    (["尺码", "衣长"], [["S", "60"]], "第一列"),
    (["尺寸", "length"], [["S", "60"]], "仅中文"),
    (["尺寸", "衣服的总长度"], [["S", "60"]], "最多4字"),
    (["尺寸", "衣长", "衣长"], [["S", "60", "60"]], "重复"),
    (["尺寸", "衣长"], [["S", "60"], ["S", "61"]], "重复"),
    (["尺寸", "衣长"], [[" ", "60"]], "为空"),
    (["尺寸", "衣长"], [[" S", "60"]], "空白"),
    (["尺寸", "衣长"], [["S"]], "列数"),
])
def test_review_validation_blocks_invalid_headers_and_sizes(headers, rows, reason):
    errors = chart_errors(headers, rows)
    assert any(reason in error for error in errors)
    model = draft()
    model.headers, model.rows = headers, rows
    with pytest.raises(ValueError, match=reason):
        model.approval_payload()


def test_review_changed_approved_content_requires_another_approval():
    model = draft(True)
    assert not model.set_cell(0, 1, "60")
    assert model.approved
    assert model.set_cell(0, 1, "61")
    assert model.modified and not model.approved
    assert model.mark_saved(model.revision)
    assert model.approved and not model.modified
    model.set_cell(-1, 1, "胸围")
    assert not model.approved


def test_late_save_response_does_not_approve_new_edits():
    model = draft()
    revision = model.revision
    model.set_cell(0, 1, "61")
    assert not model.mark_saved(revision)
    assert not model.approved
    assert model.modified


def test_review_structure_edits_need_reapproval_and_keep_alignment():
    model = draft(True)
    model.add_column()
    assert not model.approved
    assert all(len(row) == len(model.headers) for row in model.rows)
    model.set_cell(-1, 2, "胸围")
    model.add_row()
    model.set_cell(2, 0, "L")
    assert not chart_errors(model.headers, model.rows)
    model.remove_last_column()
    model.remove_last_row()
    assert model.headers == ["尺寸", "衣长"]
    assert model.rows == [["S", "60"], ["M", "62"]]


def test_review_missing_screenshot_identity_cannot_be_saved():
    model = draft()
    model.screenshot_sha256 = ""
    with pytest.raises(ValueError, match="截图指纹"):
        model.approval_payload()


class Value:
    def __init__(self):
        self.value = None

    def set(self, value):
        self.value = value


class Service:
    def __init__(self):
        self.calls = []

    def submit(self, command, **kwargs):
        self.calls.append((command, kwargs))
        return Future()


def test_first_edit_requests_invalidation_without_writing_or_running_ocr():
    window = ReviewWindow.__new__(ReviewWindow)
    window.service = Service()
    window.pending = []
    window.invalidating = set()
    model = draft(True)
    window._ensure_invalidated(model, True)
    window._ensure_invalidated(model, True)
    assert window.service.calls == [("invalidate_review", {
        "item_id": "1234567890123", "screenshot_sha256": "a" * 64,
    })]
    assert len(window.pending) == 1


def test_invalidation_failure_remains_visible_and_blocks_approval():
    window = ReviewWindow.__new__(ReviewWindow)
    window.invalidating = {"1234567890123"}
    window.invalidated = set()
    window.invalidate_errors = {}
    window.message = Value()
    window._invalidated("1234567890123", ValueError("截图已变化"))
    assert window.invalidate_errors == {"1234567890123": "截图已变化"}
    assert "请勿运行" in window.message.value
    window.current = "1234567890123"
    window.saving = False
    window.drafts = {window.current: draft()}
    window.service = Service()
    window.approve()
    assert not window.service.calls
    assert "关闭后重新打开" in window.message.value


def test_only_latest_ocr_result_can_replace_the_review_draft():
    window = ReviewWindow.__new__(ReviewWindow)
    window.closed = False
    window.ocr_generations = {}
    requests, applied = [], []
    window._submit = lambda command, callback, **kwargs: requests.append((command, callback, kwargs))
    window._loaded = lambda item_id, result, error: applied.append((item_id, result, error))
    key = "1234567890123"
    window._request_ocr(key)
    window._request_ocr(key, force_ocr=True)
    assert [request[2]["force_ocr"] for request in requests] == [False, True]
    requests[1][1]({"rows": [["M", "已手工核对"]]}, None)
    requests[0][1]({"rows": [["S", "旧识别"]]}, None)
    requests[0][1](None, ValueError("旧请求的错误"))
    assert applied == [(key, {"rows": [["M", "已手工核对"]], "approved": False}, None)]


def test_late_ocr_after_window_close_has_no_widget_or_review_effect():
    window = ReviewWindow.__new__(ReviewWindow)
    key = "1234567890123"
    window.closed = True
    window.ocr_generations = {key: 1}
    calls = []
    window._loaded = lambda *args: calls.append(args)
    window._ocr_loaded(key, 1, {"rows": [["S", "60"]]}, None)
    assert calls == []


class Tree:
    def item(self, *args, **kwargs):
        pass

    def selection_set(self, *args):
        pass


def review_window():
    window = ReviewWindow.__new__(ReviewWindow)
    window.closed = False
    window.saving = False
    window.current = "1234567890123"
    window.drafts = {window.current: draft(True)}
    window.results = {window.current: {"preview_png": b"old"}}
    window.ocr_generations = {}
    window.ocr_requests = {}
    window.invalidating = set()
    window.invalidated = set()
    window.invalidate_errors = {}
    window.pending = []
    window.service = Service()
    window.message = Value()
    window.tree = Tree()
    window.on_saved = None
    window._render = lambda: None
    window._rendering = False
    return window


def resolve_next(window, result=None, error=None):
    future, callback = window.pending.pop(0)
    if error:
        future.set_exception(error)
    else:
        future.set_result(result)
    try:
        result, error = future.result(), None
    except Exception as exc:
        result, error = None, exc
    callback(result, error)


def test_reload_preserves_old_draft_until_invalidation_then_matching_success():
    window = review_window()
    key = window.current
    old, preview = window.drafts[key], window.results[key]
    old.undo_stack.append("undo")
    window.reload_current()
    assert window.drafts[key] is old and window.results[key] is preview
    assert [c[0] for c in window.service.calls] == ["invalidate_review"]
    resolve_next(window, {"source_changed": False})
    assert not old.approved
    assert [c[0] for c in window.service.calls] == ["invalidate_review", "ocr"]
    window._edit(key, 0, 1, "99")
    assert old.rows[0][1] == "60"
    window.reload_current()
    assert len(window.service.calls) == 2
    resolve_next(window, error=RuntimeError("ocr failed"))
    assert window.drafts[key] is old and window.results[key] is preview
    assert old.undo_stack == ["undo"] and not old.approved


def test_reload_invalidation_failure_never_starts_ocr_or_clears_error():
    window = review_window()
    old = window.drafts[window.current]
    window.reload_current()
    resolve_next(window, error=OSError("disk full"))
    assert len(window.service.calls) == 1
    assert window.drafts[window.current] is old
    assert "disk full" in window.invalidate_errors[window.current]
    window._loaded(window.current, {"item_id": window.current, "screenshot_sha256": "a",
                                   "headers": ["尺寸", "衣长"], "rows": [["S", "62"]]}, None)
    assert "disk full" in window.invalidate_errors[window.current]


def test_ocr_revision_and_identity_guard_and_switch():
    window = review_window()
    key = window.current
    old = window.drafts[key]
    window._request_ocr(key, force_ocr=True)
    old.set_cell(0, 1, "61")
    resolve_next(window, {"item_id": key, "screenshot_sha256": "b", "headers": old.headers, "rows": [["S", "70"]]})
    assert window.drafts[key] is old
    window._request_ocr(key, force_ocr=True)
    window.current = "another-item"
    resolve_next(window, {"item_id": key, "screenshot_sha256": "b", "headers": old.headers, "rows": [["S", "70"]], "approved": True})
    assert window.current == "another-item"
    assert window.drafts[key].rows == [["S", "70"]]
    assert window.drafts[key].modified and not window.drafts[key].approved
    assert window.drafts[key].undo_stack == []


def test_processing_metadata_is_copied_through_draft():
    result = {"item_id": "123", "screenshot_sha256": "a", "headers": ["尺寸", "体重"],
              "rows": [["S", "50"]], "processing": {"version": 1, "crop_box": [1, 2, 20, 30], "weight_jin_to_kg": True}}
    model = ReviewDraft.from_result(result)
    payload = model.approval_payload()
    payload["processing"]["crop_box"][0] = 9
    assert model.processing["crop_box"][0] == 1
    assert draft().processing is None


@pytest.mark.parametrize("failure", [RuntimeError("failed"), __import__("concurrent.futures").futures.CancelledError()])
def test_reload_failed_candidate_preserves_preview_metadata_and_undo(failure):
    window = review_window()
    key = window.current
    old = window.drafts[key]
    old.processing = {"version": 1, "crop_box": [1, 1, 20, 20], "weight_jin_to_kg": True}
    old.undo_stack.append("saved deletion")
    preview = window.results[key]
    window.reload_current()
    resolve_next(window, {"source_changed": True})
    resolve_next(window, error=failure)
    assert window.drafts[key] is old and window.results[key] is preview
    assert old.processing["crop_box"] == [1, 1, 20, 20]
    assert old.undo_stack == ["saved deletion"] and not old.approved
    assert not window._busy(key)


def test_reload_confirmation_cancel_changes_nothing(monkeypatch):
    from tkinter import messagebox
    window = review_window()
    window.window = object()
    old = window.drafts[window.current]
    old.set_cell(0, 1, "61")
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: False)
    window.reload_current()
    assert not window.service.calls and not window.ocr_generations
    assert window.drafts[window.current] is old and old.rows[0][1] == "61"


def test_wrong_item_candidate_is_rejected():
    window = review_window()
    old = window.drafts[window.current]
    window._request_ocr(window.current, force_ocr=True)
    resolve_next(window, {"item_id": "other", "rows": []})
    assert window.drafts[window.current] is old
    assert "身份不匹配" in window.message.value


def test_two_items_return_in_reverse_order_keep_own_drafts():
    window = review_window()
    first = window.current
    second = "1234567899999"
    window._request_ocr(first, force_ocr=True)
    window._request_ocr(second)
    initial_callback = window.pending.pop(0)
    resolve_next(window, {"item_id": second, "screenshot_sha256": "b", "headers": ["尺寸", "衣长"], "rows": [["M", "70"]]})
    window.pending.append(initial_callback)
    resolve_next(window, {"item_id": first, "screenshot_sha256": "a", "headers": ["尺寸", "衣长"], "rows": [["S", "60"]]})
    assert window.drafts[first].rows == [["S", "60"]]
    assert window.drafts[second].rows == [["M", "70"]]



def test_reload_passes_observed_identity_and_refreshes_after_invalidation():
    window = review_window()
    key = window.current
    old = window.drafts[key]
    old.review_identity = {"sha256": "observed-old-review"}
    window.reload_current()
    assert window.service.calls[0][1]["review_identity"] == old.review_identity
    resolve_next(window, {"source_changed": True, "review_identity": {"sha256": "invalidated-review"}})
    assert old.review_identity == {"sha256": "invalidated-review"}
    resolve_next(window, error=RuntimeError("OCR failure"))
    window.reload_current()
    assert window.service.calls[-1][1]["review_identity"] == {"sha256": "invalidated-review"}


def test_from_result_copies_observed_review_identity():
    identity = {"sha256": "observed"}
    model = ReviewDraft.from_result({"item_id": "123", "screenshot_sha256": "a",
        "headers": ["尺寸", "衣长"], "rows": [["S", "60"]], "review_identity": identity})
    identity["sha256"] = "changed"
    assert model.review_identity == {"sha256": "observed"}


def test_delete_and_undo_keep_later_edits_and_suspects():
    model = draft(True)
    model.add_column()
    model.set_cell(-1, 2, "胸围")
    model.set_cell(0, 2, "90")
    model.suspects.add((1, 2))
    model.delete_column(1)
    model.delete_row(1)
    model.set_cell(0, 1, "91")
    model.undo_delete()
    model.undo_delete()
    assert model.rows == [["S", "60", "91"], ["M", "62", ""]]
    assert model.suspects == {(0, 1), (-1, 1), (1, 2)}
    assert not model.approved and model.modified
    assert model.undo_stack == []
    revision = model.revision
    assert model.undo_delete() is False
    assert model.revision == revision


def test_dimension_column_protected_and_temporary_empty_draft_not_approvable():
    model = draft(True)
    with pytest.raises(ValueError, match="尺寸"):
        model.delete_column(0)
    assert model.approved and model.revision == 0 and not model.undo_stack
    model.delete_column(1)
    assert model.headers == ["尺寸"]
    with pytest.raises(ValueError):
        model.approval_payload()
    model.undo_delete()
    model.delete_row(1)
    model.delete_row(0)
    assert model.rows == []
    with pytest.raises(ValueError):
        model.approval_payload()
    model.undo_delete()
    assert model.rows == [["S", "60"]]


@pytest.mark.parametrize("method", ["add_row", "add_column"])
def test_add_structure_clears_undo_but_cell_edit_keeps_it(method):
    model = draft()
    model.remove_last_row()
    assert len(model.undo_stack) == 1
    model.set_cell(0, 1, "61")
    assert len(model.undo_stack) == 1
    getattr(model, method)()
    assert model.undo_stack == []


def test_legacy_deletes_share_same_lifo_stack():
    model = draft()
    model.remove_last_row()
    model.remove_last_column()
    model.undo_delete()
    model.undo_delete()
    assert model.rows == draft().rows and model.headers == draft().headers
    model.remove_last_column()
    with pytest.raises(ValueError, match="尺寸"):
        model.remove_last_column()


@pytest.mark.parametrize("method", ["delete_row", "delete_column", "remove_last_row", "remove_last_column"])
def test_delete_confirmation_cancel_leaves_review_unchanged(monkeypatch, method):
    from tkinter import messagebox
    window = review_window()
    window.window = object()
    window._select_cell(window.current, 0, 1)
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: False)
    window._structure(method)
    model = window.drafts[window.current]
    assert model.approved and model.revision == 0 and not model.undo_stack
    assert model.rows == draft().rows and model.headers == draft().headers
    assert not window.service.calls


def test_selected_delete_invalidates_and_undo_is_per_item(monkeypatch):
    from tkinter import messagebox
    window = review_window()
    window.window = object()
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    key = window.current
    window._select_cell(key, 0, 1)
    window._structure("delete_row")
    assert window.drafts[key].rows == [["M", "62"]]
    assert window.service.calls[0][0] == "invalidate_review"
    window._structure("undo_delete")  # invalidating, therefore blocked
    assert len(window.drafts[key].undo_stack) == 1
    resolve_next(window, {})
    window.current = "other"
    window.drafts["other"] = draft()
    window.drafts["other"].item_id = "other"
    window._structure("undo_delete")
    assert len(window.drafts[key].undo_stack) == 1
    window.current = key
    window._structure("undo_delete")
    assert window.drafts[key].rows == draft().rows
    assert window.drafts[key].revision == 2


def test_selection_required_protected_column_and_add_notice(monkeypatch):
    from tkinter import messagebox
    window = review_window()
    window.window = object()
    confirmations = []
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: confirmations.append(a) or True)
    window._structure("delete_row")
    assert "选中" in window.message.value and not confirmations
    window._select_cell(window.current, -1, 0)
    window._structure("delete_row")
    window._structure("delete_column")
    assert not confirmations and window.drafts[window.current].revision == 0
    window._select_cell(window.current, 0, 1)
    window._structure("delete_row")
    resolve_next(window, {})
    window._structure("add_row")
    assert not window.drafts[window.current].undo_stack
    assert "撤销" in window.message.value


def test_real_tk_review_selection_delete_undo_and_busy_controls():
    import os
    from pathlib import Path
    import subprocess
    import sys
    # 与既有原生审核测试使用同一隔离探测；只有已知无显示环境才跳过。
    from .test_review_weight import require_native_tk
    require_native_tk()
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("没有显示环境，真实 Tk 审核控件未验证")
    script = r'''
from concurrent.futures import Future
import tkinter as tk
from tkinter import messagebox
from toolbox.gui.review import ReviewWindow
class Service:
    def submit(self, *args, **kwargs):
        return Future()
root = tk.Tk()
root.withdraw()
window = ReviewWindow(root, Service(), [])
key = '1234567890123'
window.ids = [key]
window.tree.insert('', 'end', iid=key, values=(key, '待审核'))
window._loaded(key, {'item_id': key, 'screenshot_sha256': 'a' * 64,
    'headers': ['尺寸', '衣长'], 'rows': [['S', '60'], ['M', '62']]}, None)
root.update()
buttons = {b.cget('text'): b for b in window.edit_buttons.winfo_children()}
assert {'删除选中行', '删除选中列', '撤销删除'} <= buttons.keys()
window.entries[2].event_generate('<Button-1>')
assert window.selected_cell == (key, 0, 0)
assert '第 1 行' in window.selection_text.get()
messagebox.askyesno = lambda *args, **kwargs: True
buttons['删除选中行'].invoke()
assert window.drafts[key].rows == [['M', '62']]
buttons['撤销删除'].invoke()
assert window.drafts[key].rows == [['S', '60'], ['M', '62']]
root.update()
window.entries[1].event_generate('<Button-1>')
assert window.selected_cell == (key, -1, 1)
buttons['删除选中列'].invoke()
assert window.drafts[key].headers == ['尺寸']
buttons['增加列'].invoke()
assert not window.drafts[key].undo_stack
assert '撤销' in window.message.get()
window.ocr_requests[key] = object()
window._controls()
assert all(str(b.cget('state')) == 'disabled' for b in buttons.values())
window.ocr_requests.clear()
window._controls()
assert all(str(b.cget('state')) == 'normal' for b in buttons.values())
window.closed = True
window.window.after_cancel(window._after_id)
window.window.destroy()
root.destroy()
print('Review selection, deletion, incremental undo and busy controls verified')
'''
    result = subprocess.run([sys.executable, "-c", script],
                            cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "controls verified" in result.stdout


def test_removed_task_ignores_ocr_and_invalidation_callbacks():
    from unittest.mock import Mock
    window = review_window(); key = window.current
    window.ids = [key]; window.tree = Mock(); window._render = Mock()
    window.requested_ids = [key]; window.loading_candidates = False
    window.reviewed_button = Mock(); window._candidate_notice = Mock()
    window.ocr_generations[key] = 3
    old = window.drafts[key]
    window.ocr_requests[key] = (3, old, old.revision, True)
    window.remove_tasks([key])
    window._ocr_loaded(key, 3, {"item_id": key}, None)
    window._reload_invalidated(key, old, old.revision, {}, {}, None)
    assert key not in window.drafts and key not in window.results
    assert key not in window.ocr_requests and key not in window.ids
    assert not window.service.calls
