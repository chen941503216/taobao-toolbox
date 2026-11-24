"""Exercise Studio in Node even on machines without a display."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_console_dom_workflow():
    node = shutil.which("node")
    if not node:
        pytest.skip("Studio DOM 测试需要 Node")
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run([node, str(Path(__file__).with_name("console_dom.cjs")),
                             str(root / "toolbox/gui/static/console.js")],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Studio console DOM workflow passed" in result.stdout
