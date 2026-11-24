"""从目录或两列表格创建任务，不访问平台。"""
import csv
import io
import json
import re
import zipfile
from pathlib import Path
from xml.etree.ElementTree import ParseError

from toolbox.models import ScanResult, Task
from toolbox.core.validation import (DEFAULT_MIN_ITEM_ID_DIGITS, validate_item_id,
                                     validate_min_item_id_digits)
from toolbox.gui.data_layout import checked_path


ORGANIZER_STATE_FILE = '.organizer_state.json'


def read_organizer_state(folder, *, min_item_id_digits=DEFAULT_MIN_ITEM_ID_DIGITS):
    """读取整理台记录的绑定，可供任务扫描和预检共用。"""
    path = folder / ORGANIZER_STATE_FILE
    if not path.exists() and not path.is_symlink():
        return {}
    data = json.loads(checked_path(folder, path).read_text(encoding='utf-8'))
    if (not isinstance(data, dict) or type(data.get('schema_version')) is not int
            or data['schema_version'] != 1):
        raise ValueError('整理状态清单格式不合格')
    item_id = data.get('item_id', '')
    if not isinstance(item_id, str):
        raise ValueError('整理状态宝贝 ID 格式不合格')
    if item_id:
        validate_item_id(item_id, min_item_id_digits)
    if not isinstance(data.get('note', ''), str):
        raise ValueError('整理状态备注格式不合格')
    return data


def _deduplicate(result):
    groups = {}
    for task in result.tasks:
        groups.setdefault(task.item_id, []).append(task)
    duplicates = {item_id for item_id, tasks in groups.items() if len(tasks) > 1}
    for item_id in sorted(duplicates):
        result.errors.append("宝贝ID {} 重复，相关任务均未导入：{}".format(
            item_id, "、".join(str(task.material_dir) for task in groups[item_id])))
    result.tasks = [task for task in result.tasks if task.item_id not in duplicates]
    return result


def folder_binding(name, min_item_id_digits=DEFAULT_MIN_ITEM_ID_DIGITS):
    match = re.fullmatch(r"([0-9]+)(?:_(.*))?", name)
    if match is None:
        raise ValueError('名称须为 <宝贝ID> 或 <宝贝ID>_<备注>，ID 后只能是结尾或下划线')
    item_id, note = match.groups()
    validate_item_id(item_id, min_item_id_digits)
    return item_id, note or ""


def count_named_folders(root):
    """A name-only hint for Studio. Reading tasks still uses the complete scan."""
    if not root:
        return 0
    count = 0
    try:
        for child in Path(root).iterdir():
            if child.is_symlink() or not child.is_dir():
                continue
            try:
                folder_binding(child.name)
            except ValueError:
                continue
            count += 1
    except OSError:
        return 0
    return count


def scan_root(root, *, min_item_id_digits=DEFAULT_MIN_ITEM_ID_DIGITS):
    validate_min_item_id_digits(min_item_id_digits)
    root = Path(root).expanduser().resolve()
    result = ScanResult()
    if not root.is_dir():
        result.errors.append("素材根目录不存在或不是目录：{}".format(root))
        return result
    try:
        state = read_organizer_state(root, min_item_id_digits=min_item_id_digits)
        if state.get('item_id'):
            result.tasks.append(Task(state['item_id'], root, state.get('note', '')))
            return result
        children = sorted(root.iterdir(), key=lambda path: path.name)
        for folder in children:
            if not folder.is_dir():
                continue
            try:
                state = read_organizer_state(folder, min_item_id_digits=min_item_id_digits)
                item_id, note = state.get('item_id'), state.get('note', '')
                if not item_id:
                    item_id, note = folder_binding(folder.name, min_item_id_digits)
            except (OSError, ValueError) as exc:
                result.unrecognized.append(str(folder))
                result.errors.append("目录 {} 无法识别：{}".format(folder, exc))
                continue
            result.tasks.append(Task(item_id, folder, note or ""))
    except (OSError, ValueError) as exc:
        result.errors.append("读取素材根目录失败：{}".format(exc))
    return _deduplicate(result)


def _rows(path):
    if path.suffix.lower() == ".csv":
        # 完整解码成功之后再产出行，避免后半段解码失败时重复导入前半段。
        data = path.read_bytes()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("gb18030")
        yield from csv.reader(io.StringIO(text, newline=""))
    elif path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=False)
        try:
            yield from book.active.iter_rows(values_only=True)
        finally:
            book.close()
    else:
        raise ValueError("任务表仅支持 .csv 或 .xlsx")


def _blank(value):
    return value is None or isinstance(value, str) and not value.strip()


def _without_empty_tail(row):
    values = list(row)
    # 始终保留前两列，空目录仍须产生“素材目录不能为空”的错误。
    while len(values) > 2 and _blank(values[-1]):
        values.pop()
    return values


def import_tasks(path, *, min_item_id_digits=DEFAULT_MIN_ITEM_ID_DIGITS, relative_to=None):
    """表头为 宝贝ID、素材目录；相对目录默认以表格所在目录为基准。"""
    validate_min_item_id_digits(min_item_id_digits)
    path = Path(path).expanduser().resolve()
    relative_base = Path(relative_to).expanduser() if relative_to is not None else path.parent
    result = ScanResult()
    try:
        rows = iter(_rows(path))
        header = next(rows, None)
        if header is None or _without_empty_tail(header) != ["宝贝ID", "素材目录"]:
            result.errors.append("表格必须只有两列，表头依次为「宝贝ID」「素材目录」")
            return result
        for number, row in enumerate(rows, start=2):
            if not row or all(_blank(value) for value in row):
                continue
            row = _without_empty_tail(row)
            if len(row) != 2:
                result.errors.append("第 {} 行必须只有两列".format(number))
                continue
            item_id, directory = row
            if isinstance(item_id, int) and not isinstance(item_id, bool):
                if len(str(item_id)) > 15:
                    result.errors.append("第 {} 行数字型宝贝ID 超过 Excel 的 15 位精度，请核对原ID并以文本重新导入".format(number))
                    continue
                item_id = str(item_id)
            try:
                validate_item_id(item_id, min_item_id_digits)
            except ValueError as exc:
                result.errors.append("第 {} 行{}；长ID请在表格中存为文本".format(number, exc))
                continue
            if not isinstance(directory, str) or not directory.strip():
                result.errors.append("第 {} 行素材目录不能为空".format(number))
                continue
            folder = Path(directory).expanduser()
            if not folder.is_absolute():
                folder = relative_base / folder
            folder = folder.resolve()
            if not folder.is_dir():
                result.errors.append("第 {} 行素材目录不存在：{}".format(number, folder))
                continue
            result.tasks.append(Task(item_id, folder))
    except (OSError, ValueError, UnicodeError, csv.Error, zipfile.BadZipFile, KeyError, ParseError) as exc:
        result.errors.append("读取任务表失败：{}".format(exc))
    return _deduplicate(result)
