"""GUI 模拟/真实数据隔离与旧模拟数据迁移，不改写原有审计记录。

调用者须在打开状态库前持有机器运行锁。移动发生在同一数据根目录内，
每一项用原子 rename；中途退出后再次调用可继续剩余项，不覆盖已有资产。
"""
import json
import os
import tempfile
from pathlib import Path


# 只处理本工具使用过的路径。用户素材、方案、设置和其他未知文件不移动。
LEGACY_FILES = (
    "state.sqlite3", "state.sqlite3-wal", "state.sqlite3-shm",
    "state.sqlite3-journal", "preupload_ledger.jsonl",
)
LEGACY_DIRECTORIES = (
    "runs", "reports", "baselines", "size-chart-uploads", "uploads", "browser_profile",
)
LEGACY_ASSETS = LEGACY_FILES + LEGACY_DIRECTORIES
REAL_LEGACY_FILES = LEGACY_FILES + ("video_upload_ledger.jsonl",)
REAL_LEGACY_ASSETS = REAL_LEGACY_FILES + LEGACY_DIRECTORIES


def checked_path(root, path, directory=False, recursive=False):
    """拒绝边界穿越、根及各级符号链接；绝不通过 resolve 掩盖链接。"""
    root, path = Path(root).expanduser().absolute(), Path(path).expanduser().absolute()
    try:
        relative = path.relative_to(root)
    except ValueError:
        raise ValueError("只允许数据目录内路径，数据路径越界") from None
    if ".." in relative.parts:
        raise ValueError("只允许数据目录内路径，数据路径越界")
    for parent in reversed((root,) + tuple(root.parents)):
        if parent.is_symlink():
            raise ValueError("数据路径不能包含符号链接")
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise ValueError("数据路径父目录必须为普通目录，不能为符号链接")
    _check_asset(path, directory, recursive=recursive)
    return path


def validated_material_root(value):
    """按原始路径段验证素材目录，保留符号链接检查所需的路径。"""
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError("请先选择素材根目录")
    try:
        root = Path(value).expanduser().absolute()
    except RuntimeError as exc:
        raise ValueError("素材根目录无法展开：{}".format(exc)) from None
    if ".." in root.parts:
        raise ValueError("素材根目录不能包含 ..")
    checked_path(root, root, directory=True)
    if not root.is_dir():
        raise ValueError("素材根目录不存在或不是普通目录")
    return root


