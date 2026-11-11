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
    assert applied == [(key, {"rows": [["M", "已手工核对"]]}, None)]


def test_late_ocr_after_window_close_has_no_widget_or_review_effect():
    window = ReviewWindow.__new__(ReviewWindow)
    key = "1234567890123"
    window.closed = True
    window.ocr_generations = {key: 1}
    calls = []
    window._loaded = lambda *args: calls.append(args)
    window._ocr_loaded(key, 1, {"rows": [["S", "60"]]}, None)
    assert calls == []
