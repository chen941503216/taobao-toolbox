"""Executed by test_review_empty in an isolated process, never imported by collection."""
import hashlib
from io import BytesIO
from pathlib import Path
import runpy
import time
import tkinter as tk

from PIL import Image

from toolbox.gui.review import ReviewWindow

_support = runpy.run_path(str(Path(__file__).with_name("_review_weight_native.py")))
Service, candidate = _support["Service"], _support["candidate"]


def pump(root, until):
    end = time.monotonic() + 8
    while not until():
        root.update()
        time.sleep(.01)
        assert time.monotonic() < end, "Tk review completion timed out"
    root.update_idletasks()


def resolve(root, win, future, result=None, error=None):
    if error is None:
        future.set_result(result)
    else:
        future.set_exception(error)
    pump(root, lambda: all(pending is not future for pending, _ in win.pending))


def assert_visible(win, widget):
    bounds = (widget.winfo_x(), widget.winfo_y(), widget.winfo_width(), widget.winfo_height())
    top = widget.winfo_rooty() - win.window.winfo_rooty()
    assert widget.winfo_ismapped() and widget.winfo_height() > 1, (str(widget), bounds)
    assert 0 <= top and top + widget.winfo_height() <= win.window.winfo_height(), (
        str(widget), bounds, "top", top, "window height", win.window.winfo_height())


def test_approved_empty_can_view_cached_chart(tmp_path):
    from toolbox.gui.service import ToolboxService
    from toolbox.materials.precheck import save_reviewed_chart

    material = tmp_path / "material"
    material.mkdir()
    screenshot = material / "尺码表.jpg"
    Image.new("RGB", (703, 420), "blue").save(screenshot)
    review = save_reviewed_chart(screenshot, ["尺寸", "体重"], [["S", "50-60"]],
                                processing={"version": 1, "crop_box": None, "weight_jin_to_kg": True})
    original_hash = hashlib.sha256(review.read_bytes()).hexdigest()
    parser_calls = []

    def forbidden_parser(path):
        parser_calls.append(path)
        raise AssertionError("valid approved result must not run OCR again")

    service = ToolboxService(tmp_path / "data", ocr_parser=forbidden_parser,
                             engine_options={"lock_path": tmp_path / "lock"})
    root = tk.Tk()
    root.withdraw()
    win = None
    try:
        service.ready.result(5)
        service.submit("add", item_id="123456789001", material_dir=str(material)).result(5)
        win = ReviewWindow(root, service, ["123456789001"], weight_option_getter=lambda: True)
        pump(root, lambda: not win.pending)
        assert not win.ids and "已审核" in win.heading.get()
        assert "后台读取后显示" not in win.preview.cget("text")
        win.window.geometry("780x540")
        root.update()
        assert_visible(win, win.reviewed_button)
        assert_visible(win, win.reviewed_button.master.winfo_children()[0])
        assert str(win.approve_button.cget("state")) == "disabled"
        win.reviewed_button.invoke()
        pump(root, lambda: bool(win.drafts) and not win.pending)
        assert win.ids == ["123456789001"]
        draft = win.drafts["123456789001"]
        assert draft.approved and not draft.modified and draft.rows == [["S", "50-60"]]
        assert draft.processing["weight_jin_to_kg"] is True
        assert Image.open(BytesIO(win.results[draft.item_id]["preview_png"])).size == (703, 420)
        assert win.photo is not None
        assert win.preview.cget("image") and win.entries[3].get() == "50-60"
        assert not parser_calls
        assert hashlib.sha256(review.read_bytes()).hexdigest() == original_hash
        win.close()
        assert hashlib.sha256(review.read_bytes()).hexdigest() == original_hash
    finally:
        if win and not win.closed:
            win.close()
        service.close().result(10)
        root.destroy()


