"""不依赖当前工作目录的默认运行位置。"""
import os
from pathlib import Path


def size_chart_template_path(path=None):
    """按包内位置定位模板；分发时须保留 toolbox/assets 下的资源。"""
    # 从模块文件定位也适用于保留包目录的冻结分发，不依赖启动时的 cwd。
    template = (Path(path).expanduser() if path is not None else
                Path(__file__).resolve().parents[1] / "assets" / "尺码模板.xls")
    template = template.resolve()
    if not template.is_file():
        raise ValueError("尺寸表模板文件不存在或不是文件：{}；请检查模板路径或分发资源".format(template))
    return template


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


def is_real_workspace_db(path):
    """大小写不敏感识别 real/ 与 real/shops/ 状态库路径（防御 macOS/Windows 大小写别名）。"""
    target = Path(path).expanduser()
    for candidate in (target.absolute(), target.resolve(strict=False)):
        parts = [part.lower() for part in candidate.parts]
        for idx, part in enumerate(parts[:-1]):
            if part == "real" and (idx == len(parts) - 2 or parts[idx + 1] == "shops"):
                return True
    return False