def atomic_json(path, data):
    """同目录唯一临时文件 + 原子替换；拒绝已有目标或父级链接。"""
    path = Path(path).expanduser().absolute()
    checked_path(path.parent, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix="." + path.name + "-", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        checked_path(path.parent, path)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def mode_data_path(root, driver):
    """返回模式专属目录；绝不接受任意路径或复用符号链接目录。"""
    if driver not in ("fake", "real"):
        raise ValueError("数据模式必须为 fake 或 real")
    root = Path(root).expanduser()
    path = root / driver
    checked_path(root, path, directory=True)
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError("模式数据目录必须为独立的普通目录：{}".format(path))
    return path


def _check_asset(path, directory, recursive=True):
    # Chromium 自己管理内部锁链接和缓存；只检查档案目录、祖先边界与工具自管存档。
    if directory and path.name == "browser_profile":
        recursive = False
    if path.is_symlink():
        raise ValueError("数据资产不能为符号链接，请先人工核查：{}".format(path))
    if not path.exists():
        return
    if (directory and not path.is_dir()) or (not directory and not path.is_file()):
        raise ValueError("数据资产类型不符合预期，请先人工核查：{}".format(path))
    if not directory and path.stat().st_nlink > 1:
        raise ValueError("数据资产与其他路径引用同一文件（硬链接），请先人工核查")
    if directory and path.name == "browser_profile":
        _check_asset(path / "taobao_state.json", directory=False, recursive=False)
    if directory and recursive:
        for entry in path.rglob("*"):
            if entry.is_symlink():
                raise ValueError("数据资产中存在符号链接，请先人工核查：{}".format(entry))
            if entry.is_file() and entry.stat().st_nlink > 1:
                raise ValueError("数据资产与其他路径引用同一文件（硬链接），请先人工核查")


def prepare_data_layout(root):
    """首次将旧根目录资产归入 fake；冲突时整组预检失败，不合并、不覆盖。

    不创建真实状态库，也不把模拟任务、完成状态或登录档案复制进 real。
    SQLite 主库和现存 sidecar 原样移动；必须在没有写连接时调用。
    """
    root = Path(root).expanduser()
    fake = mode_data_path(root, "fake")
    real = mode_data_path(root, "real")
    default = checked_path(root, real / "shops" / "default", directory=True)
    checked_path(root, real / "shops.json")
    from toolbox.gui.shop_profiles import ShopProfiles
    shops = ShopProfiles(root).list()  # 损坏/重复的注册表也必须在任何资产移动前拒绝。
    for shop in shops:
        checked_path(root, real / 'shops' / shop['shop_id'] / 'browser_profile',
                     directory=True, recursive=False)
    real_pending = []
    for name in REAL_LEGACY_ASSETS:
        directory = name in LEGACY_DIRECTORIES
        source, target = real / name, default / name
        checked_path(root, source, directory, recursive=name != "browser_profile")
        checked_path(root, target, directory, recursive=name != "browser_profile")
        if source.exists():
            if target.exists():
                raise ValueError("旧真实数据与默认店铺冲突，未覆盖，请先人工核查")
            real_pending.append((source, target))
    pending = []
    # 必须先检查所有资产，再移动任何一项，避免遇到后面的冲突才发现。
    for name in LEGACY_ASSETS:
        directory = name in LEGACY_DIRECTORIES
        source, target = root / name, fake / name
        checked_path(root, source, directory, recursive=name != "browser_profile")
        checked_path(root, target, directory, recursive=name != "browser_profile")
        checked_path(root, real / name, directory, recursive=name != "browser_profile")
        if source.exists():
            if target.exists():
                raise ValueError("旧模拟数据与模拟目录冲突，未覆盖，请先人工核查：{} 和 {}".format(
                    source, target))
            pending.append((source, target))
    # 避免两个模式目录中的 SQLite 文件实际指向同一 inode。
    for name in LEGACY_FILES:
        left, right = fake / name, real / name
        if left.exists() and right.exists() and left.samefile(right):
            raise ValueError("模拟和真实数据引用同一文件，请先人工核查：{}".format(name))
    fake.mkdir(parents=True, exist_ok=True)
    real.mkdir(parents=True, exist_ok=True)
    for source, target in pending:
        # 机器运行锁防止本工具并发创建目标；再次检查可保守拒绝外部改动。
        if target.exists() or target.is_symlink():
            raise ValueError("迁移目标已存在，未覆盖：{}".format(target))
        source.rename(target)
    if real_pending:
        # 注册表先验证；移动失败回滚本次已移动的真实资产。进程中断时
        # 每项 rename 仍然原子，再启动可继续未迁移部分，不复制/合并数据库。
        profiles = ShopProfiles(root)
        profiles.ensure_default()
        default.mkdir(parents=True, exist_ok=True)
        moved = []
        try:
            for source, target in real_pending:
                if target.exists() or target.is_symlink():
                    raise ValueError("迁移目标已存在，未覆盖")
                source.rename(target)
                moved.append((source, target))
        except BaseException:
            for source, target in reversed(moved):
                if not source.exists() and not source.is_symlink():
                    target.rename(source)
            raise


def relocated_legacy_path(root, value):
    """把旧证据路径投影到迁移后的文件；数据库和旧报告原文保持不变。

    仅调用于模拟模式的历史读取。目标不存在、路径不属于已知旧资产或
    仍位于原处时原样返回，不把未知路径猜成已迁移证据。
    """
    if not isinstance(value, (str, Path)) or not value:
        return value
    root = Path(root).expanduser().absolute()
    source = Path(value).expanduser()
    if not source.is_absolute():
        return str(value)
    try:
        relative = source.relative_to(root)
    except ValueError:
        return str(value)
    if not relative.parts or relative.parts[0] not in LEGACY_ASSETS:
        return str(value)
    if ".." in relative.parts or source.exists() or source.is_symlink():
        return str(value)
    target = mode_data_path(root, "fake") / relative
    checked_path(root, target, directory=target.is_dir())
    if target.exists():
        return str(target)
    return str(value)


def relocated_real_legacy_path(root, value):
    """仅默认真实店铺读取旧 real 顶层证据；不跨入其他店铺或 fake。"""
    if not isinstance(value, (str, Path)) or not value:
        return value
    root = Path(root).expanduser().absolute()
    source = Path(value).expanduser()
    try:
        relative = source.relative_to(root / "real")
    except ValueError:
        return str(value)
    if (not relative.parts or relative.parts[0] not in REAL_LEGACY_ASSETS
            or ".." in relative.parts or source.exists() or source.is_symlink()):
        return str(value)
    target = root / "real" / "shops" / "default" / relative
    checked_path(root, target, directory=source.name in LEGACY_DIRECTORIES)
    return str(target) if target.exists() else str(value)
