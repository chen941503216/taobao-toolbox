"""唯一的旧包导入路径适配入口；导入不会启动浏览器。"""
import sys
from pathlib import Path


def setup_legacy_paths():
    root = Path(__file__).resolve().parents[1]
    paths = (root / "services/task-runner", root / "services",
             root / "packages/contracts/python", root / "sizechart-tool",
             root / "services/security")
    for path in reversed(paths):
        value = str(path)
        if value not in sys.path:
            sys.path.insert(0, value)


def sanitize(message):
    setup_legacy_paths()
    from security.log_sanitizer import sanitize as legacy_sanitize
    return legacy_sanitize(str(message))
