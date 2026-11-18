"""零改名顺序协议；宽进检视、严格对账与可回滚的两阶段重编号。"""
import json
import os
import re
import unicodedata
import uuid
from pathlib import Path

from toolbox.gui.data_layout import atomic_json, checked_path


ORDERED_MODULES = ("images_11", "images_34", "detail")


class OrganizerRollbackError(RuntimeError):
    def __init__(self, message, conflicts):
        super().__init__(message)
        self.conflicts = list(conflicts)


def file_signature(path):
    try:
        stat = Path(path).lstat()
    except FileNotFoundError:
        return None
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


def natural_key(path):
    parts = tuple((1, int(p)) if p.isdigit() else (0, p.casefold())
                  for p in re.split(r"([0-9]+)", path.name))
    return parts, path.name


def system_file(path):
    return path.name.casefold() in {"thumbs.db", "desktop.ini", ".ds_store"} or path.name.startswith((".", "~$"))


def validate_filename(name):
    if (not isinstance(name, str) or not name or ".." in name
            or any(c in name for c in "/\\") or any(unicodedata.category(c) == "Cc" for c in name)
            or system_file(Path(name))):
        raise ValueError("排序文件必须使用非隐藏纯文件名：{}".format(name))
    return name


def _schema(data):
    if not isinstance(data, dict) or set(data) - {"schema_version", "ordered_files", "disabled_files"}:
        raise ValueError(".order.json 含未知字段或不是对象")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError(".order.json 必须为 schema_version=1")
    ordered, disabled = data.get("ordered_files"), data.get("disabled_files", [])
    if not isinstance(ordered, list) or not isinstance(disabled, list):
        raise ValueError("ordered_files 和 disabled_files 必须为字符串列表")
    seen = set()
    for name in ordered + disabled:
        validate_filename(name)
        if name.casefold() in seen:
            raise ValueError(".order.json 文件名重复（含大小写冲突）：{}".format(name))
        seen.add(name.casefold())
    return list(ordered), list(disabled)


def _disk(folder):
    folder = Path(folder).absolute()
    checked_path(folder, folder, directory=True)
    if not folder.is_dir():
        raise ValueError("素材目录不存在")
    entries = sorted((p for p in folder.iterdir() if not system_file(p)), key=natural_key)
    for path in entries:
        if path.is_dir() and not path.is_symlink():
            raise ValueError("模块目录含非点开头子目录：{}".format(path.name))
        checked_path(folder, path)
        if not path.is_file():
            raise ValueError("模块目录含非普通文件或子目录：{}".format(path.name))
    folded = [p.name.casefold() for p in entries]
    if len(set(folded)) != len(folded):
        raise ValueError("模块目录存在大小写冲突文件")
    return entries


def inspect_module_order(folder):
    """错误作为告警返回；未登记新增文件始终显式列出，供人工修复。"""
    folder = Path(folder).absolute()
    result = {"has_manifest": False, "ordered_files": [], "disabled_files": [],
              "untracked_files": [], "warnings": []}
    try:
        entries = _disk(folder)
        path = checked_path(folder, folder / ".order.json")
        result["has_manifest"] = path.exists()
        if not path.exists():
            result["ordered_files"] = [p.name for p in entries]
            return result
        ordered, disabled = _schema(json.loads(path.read_text(encoding="utf-8")))
        result.update(ordered_files=ordered, disabled_files=disabled)
        present = {p.name for p in entries}
        missing = [name for name in ordered + disabled if name not in present]
        if missing:
            result["warnings"].append(".order.json 引用的文件不存在：" + "、".join(missing))
        registered = set(ordered + disabled)
        result["untracked_files"] = [p.name for p in entries if p.name not in registered]
        if result["untracked_files"]:
            result["warnings"].append("发现未排入 .order.json 顺序的新增文件：{}，请在素材整理台确认顺序或禁用后再预检".format(
                "、".join(result["untracked_files"])))
    except (OSError, ValueError) as exc:
        result["warnings"].append(str(exc))
    return result