def test_candidate_terminal_states():
    root = tk.Tk()
    root.withdraw()
    try:
        cases = [
            (["1"], False, {"candidates": [], "errors": ["1：素材目录不存在"]}, None, "无法", "素材目录不存在"),
            (["1"], False, None, ValueError("读取失败详情"), "无法", "读取失败详情"),
            ([], False, {"candidates": [], "errors": []}, None, "没有", "未选择"),
            (["1"], True, {"candidates": [], "errors": []}, None, "没有", "没有"),
        ]
        for ids, include_reviewed, result, error, heading, detail in cases:
            service = Service()
            win = ReviewWindow(root, service, ids, include_reviewed=include_reviewed)
            resolve(root, win, service.calls[0][2], result, error)
            assert heading in win.heading.get() and "正在" not in win.heading.get()
            visible_text = win.preview.cget("text") + win.issues.get("1.0", "end")
            assert detail in visible_text and "后台读取后显示" not in visible_text
            assert not win.reviewed_button.winfo_ismapped()
            assert str(win.approve_button.cget("state")) == "disabled"
            win.close()
    finally:
        root.destroy()


def test_pending_then_view_uses_one_request_and_current_option():
    root = tk.Tk()
    root.withdraw()
    service, option = Service(), [False]
    win = ReviewWindow(root, service, ["1", "2"], weight_option_getter=lambda: option[0])
    try:
        root.update()
        assert "正在读取" in win.heading.get() and len(win.pending) == 1
        assert not win.reviewed_button.winfo_ismapped()
        resolve(root, win, service.calls[0][2], {"candidates": [], "errors": []})
        option[0] = True
        win.reviewed_button.invoke()
        win.view_reviewed()
        assert len(service.calls) == 2
        assert service.calls[-1][:2] == ("review_candidates", {"item_ids": ["1", "2"], "include_reviewed": True})
        assert "正在读取" in win.heading.get()
        win.remove_tasks(["1"])
        option[0] = False
        resolve(root, win, service.calls[-1][2], {"candidates": [
            {"item_id": "1"}, {"item_id": "2"}, {"item_id": "2"}], "errors": []})
        assert win.ids == ["2"] and win.tree.get_children() == ("2",)
        assert [call[1]["weight_jin_to_kg"] for call in service.calls if call[0] == "ocr"] == [True]
        resolve(root, win, service.calls[-1][2], candidate("2"))
        assert win.current == "2" and win.entries
    finally:
        win.close()
        root.destroy()


def test_removed_or_closed_candidate_results_are_ignored():
    root = tk.Tk()
    root.withdraw()
    service = Service()
    win = ReviewWindow(root, service, ["1"])
    try:
        win.remove_tasks(["1"])
        resolve(root, win, service.calls[0][2], {"candidates": [{"item_id": "1"}], "errors": []})
        assert not win.ids and "已审核" not in win.heading.get() and "正在" not in win.heading.get()
        assert not win.reviewed_button.winfo_ismapped()
        win.close()
        win._candidates({"candidates": [{"item_id": "1"}], "errors": []}, None)
        win._candidates(None, ValueError("late failure"))
        assert len(service.calls) == 1
        service = Service()
        win = ReviewWindow(root, service, ["1", "2"])
        # The other requested item was already approved and omitted from this list.
        resolve(root, win, service.calls[0][2], {"candidates": [{"item_id": "1"}], "errors": []})
        resolve(root, win, service.calls[-1][2], candidate())
        win.remove_tasks(["1"])
        assert not win.ids and "正在" not in win.preview.cget("text")
    finally:
        if not win.closed:
            win.close()
        root.destroy()


