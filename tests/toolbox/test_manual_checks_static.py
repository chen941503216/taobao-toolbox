"""静态检查与隔离导入门禁；不运行现场动作，保留只读/演练限制。"""
import ast
import configparser
import fnmatch
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
MANUAL = ROOT / "toolbox" / "manual_checks"


def tree(name):
    return ast.parse((MANUAL / name).read_text(encoding="utf-8"))


def calls(parsed):
    return [node for node in ast.walk(parsed) if isinstance(node, ast.Call)]


def test_manual_browser_checks_are_outside_default_pytest_discovery():
    config = configparser.ConfigParser()
    config.read(str(ROOT / "pytest.ini"), encoding="utf-8")
    for path in config["pytest"]["testpaths"].split():
        assert (ROOT / path).resolve() not in MANUAL.resolve().parents
        assert (ROOT / path).resolve() != MANUAL.resolve()
    patterns = config["pytest"].get("python_files", "test_*.py *_test.py").split()
    for source in MANUAL.glob("*.py"):
        assert not any(fnmatch.fnmatch(source.name, pattern) for pattern in patterns)


def test_local_dom_browser_has_network_block_and_no_persistent_profile():
    operations = calls(tree("check_verification_dom.py"))
    routes = [node for node in operations if isinstance(node.func, ast.Attribute)
              and node.func.attr == "route"]
    assert routes and all(ast.literal_eval(node.args[0]) == "**/*" for node in routes)
    for route in routes:
        handler = route.args[1]
        assert isinstance(handler, ast.Lambda)
        assert isinstance(handler.body, ast.Call)
        assert isinstance(handler.body.func, ast.Attribute)
        assert handler.body.func.attr == "abort"
    for node in operations:
        if isinstance(node.func, ast.Attribute):
            assert node.func.attr not in ("launch_persistent_context", "connect_over_cdp", "goto")
            if node.func.attr == "launch":
                assert any(key.arg == "headless" and ast.literal_eval(key.value) is True
                           for key in node.keywords)


def test_readonly_probe_has_no_page_mutation_or_login_recovery_calls():
    forbidden = {"click", "fill", "type", "press", "set_input_files", "submit",
                 "delete", "add", "check_page", "ensure_login", "dismiss_guides",
                 "_dismiss_overlays", "open_edit", "verify_saved"}
    for node in calls(tree("probe_readonly.py")):
        name = node.func.attr if isinstance(node.func, ast.Attribute) else (
            node.func.id if isinstance(node.func, ast.Name) else "")
        assert name not in forbidden
        if name == "evaluate" and node.args and isinstance(node.args[0], ast.Constant):
            script = node.args[0].value
            assert not any(token in script for token in
                           (".click(", ".remove(", ".setAttribute(", ".value =", ".value="))


def test_real_size_chart_manual_check_cannot_select_a_saving_mode():
    parsed = tree("dry_size_chart.py")
    modes = []
    for node in ast.walk(parsed):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (isinstance(target, ast.Subscript)
                        and isinstance(target.value, ast.Name)
                        and target.value.id == "plan"
                        and isinstance(target.slice, ast.Constant)
                        and target.slice.value == "run_mode"):
                    modes.append(ast.literal_eval(node.value))
    assert modes == ["dry"]
    for node in calls(parsed):
        if isinstance(node.func, ast.Attribute):
            assert node.func.attr != "submit"
            if node.func.attr == "add_argument":
                assert "--mode" not in [arg.value for arg in node.args if isinstance(arg, ast.Constant)]


def test_all_toolbox_manual_checks_import_without_external_actions():
    """隔离进程内封锁页面/GUI/OCR/网络/写入入口，再逐个执行模块导入。"""
    import os
    import subprocess
    import sys
    script = r'''
import builtins
import importlib.util
import io
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from toolbox.compat import setup_legacy_paths
setup_legacy_paths()
# 预加载被封锁的依赖，避免把库本身初始化误认为检查脚本动作。
from toolbox.drivers import real
from toolbox.core import browser
from sizechart import ocr_engine, parse_chart, xls_surgery, excel_writer
import playwright.async_api, playwright.sync_api, tkinter, asyncio, socket, subprocess, webbrowser, time

class ImportAction(BaseException):
    pass

def blocked(*args, **kwargs):
    raise ImportAction('manual check acted at import')

def readonly_open(original):
    def open_file(file, mode='r', *args, **kwargs):
        if isinstance(mode, str) and any(flag in mode for flag in 'wax+'):
            blocked()
        return original(file, mode, *args, **kwargs)
    return open_file

with ExitStack() as guards:
    for target in (
        'playwright.async_api.async_playwright', 'playwright.sync_api.sync_playwright',
        'toolbox.core.browser.BrowserSession._start', 'toolbox.core.browser.BrowserSession.new_page',
        'toolbox.engine.Engine.run_batch', 'toolbox.gui.service.ToolboxService.__init__',
        'toolbox.state.StateStore.__init__', 'asyncio.run', 'tkinter.Tk', 'tkinter.Toplevel',
        'sizechart.ocr_engine.get_engine', 'sizechart.ocr_engine.run_ocr',
        'sizechart.parse_chart.parse_image', 'sizechart.xls_surgery.write_surgery',
        'sizechart.excel_writer.write_chart', 'socket.socket', 'socket.create_connection',
        'subprocess.Popen', 'webbrowser.open', 'time.sleep', 'os.mkdir',
        'pathlib.Path.write_text', 'pathlib.Path.write_bytes',
    ):
        guards.enter_context(patch(target, side_effect=blocked))
    guards.enter_context(patch('builtins.open', readonly_open(builtins.open)))
    guards.enter_context(patch('io.open', readonly_open(io.open)))
    paths = sorted(Path('toolbox/manual_checks').glob('*.py'))
    assert paths
    for path in paths:
        spec = importlib.util.spec_from_file_location('manual_safety_' + path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    print('safe imports:', len(paths))
'''
    result = subprocess.run([sys.executable, '-B', '-c', script], cwd=ROOT,
                            env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'),
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'safe imports:' in result.stdout
