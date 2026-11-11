# -*- coding: utf-8 -*-
"""Chart → 平台导入模板 .xls。

沿用本会话人工验证过的全部规则：
- 工作表名固定「尺码表」，第 1-3 行填写说明原样保留
- 列头规则：纯中文 ≤4 字、无数字/特殊字符（违反即报错，预览环节应已修正）
- 纯数值列：数字单元格 + number_format '0_ '（WPS「数值」0 位小数，平台要求非「常规」）
- 区间值（如 150-155）：文本
- 模板默认列 尺寸|身高|体重|腰围|臀围|摆围|裙长；图片多出的字段按序追加为自定义列
- 模板 H 列与 C 列重复的「体重」占位：布局后残留的一律清除
- 输出为 xlsx 内容、.xls 扩展名（与平台下发的模板完全一致）
"""
import copy
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .parse_chart import Chart, parse_number

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "template"
TEMPLATE_PATH = TEMPLATE_DIR / "崔婶儿尺码表模板.xls"

SHEET_NAME = "尺码表"
TEMPLATE_HEADERS = ["尺寸", "身高", "体重", "腰围", "臀围", "摆围", "裙长"]
TEMPLATE_FIRST_ROW = 5   # 模板第一个尺码行
TEMPLATE_LAST_ROW = 10   # 模板最后一个尺码行
NUMERIC_FMT = "0_ "      # 用户实测可上传的「数值」格式码

_HEADER_RULE = re.compile(r"[0-9a-zA-Z!-/:-@\[-`{-~]")


@dataclass
class WriteResult:
    path: Path
    dropped_fields: List[str] = field(default_factory=list)   # 图片有但模板不支持的字段
    unmatched_sizes: List[str] = field(default_factory=list)  # 图片有但模板行没有的尺码


def _final_columns(chart: Chart) -> List[str]:
    """列顺序：模板默认序在前（取图片中出现的），图片独有字段按原序追加。"""
    img = list(chart.headers)
    cols = [h for h in TEMPLATE_HEADERS if h in img]
    cols += [h for h in img if h not in cols and h != "尺寸"]
    return cols


def _validate_headers(cols: List[str]) -> None:
    for h in cols:
        if h != "尺寸" and (_HEADER_RULE.search(h) or len(h) > 4):
            raise ValueError(f"列头「{h}」不符合规则（仅中文、最多4字），请在预览中修正后再生成")


def _category_columns(ws) -> List[str]:
    """读取类目模板第 4 行的非空列头（首列固定为 尺寸）。"""
    headers = []
    c = 1
    while True:
        v = ws.cell(row=4, column=c).value
        if v is None or str(v).strip() == "":
            break
        headers.append(str(v).strip())
        c += 1
    return headers