def test_loaded_actions_remain_visible():
    root = tk.Tk()
    root.withdraw()
    service = Service()
    win = ReviewWindow(root, service, ["1"])
    try:
        resolve(root, win, service.calls[0][2], [{"item_id": "1"}])
        output = BytesIO()
        Image.new("RGB", (703, 420), "blue").save(output, format="PNG")
        result = candidate()
        result["preview_png"] = output.getvalue()
        resolve(root, win, service.calls[-1][2], result)
        close_button = next(child for child in win.approve_button.master.winfo_children()
                            if child.cget("text") == "关闭审核")
        message = next(child for child in win.window.winfo_children()
                       if child.winfo_class() == "Label")
        invisible = []
        for geometry in ("1100x760", "780x540", "1100x760"):
            win.window.geometry(geometry)
            root.update()
            print("layout", geometry, "window", win.window.winfo_geometry(), [
                (str(widget), widget.winfo_ismapped(), widget.winfo_rooty() - win.window.winfo_rooty(),
                 widget.winfo_height()) for widget in (message, win.approve_button, close_button)])
            controls = list(win.edit_buttons.winfo_children())
            right = win.chart_holder.master
            selection = next(child for child in right.winfo_children() if child.winfo_class() == "TLabel")
            for widget in (message, win.approve_button, close_button, win.delete_button,
                           win.chart_holder, win.entries[0], selection, *controls):
                top = widget.winfo_rooty() - win.window.winfo_rooty()
                if not widget.winfo_ismapped() or not 0 <= top < top + widget.winfo_height() <= win.window.winfo_height():
                    invisible.append((geometry, str(widget), widget.winfo_ismapped(), top, widget.winfo_height()))
            print("inner", geometry, [(str(widget), widget.winfo_ismapped(), widget.winfo_rooty() - win.window.winfo_rooty(),
                                      widget.winfo_height()) for widget in (win.chart_holder, win.entries[0], *controls)])
            assert win.chart_holder.winfo_height() >= 100
            for widget in (win.chart_holder, win.entries[0], selection, *controls):
                top = widget.winfo_rooty() - right.winfo_rooty()
                assert 0 <= top < top + widget.winfo_height() <= right.winfo_height()
            assert win.photo.width() <= win.preview.winfo_width()
            assert win.photo.height() <= win.preview.winfo_height()
            fit_width = min(703, win.preview.winfo_width(), win.preview.winfo_height() * 703 / 420)
            assert win.photo.width() >= fit_width - 2
        assert not invisible, invisible
    finally:
        win.close()
        root.destroy()


def test_initial_ocr_failure_clears_loading_preview():
    root = tk.Tk()
    root.withdraw()
    service = Service()
    win = ReviewWindow(root, service, ["1"])
    try:
        resolve(root, win, service.calls[0][2], [{"item_id": "1"}])
        resolve(root, win, service.calls[-1][2], error=ValueError("OCR unavailable"))
        assert "正在" not in win.heading.get()
        assert "OCR unavailable" in win.preview.cget("text")
        assert "正在" not in win.preview.cget("text")
        assert not win.drafts and str(win.approve_button.cget("state")) == "disabled"
        assert str(win.reload_button.cget("state")) == "normal"
        win.tree.selection_set("1")
        win._select()
        assert "OCR unavailable" in win.preview.cget("text")
    finally:
        win.close()
        root.destroy()


def test_corrupt_preview_reports_error_and_preserves_table():
    root = tk.Tk()
    root.withdraw()
    service = Service()
    win = ReviewWindow(root, service, ["1"])
    try:
        resolve(root, win, service.calls[0][2], [{"item_id": "1"}])
        result = candidate()
        result["preview_png"] = b"not an image"
        resolve(root, win, service.calls[-1][2], result)
        assert "预览无法显示" in win.preview.cget("text")
        assert win.entries[3].get() == "50-60"
        win.window.geometry("780x540")
        root.update()
        assert "预览无法显示" in win.preview.cget("text")
    finally:
        win.close()
        root.destroy()


def test_failed_ocr_can_retry_and_delete_without_editing():
    root = tk.Tk()
    root.withdraw()
    service = Service()
    win = ReviewWindow(root, service, ["1"])
    try:
        resolve(root, win, service.calls[0][2], [{"item_id": "1"}])
        win.tree.selection_set("1")
        win._select()
        assert str(win.approve_button.cget("state")) == "disabled"
        assert str(win.reload_button.cget("state")) == "disabled"
        assert str(win.delete_button.cget("state")) == "normal"
        resolve(root, win, service.calls[-1][2], error=ValueError("OCR unavailable"))
        assert str(win.approve_button.cget("state")) == "disabled"
        assert all(str(button.cget("state")) == "disabled" for button in win.edit_buttons.winfo_children())
        assert str(win.reload_button.cget("state")) == "normal"
        assert str(win.delete_button.cget("state")) == "normal"
    finally:
        win.close()
        root.destroy()