def read_module_order(folder):
    result = inspect_module_order(folder)
    if result["warnings"]:
        raise ValueError("；".join(result["warnings"]))
    return result


def write_order_manifest(folder, ordered_files, disabled_files=()):
    folder = Path(folder).absolute()
    ordered, disabled = _schema({"schema_version": 1, "ordered_files": list(ordered_files),
                                 "disabled_files": list(disabled_files)})
    entries = _disk(folder)
    present, registered = {p.name for p in entries}, set(ordered + disabled)
    if present != registered:
        raise ValueError("顺序必须完整包含目录文件，缺失引用：{}；未登记：{}".format(
            "、".join(sorted(registered - present)), "、".join(sorted(present - registered))))
    path = checked_path(folder, folder / ".order.json")
    atomic_json(path, {"schema_version": 1, "ordered_files": ordered, "disabled_files": disabled})
    return path


def renumber_ordered_files(folder, *, backup=None):
    folder = Path(folder).absolute()
    state = read_module_order(folder)
    ordered, disabled = state["ordered_files"], state["disabled_files"]
    used, targets = {n.casefold() for n in disabled}, []
    for index, name in enumerate(ordered, 1):
        path = Path(name)
        stem = re.sub(r"^\d{2,3}[_-]", "", path.stem)
        base = "{:02d}_{}".format(index, stem)
        candidate, suffix = base + path.suffix, 2
        while candidate.casefold() in used:
            candidate = "{}_{}{}".format(base, suffix, path.suffix)
            suffix += 1
        used.add(candidate.casefold())
        targets.append(candidate)
    moves = []
    manifest = folder / ".order.json"
    if targets == ordered:
        return targets
    if backup is not None:
        paths = [folder / name for name in ordered]
        if state["has_manifest"]:
            paths.append(manifest)
        backup(paths)
    original = manifest.read_bytes() if state["has_manifest"] else None
    manifest_before_sig, manifest_after_sig = file_signature(manifest), None
    temporaries = [folder / (".__renumber_{}_{}{}".format(uuid.uuid4().hex, i, Path(n).suffix))
                   for i, n in enumerate(ordered)]
    try:
        for name, temporary in zip(ordered, temporaries):
            source = checked_path(folder, folder / name)
            source.rename(temporary)
            moves.append((source, temporary, file_signature(temporary)))
        for temporary, name in zip(temporaries, targets):
            target = checked_path(folder, folder / name)
            if target.exists():
                raise ValueError("重编号目标已存在，未覆盖：" + name)
            temporary.rename(target)
            moves.append((temporary, target, file_signature(target)))
        if state["has_manifest"]:
            write_order_manifest(folder, targets, disabled)
            manifest_after_sig = file_signature(manifest)
    except BaseException as exc:
        conflicts = []
        for source, target, signature in reversed(moves):
            try:
                checked_path(folder, target)
                checked_path(folder, source)
                if file_signature(target) != signature or file_signature(source) is not None:
                    raise ValueError('移动文件身份改变或原位已被占用')
                target.rename(source)
            except (OSError, ValueError):
                conflicts.append('{} -> {}'.format(target.name, source.name))
        try:
            checked_path(folder, manifest)
            current = file_signature(manifest)
            if current != manifest_before_sig:
                if manifest_after_sig is None or current != manifest_after_sig:
                    raise ValueError('清单身份改变或发布结果不明')
                if original is None:
                    manifest.unlink()
                else:
                    temporary = folder / ('.__rollback_' + uuid.uuid4().hex)
                    try:
                        temporary.write_bytes(original)
                        os.replace(str(temporary), str(manifest))
                    finally:
                        temporary.unlink(missing_ok=True)
        except (OSError, ValueError):
            conflicts.append(manifest.name)
        if conflicts:
            raise OrganizerRollbackError('{}；部分文件回滚冲突：{}'.format(exc, conflicts), conflicts) from exc
        raise
    return targets
