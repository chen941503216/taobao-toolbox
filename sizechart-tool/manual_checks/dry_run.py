# -*- coding: utf-8 -*-
"""首次实测：dry-run 走完整流程（登录 → 搜商品 → 编辑页 → 上传弹窗），不上传文件。

结束后浏览器保持常驻打开（供后续真实上传附着复用）。
"""
import sys
import time
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL))

from sizechart.excel_writer import write_chart
from sizechart.parse_chart import Chart
from uploader import upload

PRODUCT = "HERLAND崔婶儿【屏风】复古优雅头层真皮半裙女秋季高腰气质A字裙"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# dry-run 需要一个真实存在的文件（不会真的上传）
def main():
    dummy = write_chart(Chart(
        headers=["尺寸", "身高", "体重", "腰围", "臀围", "摆围", "裙长"],
        rows=[["XS", "150-155", "40-45", "64", "100", "111", "89"]]),
        "dryrun占位", TOOL / "tests" / "out").path

    log("启动 dry-run…")
    try:
        result = upload(PRODUCT, dummy, dry_run=True, status_cb=log)
        log("结果: " + result.message)
        log("DRY-RUN PASS")
    except Exception as e:
        log(f"DRY-RUN FAILED: {type(e).__name__}: {e}")

    # 无论成败浏览器都保持常驻（失败时方便人工查看页面现场）
    log("浏览器保持常驻打开（本进程保活 2 小时）")
    time.sleep(2 * 3600)


if __name__ == "__main__":
    main()
