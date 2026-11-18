"""Native tests must remain safe to collect without importing Tk."""
from pathlib import Path
import subprocess
import sys


def test_review_native_collection_does_not_require_tkinter():
    script = '''
import builtins
original = builtins.__import__
def without_tk(name, *args, **kwargs):
    if name == 'tkinter' or name.startswith('tkinter.'):
        raise ImportError('Tk deliberately unavailable during collection')
    return original(name, *args, **kwargs)
builtins.__import__ = without_tk
import tests.toolbox.test_review_weight
import tests.toolbox.test_review_crop
import tests.toolbox.test_review_empty
'''
    result = subprocess.run([sys.executable, '-c', script],
                            cwd=Path(__file__).resolve().parents[2],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_headless_linux_skips_without_starting_tk_probe(monkeypatch):
    import pytest
    from tests.toolbox import test_review_weight as native
    monkeypatch.setattr(native.sys, 'platform', 'linux')
    monkeypatch.delenv('DISPLAY', raising=False)
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    def unexpected_probe(*args, **kwargs):
        pytest.fail('headless Linux must not launch Tk')
    monkeypatch.setattr(native.subprocess, 'run', unexpected_probe)
    with pytest.raises(pytest.skip.Exception, match='没有显示环境'):
        native.require_native_tk()


def test_missing_macos_windowserver_native_abort_skips(monkeypatch):
    import pytest
    from types import SimpleNamespace
    from tests.toolbox import test_review_weight as native
    monkeypatch.setattr(native.sys, 'platform', 'darwin')
    monkeypatch.setattr(native.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=-6, stderr='WindowServer unavailable'))
    with pytest.raises(pytest.skip.Exception, match='没有可用 Tk'):
        native.require_native_tk()


def test_unexpected_native_probe_failure_is_not_hidden(monkeypatch):
    import pytest
    from types import SimpleNamespace
    from tests.toolbox import test_review_weight as native
    monkeypatch.setattr(native.sys, 'platform', 'win32')
    monkeypatch.setattr(native.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=1, stderr='unexpected failure'))
    with pytest.raises(pytest.fail.Exception, match='unexpected failure'):
        native.require_native_tk()
