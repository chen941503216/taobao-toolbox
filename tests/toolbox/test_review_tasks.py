"""Native Task 7 cases use the existing isolated-display probe."""
from pathlib import Path
import subprocess
import sys
import pytest
import runpy
require_native_tk = runpy.run_path(str(Path(__file__).with_name("test_review_weight.py")))["require_native_tk"]


@pytest.mark.parametrize("case", [
    "test_review_delete_cancel_then_confirm_ignores_late_ocr",
    "test_main_delete_open_reviewer_and_save_error_recovery_notice",
    "test_kept_ocr_finished_before_other_task_delete_refreshes_controls",
    "test_delete_rejection_refreshes_kept_ocr_controls",
    "test_delete_release_keeps_ongoing_ocr_busy",
    "test_reviewer_delete_rejection_refreshes_finished_ocr_controls",
])
def test_task_native_case(case, tmp_path):
    require_native_tk()
    helper = Path(__file__).with_name("_review_tasks_native.py")
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", str(helper) + "::" + case,
                             "--basetemp=" + str(tmp_path / "native")],
                            cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout, result.stdout + result.stderr
