# -*- coding: utf-8 -*-
"""下载半身裙类目的官方尺码表模板（弹窗里的「点此下载模版」）并转存到 tests/out。"""
import shutil
import sys
import time
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL))

from uploader import browser
from uploader.taobao_flow import _dismiss_overlays, _find_product_and_open

PRODUCT = "HERLAND崔婶儿【屏风】复古优雅头层真皮半裙女秋季高腰气质A字裙"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main():
    try:
        page = browser.ensure_session(log)
        browser.close_stray_tabs()
        log("搜索商品…")
        edit = _find_product_and_open(page, PRODUCT, log)
        edit.locator("button.upload-button").wait_for(state="visible", timeout=60_000)
        edit.locator("button.upload-button").scroll_into_view_if_needed()
        edit.locator("button.upload-button").click(force=True)
        dlg = edit.locator(".next-dialog")
        dlg.wait_for(state="visible", timeout=15_000)
        log("弹窗已打开，点击「点此下载模版」…")

        with edit.expect_download(timeout=30_000) as dl:
            dlg.get_by_text("点此下载模版").click()
        download = dl.value
        out = TOOL / "tests" / "out" / f"官方模板_半身裙{download.suggested_filename and ('_' + download.suggested_filename) or ''}"
        download.save_as(str(out))
        log("模板已保存: " + str(out))
        edit.close()
        log("OK")
    except Exception as e:
        log(f"FAILED: {type(e).__name__}: {e}")
    finally:
        browser.shutdown()


if __name__ == "__main__":
    main()
