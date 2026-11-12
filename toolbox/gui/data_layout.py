"""GUI 模拟/真实数据隔离与旧模拟数据迁移，不改写原有审计记录。

调用者须在打开状态库前持有机器运行锁。移动发生在同一数据根目录内，
每一项用原子 rename；中途退出后再次调用可继续剩余项，不覆盖已有资产。
"""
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


def mode_data_path(root, driver):
    """返回模式专属目录；绝不接受任意路径或复用符号链接目录。"""
    if driver not in ("fake", "real"):
        raise ValueError("数据模式必须为 fake 或 real")
    path = Path(root).expanduser() / driver
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError("模式数据目录必须为独立的普通目录：{}".format(path))
    return path


def _check_asset(path, directory):
    if path.is_symlink():
        raise ValueError("数据资产不能为符号链接，请先人工核查：{}".format(path))
    if not path.exists():
        return
    if (directory and not path.is_dir()) or (not directory and not path.is_file()):
        raise ValueError("数据资产类型不符合预期，请先人工核查：{}".format(path))
    if directory:
        for entry in path.rglob("*"):
            if entry.is_symlink():
                raise ValueError("数据资产中存在符号链接，请先人工核查：{}".format(entry))


def prepare_data_layout(root):
    """首次将旧根目录资产归入 fake；冲突时整组预检失败，不合并、不覆盖。

    不创建真实状态库，也不把模拟任务、完成状态或登录档案复制进 real。
    SQLite 主库和现存 sidecar 原样移动；必须在没有写连接时调用。
    """
    root = Path(root).expanduser()
    fake = mode_data_path(root, "fake")
    real = mode_data_path(root, "real")
    pending = []
    # 必须先检查所有资产，再移动任何一项，避免遇到后面的冲突才发现。
    for name in LEGACY_ASSETS:
        directory = name in LEGACY_DIRECTORIES
        source, target = root / name, fake / name
        _check_asset(source, directory)
        _check_asset(target, directory)
        _check_asset(real / name, directory)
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
    if target.exists():
        return str(target)
    return str(value)
