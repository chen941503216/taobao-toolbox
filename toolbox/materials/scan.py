"""从目录或两列表格创建任务，不访问平台。"""
import csv
import re
import zipfile
from pathlib import Path
from xml.etree.ElementTree import ParseError

from toolbox.models import ScanResult, Task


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


def scan_root(root):
    root = Path(root).expanduser().resolve()
    result = ScanResult()
    if not root.is_dir():
        result.errors.append("素材根目录不存在或不是目录：{}".format(root))
        return result
    try:
        children = sorted(root.iterdir(), key=lambda path: path.name)
        for folder in children:
            if not folder.is_dir():
                continue
            match = re.match(r"([0-9]+)(.*)", folder.name)
            if match is None:
                result.unrecognized.append(str(folder))
                continue
            item_id, note = match.groups()
            result.tasks.append(Task(item_id, folder, note.lstrip("_")))
    except OSError as exc:
        result.errors.append("读取素材根目录失败：{}".format(exc))
    return _deduplicate(result)


def _rows(path):
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            yield from csv.reader(stream)
    elif path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=False)
        try:
            yield from book.active.iter_rows(values_only=True)
        finally:
            book.close()
    else:
        raise ValueError("任务表仅支持 .csv 或 .xlsx")


def import_tasks(path):
    """表头为 宝贝ID、素材目录；相对目录以表格所在目录为基准。"""
    path = Path(path).expanduser().resolve()
    result = ScanResult()
    try:
        rows = iter(_rows(path))
        header = next(rows, None)
        if header is None or list(header) != ["宝贝ID", "素材目录"]:
            result.errors.append("表格必须只有两列，表头依次为「宝贝ID」「素材目录」")
            return result
        for number, row in enumerate(rows, start=2):
            if not row or all(value is None or value == "" for value in row):
                continue
            if len(row) != 2:
                result.errors.append("第 {} 行必须只有两列".format(number))
                continue
            item_id, directory = row
            if isinstance(item_id, int) and not isinstance(item_id, bool):
                if len(str(item_id)) > 15:
                    result.errors.append("第 {} 行数字型宝贝ID 超过 Excel 的 15 位精度，请核对原ID并以文本重新导入".format(number))
                    continue
                item_id = str(item_id)
            if not isinstance(item_id, str) or not re.fullmatch(r"[0-9]+", item_id):
                result.errors.append("第 {} 行宝贝ID 必须是纯数字；长ID请在表格中存为文本".format(number))
                continue
            if not isinstance(directory, str) or not directory.strip():
                result.errors.append("第 {} 行素材目录不能为空".format(number))
                continue
            folder = Path(directory).expanduser()
            if not folder.is_absolute():
                folder = path.parent / folder
            folder = folder.resolve()
            if not folder.is_dir():
                result.errors.append("第 {} 行素材目录不存在：{}".format(number, folder))
                continue
            result.tasks.append(Task(item_id, folder))
    except (OSError, ValueError, UnicodeError, csv.Error, zipfile.BadZipFile, KeyError, ParseError) as exc:
        result.errors.append("读取任务表失败：{}".format(exc))
    return _deduplicate(result)
