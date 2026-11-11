# -*- coding: utf-8 -*-
"""回归验收：原图 → (预览修正 06→90) → 生成，与用户已验证可上传的文件逐格对比。"""
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL))

from sizechart.parse_chart import parse_image, Chart
from sizechart.excel_writer import write_chart

IMAGE = Path(r"C:\Users\YYMY\.zcode\cli\image-cache\sess_f450e0f2-8e06-4c61-9553-f4ae64e302e3\image-b4172071b05c4b780e1a1c4915203111.png")
GOOD = Path(r"C:\Users\YYMY\Downloads\边水往事.xls")   # 用户 WPS 修正后实测可上传
OUT_DIR = TOOL / "tests" / "out"

from openpyxl import load_workbook


def main():
    chart = parse_image(str(IMAGE))

    # 模拟预览修正：唯一可疑格 M行裙长 06 → 90
    assert (2, 6) in chart.suspects, f"应标记 M 行裙长，实际 {chart.suspects}"
    chart.rows[2][6] = "90"
    chart.suspects.clear()

    out = write_chart(chart, "回归_边水往事", OUT_DIR).path
    print("generated:", out)

    errors = []
    with open(out, "rb") as fh:
        wb_g = load_workbook(fh)
    with open(GOOD, "rb") as fh:
        wb_e = load_workbook(fh)
    if wb_g.sheetnames != wb_e.sheetnames:
        errors.append(f"sheet names: {wb_g.sheetnames} != {wb_e.sheetnames}")

    ws_g, ws_e = wb_g["尺码表"], wb_e["尺码表"]

    # 说明行
    for coord in ("A2", "A3"):
        if ws_g[coord].value != ws_e[coord].value:
            errors.append(f"{coord} 说明行不一致")

    # 表格区 A4:H10 值 + 类型 + 数字格式
    for r in range(4, 11):
        for c in range(1, 9):
            g, e = ws_g.cell(row=r, column=c), ws_e.cell(row=r, column=c)
            if g.value != e.value:
                errors.append(f"{g.coordinate}: {g.value!r} != {e.value!r}")
            elif g.number_format != e.number_format:
                errors.append(f"{g.coordinate} fmt: {g.number_format!r} != {e.number_format!r}")
            elif type(g.value) is not type(e.value):
                errors.append(f"{g.coordinate} type: {type(g.value)} != {type(e.value)}")

    if errors:
        print(f"REGRESSION FAILED ({len(errors)}):")
        for e in errors[:20]:
            print(" -", e)
        sys.exit(1)
    print("REGRESSION PASS: 值/类型/数字格式/说明行/工作表 与已验证文件完全一致")


if __name__ == "__main__":
    main()