def write_chart(chart: Chart, product_name: str, out_dir: Optional[Path] = None,
                template_path: Optional[Path] = None) -> WriteResult:
    """生成 <商品名>.xls。

    template_path=None：默认模板，列跟随图片字段（模板默认列在前、图片新增列追加）。
    template_path=类目官方模板：列以该模板为准（每个类目允许的列不同，
    平台按类目校验，多列会被拒）；图片中模板不支持的字段被丢弃并记入结果。
    """
    dropped: List[str] = []
    unmatched: List[str] = []

    tpl = Path(template_path) if template_path else TEMPLATE_PATH
    with open(tpl, "rb") as fh:
        wb = load_workbook(fh)
    ws = wb[SHEET_NAME]

    if template_path:
        # ── 类目模板模式：列与尺码行都以官方模板为准 ──
        cols = _category_columns(ws)
        tpl_last_row = TEMPLATE_FIRST_ROW
        while ws.cell(row=tpl_last_row + 1, column=1).value:
            tpl_last_row += 1
        # 模板尺码行标签 → 行号
        row_of_size = {}
        for r in range(TEMPLATE_FIRST_ROW, tpl_last_row + 1):
            label = str(ws.cell(row=r, column=1).value or "").strip()
            if label:
                row_of_size[label] = r
        # 图片尺码不在模板行里 → 记录
        for row in chart.rows:
            if row[0] and row[0] not in row_of_size:
                unmatched.append(row[0])
        # 清数据区
        for r in range(4, tpl_last_row + 1):
            for c in range(2, len(cols) + 1):
                cell = ws.cell(row=r, column=c)
                cell.value = None
                cell.number_format = "General"
        # 图片字段 → 模板列映射；模板没有的字段丢弃
        for j, h in enumerate(cols[1:], start=2):
            ws.cell(row=4, column=j).value = h
        img_col = {h: j for j, h in enumerate(chart.headers)}
        # 数值列判定（j 为 cols 的 0 基索引，0=尺寸）
        numeric_cols = set()
        for j, h in enumerate(cols):
            if j == 0 or h not in img_col:
                continue
            vals = [r2[img_col[h]] for r2 in chart.rows
                    if img_col[h] < len(r2) and r2[img_col[h]]]
            if vals and all(isinstance(parse_number(v), float) for v in vals):
                numeric_cols.add(j)
        # 写数据：按尺码标签对行
        for row in chart.rows:
            size = row[0]
            r = row_of_size.get(size)
            if not r:
                continue
            for j, h in enumerate(cols[1:], start=2):
                if h not in img_col:
                    continue
                v = row[img_col[h]] if img_col[h] < len(row) else ""
                cell = ws.cell(row=r, column=j)
                if not v:
                    cell.value = None
                    cell.number_format = "General"
                elif (j - 1) in numeric_cols:
                    f = float(v)
                    cell.value = int(f) if f == int(f) else f
                    cell.number_format = NUMERIC_FMT
                else:
                    cell.value = v
                    cell.number_format = "General"
        dropped = [h for h in chart.headers[1:] if h not in cols]
        out_dir = Path(out_dir) if out_dir else Path.home() / "Downloads"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{product_name}.xls"
        wb.properties.creator = "尺码表生成器"
        wb.save(out)
        return WriteResult(path=out, dropped_fields=dropped, unmatched_sizes=unmatched)

    # ── 默认模板模式（原逻辑）──
    cols = _final_columns(chart)
    _validate_headers(cols)

    # 1) 清空模板 B4:H10（列头区+数据区），保留 A 列尺码标签稍后覆写
    for r in range(4, TEMPLATE_LAST_ROW + 1):
        for c in range(2, 9):
            cell = ws.cell(row=r, column=c)
            cell.value = None
            cell.number_format = "General"

    # 2) 行数自适应：图片尺码多于模板行 → 追加行（沿用上一行样式）
    n_sizes = len(chart.rows)
    if n_sizes > TEMPLATE_LAST_ROW - TEMPLATE_FIRST_ROW + 1:
        extra = n_sizes - (TEMPLATE_LAST_ROW - TEMPLATE_FIRST_ROW + 1)
        for r in range(TEMPLATE_LAST_ROW + 1, TEMPLATE_LAST_ROW + extra + 1):
            for c in range(1, len(cols) + 1):
                src = ws.cell(row=r - 1, column=c)
                dst = ws.cell(row=r, column=c)
                dst.font = copy.copy(src.font)
                dst.border = copy.copy(src.border)
                dst.alignment = copy.copy(src.alignment)
                dst.number_format = src.number_format
    last_row = TEMPLATE_FIRST_ROW + n_sizes - 1

    # 3) 少于模板行数 → 清掉多余尺码标签
    for r in range(max(TEMPLATE_FIRST_ROW, last_row + 1), TEMPLATE_LAST_ROW + 1):
        ws.cell(row=r, column=1).value = None

    # 4) 写列头（B 起；超出 H 的新列复制 B4 的表头样式）
    header_style_src = ws["B4"]
    ws.cell(row=4, column=1).value = "尺寸"
    for j, h in enumerate(cols[1:], start=2):
        cell = ws.cell(row=4, column=j)
        cell.value = h
        if j > 8:  # I 列起为模板没有的自定义列
            cell.font = copy.copy(header_style_src.font)
            cell.border = copy.copy(header_style_src.border)
            cell.alignment = copy.copy(header_style_src.alignment)

    # 5) 判定数值列：该列所有非空值都是纯数字（非区间）
    numeric_cols = set()
    for j, h in enumerate(cols):
        if j == 0:
            continue
        vals = [r[j] for r in chart.rows if j < len(r) and r[j]]
        if vals and all(isinstance(parse_number(v), float) for v in vals):
            numeric_cols.add(j)

    # 6) 写数据
    for i, row in enumerate(chart.rows):
        r = TEMPLATE_FIRST_ROW + i
        ws.cell(row=r, column=1).value = row[0] if row[0] else None
        for j in range(1, len(cols)):
            v = row[j] if j < len(row) else ""
            cell = ws.cell(row=r, column=j + 1)
            if not v:
                cell.value = None
                cell.number_format = "General"
            elif j in numeric_cols:
                f = float(v)
                cell.value = int(f) if f == int(f) else f
                cell.number_format = NUMERIC_FMT
            else:
                cell.value = v
                cell.number_format = "General"

    out_dir = Path(out_dir) if out_dir else Path.home() / "Downloads"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{product_name}.xls"
    wb.properties.creator = "尺码表生成器"
    wb.save(out)
    return WriteResult(path=out)


if __name__ == "__main__":
    import sys

    from .parse_chart import parse_image

    image, name = sys.argv[1], sys.argv[2]
    result = write_chart(parse_image(image), name)
    print("saved:", result.path)
    if result.dropped_fields:
        print("dropped:", result.dropped_fields)
