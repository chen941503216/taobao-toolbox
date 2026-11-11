"""真实 Tk 冒烟隔离到子进程，避免无 WindowServer 的 macOS 原生 abort 杀掉 pytest。"""
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_real_tk_build_switch_all_sections_and_destroy(tmp_path):
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("没有显示环境，真实 Tk 冒烟未运行")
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
    script = r'''
import sys
import tkinter as tk
from toolbox.gui.app import ToolboxApp
from toolbox.gui.service import ToolboxService
from toolbox.engine.plan import preset_plan
root = tk.Tk()
service = ToolboxService(sys.argv[1])
errors = []
def fail(exc_type, value, traceback):
    errors.append(str(value))
    service.close().result(timeout=5)
    root.destroy()
root.report_callback_exception = fail
app = ToolboxApp(root, service)
def check():
    if app.reader is None or app.pending:
        root.after(10, check)
        return
    for name in ('任务', '方案', '预检', '运行', '待人工', '设置'):
        app.notebook.select(app.tabs[name])
        root.update_idletasks()
    app._load_form(preset_plan('只换主图'))
    assert app._plan()['name'] == '只换主图'
    app.request_close()
root.after(10, check)
root.after(8000, lambda: fail(RuntimeError, 'Tk smoke timed out', None))
root.mainloop()
assert service.is_closed
assert not errors, errors
print('Tk built; all six sections switched; safely destroyed')
'''
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path / "gui")],
                            cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "safely destroyed" in result.stdout
