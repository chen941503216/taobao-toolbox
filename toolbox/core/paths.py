"""不依赖当前工作目录的默认运行位置。"""
import os
from pathlib import Path


def data_dir():
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local")))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
    return base / "taobao-toolbox"


def default_lock_path():
    # 与用户数据目录、数据库及 TMPDIR 无关，防止改路径绕过机器级互斥。
    if os.name == "nt":
        return Path(os.environ.get("PUBLIC", "C:/Users/Public")) / "taobao-toolbox" / "run.lock"
    return Path("/tmp/taobao-toolbox-run.lock")
