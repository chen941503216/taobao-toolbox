"""Run all seven native review cases behind the established Tk subprocess probe."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


CASES = [
    "test_initial_batch_snapshot_and_reload_current_getter",
    "test_metadata_banner_native_resize_and_scroll_preserve_edit",
    "test_crop_apply_rejects_changed_task_draft_revision_and_closed_window",
    "test_native_crop_resize_cancel_tiny_outside_and_original_coordinate_apply",
    "test_real_service_gui_save_close_reopen_export_and_force_from_original",
    "test_crop_replacement_cancel_and_requested_options_snapshot",
    "test_all_review_actions_fit_minimum_window",
]


def require_native_tk():
    # Match test_gui_smoke: probe in a child because macOS can abort natively.
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("没有显示环境，真实 Tk 审核测试未运行")
    probe = subprocess.run(
        [sys.executable, "-c", "import tkinter as tk; r=tk.Tk(); r.withdraw(); r.update(); r.destroy()"],
        capture_output=True, text=True, timeout=15)
    if probe.returncode:
        unavailable = ("no display", "couldn't connect to display", "WindowServer", "No module named '_tkinter'", "No module named 'tkinter'")
        if (sys.platform == "darwin" and probe.returncode in (-6, -9)) or any(text in probe.stderr for text in unavailable):
            pytest.skip("没有可用 Tk 显示环境（探测退出码 {}）：{}".format(probe.returncode, probe.stderr[-300:]))
        if sys.platform == "darwin" and "com.apple.hiservices-xpcservice" in probe.stderr and 'non-numeric floating-point value "NaN"' in probe.stderr:
            pytest.skip("macOS 沙箱显示服务连接无效，Tk 屏幕缩放为 NaN，真实窗口未创建")
        pytest.fail("Tk 探测失败：" + probe.stderr)


@pytest.fixture(scope="module")
def native_tk():
    require_native_tk()


@pytest.mark.parametrize("case", CASES)
def test_native_review_case(case, native_tk, tmp_path):
    helper = Path(__file__).with_name("_review_weight_native.py")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", str(helper) + "::" + case,
         "--basetemp=" + str(tmp_path / "native")],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout, result.stdout + result.stderr
