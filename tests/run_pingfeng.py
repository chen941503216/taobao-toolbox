# -*- coding: utf-8 -*-
"""真实数据单品验证：屏风半裙 ← 真实尺码表（识别+云端复核）。
上传填充后停在编辑页，由用户人工核对并点「提交宝贝信息」。
"""
import sys
import time
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL))

from uploader import browser
from uploader.taobao_flow import (_dismiss_overlays, _enable_range_mode,
                                  _find_product_and_open)

SEARCH_KEY = "屏风"
FULL_TITLE = "HERLAND崔婶儿【屏风】复古优雅头层真皮半裙女秋季高腰气质A字裙"

CHART_HEADERS = ["尺寸", "身高", "体重", "腰围"]
CHART_ROWS = [
    ["XS", "150-155", "40-45", "82"],
    ["S", "155-160", "45-50", "84"],
    ["M", "160-165", "50-57.5", "86"],
    ["L", "165-170", "57.5-65", "88"],
    ["XL", "170-175", "65-70", "90"],
    ["2XL", "170-175", "70-75", "92"],
]


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main():
    from sizechart.parse_chart import Chart
    from sizechart.xls_surgery import write_surgery

    chart = Chart(headers=CHART_HEADERS, rows=CHART_ROWS)

    page = browser.ensure_session(log)
    browser.close_stray_tabs()
    log("搜索商品…")
    edit = _find_product_and_open(page, SEARCH_KEY, log)
    # 确认打开的就是目标商品
    url = edit.url or ""
    if "1098007462725" not in url:
        rows = page.locator("tr", has_text="屏风").count()
        log(f"注意：打开的商品URL不含预期ID（{url[:80]}），屏风相关行数={rows}")
        if rows != 1:
            edit.close()
            edit = _find_product_and_open(page, FULL_TITLE, log)
    log("已进入编辑页: " + (edit.url or "")[:80])

    edit.locator("button.upload-button").wait_for(state="visible", timeout=60_000)
    _enable_range_mode(edit, chart)
    log("已开启区间值开关（身高/体重）")

    edit.locator("button.upload-button").scroll_into_view_if_needed()
    edit.locator("button.upload-button").click(force=True)
    dlg = edit.locator(".next-dialog")
    dlg.wait_for(state="visible", timeout=15_000)
    log("已打开上传弹窗，下载类目模板…")

    import tempfile
    with tempfile.TemporaryDirectory() as td:
        with edit.expect_download(timeout=30_000) as dl:
            dlg.get_by_text("点此下载模版").click(force=True)
        tpl = Path(td) / "cat.xls"
        dl.value.save_as(str(tpl))
        xls, dropped, unmatched = write_surgery(chart, "屏风", TOOL / "tests" / "out", tpl)
        log(f"已生成 {xls.name} dropped={dropped} unmatched={unmatched}")

    fi = dlg.locator('input[type=file][accept=".xls,.xlsx"]')
    fi.set_input_files(str(xls))
    log("文件已提交，等待平台受理…")

    deadline = time.time() + 60
    while time.time() < deadline:
        if edit.get_by_text("上传文件不符合模板").count() > 0:
            log("❌ 平台拒收（不符合模板）")
            return 1
        if edit.get_by_text("快马加鞭").count() > 0 or edit.get_by_text("上传成功").count() > 0:
            break
        edit.wait_for_timeout(1500)
    else:
        log("❌ 60秒未受理")
        return 1

    ok = dlg.get_by_role("button", name="确定")
    if ok.count() >= 1:
        ok.first.click(force=True)
    edit.wait_for_timeout(3000)
    log("平台受理 ✓ 已点确定")

    vals = edit.evaluate(
        "() => { const b=document.querySelector('button.upload-button');"
        " let x=b; for(let i=0;i<8;i++){ if(x.querySelectorAll('input').length>6) break; x=x.parentElement;}"
        " return [...x.querySelectorAll('input')].map(i=>i.value).filter(v=>v!==''); }")
    log("表单实际值: " + str(vals))

    expect_flat = ["150", "155", "40", "45", "82", "155", "160", "45", "50", "84",
                   "160", "165", "50", "57.5", "86", "165", "170", "57.5", "65", "88",
                   "170", "175", "65", "70", "90", "170", "175", "70", "75", "92"]
    missing = [v for i, v in enumerate(expect_flat) if vals.count(v) < expect_flat[:i + 1].count(v)]
    if not missing:
        log("✅ 全部 30 个期望值都在表单中")
    else:
        log(f"⚠ 以下期望值未找到: {missing}（请人工核对）")

    edit.bring_to_front()
    browser.save_state()
    log("已停在编辑页等你核对 —— 确认无误后请手动点「提交宝贝信息」")
    # 进程保活：浏览器必须保持打开供人工核对（进程退出=浏览器关闭）
    log("（保活中，提交完成后可随时让我停掉）")
    time.sleep(2 * 3600)
    return 0


if __name__ == "__main__":
    sys.exit(main())
