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


def guard_fake_store_path(path):
    """禁止假驱动读写符号链接、硬链接（含伴生 WAL/SHM）或指向 real/ 的状态库路径。"""
    db_abs = Path(path).expanduser().absolute()
    if db_abs.is_symlink() or (db_abs.exists() and db_abs.stat().st_nlink > 1):
        raise ValueError("状态库文件禁止使用符号链接或硬链接")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(db_abs) + suffix)
        if sidecar.is_symlink() or (sidecar.exists() and sidecar.stat().st_nlink > 1):
            raise ValueError("状态库伴生文件禁止使用符号链接或硬链接")
    if is_real_workspace_db(db_abs):
        raise ValueError("真实店铺状态库禁止使用假驱动运行；请添加 --driver real 或改用模拟状态库")
