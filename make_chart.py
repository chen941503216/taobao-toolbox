# -*- coding: utf-8 -*-
"""命令行入口：python make_chart.py <截图> <商品名> [-o 输出目录] [--no-preview]

CLI 模式无预览界面，识别结果直接打印供核对；可疑格会标 ⚠（建议核对后用 GUI 或重跑）。
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sizechart.excel_writer import write_chart
from sizechart.parse_chart import parse_image


def main() -> int:
    ap = argparse.ArgumentParser(description="尺码表截图 → 平台导入模板")
    ap.add_argument("image", help="尺码表截图路径")
    ap.add_argument("product", help="商品名（输出文件名）")
    ap.add_argument("-o", "--out-dir", default=None, help="输出目录（默认 Downloads 或记忆值）")
    ap.add_argument("--no-preview", action="store_true", help="跳过打印确认，直接生成")
    args = ap.parse_args()

    chart = parse_image(args.image)
    print("识别结果（⚠=可疑，请核对）：")
    print(" | ".join(chart.headers))
    for i, row in enumerate(chart.rows):
        mark = "".join(f"⚠[{i},{j}] " for (ri, j) in chart.suspects if ri == i)
        print(" | ".join(row), mark)

    if chart.suspects and not args.no_preview:
        print("\n存在可疑单元格。回车继续生成 / 输入 n 放弃：", end=" ", flush=True)
        if input().strip().lower() == "n":
            print("已放弃。建议用 GUI 预览修正后生成。")
            return 1

    result = write_chart(chart, args.product, Path(args.out_dir) if args.out_dir else None)
    print("已生成:", result.path)
    if result.dropped_fields:
        print("注意：以下字段未写入:", "、".join(result.dropped_fields))
    if result.unmatched_sizes:
        print("注意：以下尺码未匹配模板行:", "、".join(result.unmatched_sizes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
