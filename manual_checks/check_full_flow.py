# -*- coding: utf-8 -*-
"""单进程全流程实测：登录(Cookie恢复) → 搜商品 → 编辑页 → 上传表格(真实文件)
→ 验证表单填充 → 关闭标签(不提交，商品零改动) → 浏览器常驻。
"""
import sys
import time
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL))

from sizechart.excel_writer import write_chart
from sizechart.parse_chart import Chart
from uploader import upload, browser

PRODUCT = "HERLAND崔婶儿【屏风】复古优雅头层真皮半裙女秋季高腰气质A字裙"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


    # 两行测试数据：类目模板缺少的字段追加为自定义列，不允许静默裁剪。
def main():
    test_chart = Chart(
        headers=["尺寸", "身高", "体重", "腰围", "臀围", "摆围", "裙长"],
        rows=[["XS", "150-155", "40-45", "64", "100", "111", "89"],
              ["S", "155-160", "45-50", "66", "102", "113", "89.5"]])

    try:
        result = upload(PRODUCT, chart=test_chart, out_dir=TOOL / "tests" / "out",
                        dry_run=False, submit=False, status_cb=log)
        log("结果: " + result.message)

        # 验证：编辑页表单里应出现上传的值（150-155 / 40-45）
        page = None
        for p in browser._context.pages:
            if "publish.htm" in (p.url or ""):
                page = p
                break
        if page is None:
            log("校验失败：找不到编辑页标签")
            sys.exit(1)
        page.wait_for_timeout(2000)
        found = []
        for val in ["150-155", "40-45", "64", "66"]:
            n = page.get_by_text(val, exact=True).count() + page.locator(f'input[value="{val}"]').count()
            found.append(f"{val}×{n}")
        log("表单填充校验: " + " ".join(found))
        if all("×0" not in f for f in found):
            log("FULL-FLOW PASS ✅ （未提交，商品无改动）")
            page.close()
            log("编辑页已关闭（未提交，改动不生效）")
        else:
            log("有值未出现在表单，请人工查看浏览器窗口")
    except Exception as e:
        log(f"FULL-FLOW FAILED: {type(e).__name__}: {e}")

    log("浏览器保持常驻打开（保活 2 小时）")
    time.sleep(2 * 3600)


if __name__ == "__main__":
    main()
