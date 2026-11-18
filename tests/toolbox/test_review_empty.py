"""Empty-review UI regressions run only in native Tk child processes."""
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

require_native_tk = runpy.run_path(str(Path(__file__).with_name("test_review_weight.py")))["require_native_tk"]


@pytest.mark.parametrize("case", [
    "test_approved_empty_can_view_cached_chart",
    "test_candidate_terminal_states",
    "test_pending_then_view_uses_one_request_and_current_option",
    "test_removed_or_closed_candidate_results_are_ignored",
    "test_loaded_actions_remain_visible",
    "test_failed_ocr_can_retry_and_delete_without_editing",
    "test_initial_ocr_failure_clears_loading_preview",
    "test_corrupt_preview_reports_error_and_preserves_table",
])
def test_empty_review_native_case(case, tmp_path):
    require_native_tk()
    helper = Path(__file__).with_name("_review_empty_native.py")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", str(helper) + "::" + case,
         "--basetemp=" + str(tmp_path / "native")],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout, result.stdout + result.stderr
