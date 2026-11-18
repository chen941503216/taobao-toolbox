"""审核人手动运行：无头真实浏览器 + 本地 HTML 检查异步尺寸表 DOM 校验。

会新建一次性浏览器上下文，拦截并中止所有网络请求，依次检查读取表单、逐格核对、
点击前安装监听及本次保存证据。只使用合成 HTML/尺码数据，不访问淘宝，不加载用户
登录档案/Cookie，不打开真实链接，不上传文件，不登记任何模块为已验证。
不会证明真实编辑页可用；默认 pytest 不收集本脚本。Codex 不运行本脚本。

用法：python -m toolbox.manual_checks.check_verification_dom [--channel chrome|msedge]
"""
import argparse
import asyncio
import json
import sys

from toolbox.compat import setup_legacy_paths
from toolbox.drivers.size_chart_verification import confirm_saved, pending_result, verify_filled

setup_legacy_paths()
from sizechart.parse_chart import Chart
from uploader.states import UploadError
from uploader.verification import FORM_READER


# 历史来源（H2 已合并退役）：sizechart-tool/manual_checks/check_verification_dom.py::HTML/CHART。
# 按真实页面探查记录补「操作」列，每行仅有「清空」文字链接，没有输入框。
# 这些定位器只属于此合成夹具，不用于真实网页。
HTML = '''<!doctype html><html><body>
<section><button class="upload-button">上传表格</button>
<table><thead><tr><th>尺码</th><th>腰围(cm)</th><th>身高(cm)区间值</th><th>操作</th></tr></thead>
<tbody><tr><td>S</td><td><input id="waist" value="64.5"></td>
<td><input value="150"><input value="155"></td><td><a>清空</a></td></tr></tbody></table></section>
<button id="submit"><span>提交宝贝信息</span></button>
<script>
window.saveMode = 'success';
document.querySelector('#submit').addEventListener('click', () => {
  if (saveMode === 'none') return;
  const message = document.createElement('div');
  message.setAttribute('role', 'alert');
  message.innerText = saveMode === 'fail' ? '提交失败' : saveMode === 'upload' ? '上传成功' : '保存成功';
  document.body.appendChild(message);
});
</script></body></html>'''
CHART = Chart(headers=['尺寸', '腰围', '身高'], rows=[['S', '64.5', '150-155']])


async def click_save(page):
    # 来源：旧 check_verification_dom.VerificationDomChecks.click_save，异步改写。
    await page.locator('#submit span').click()
    await page.evaluate('() => Promise.resolve()')


async def assert_rejected(result):
    try:
        await confirm_saved(result)
    except UploadError:
        assert not result.saved
    else:
        raise AssertionError("缺少本次可靠保存证据，却被判定为保存成功")


async def run_case(browser, case):
    # 来源：旧 check_verification_dom.VerificationDomChecks.setUp/tearDown。
    context = await browser.new_context()
    try:
        await context.route('**/*', lambda route: route.abort())
        page = await context.new_page()
        await page.set_content(HTML)
        # 来源：verification.verify_filled 的 FORM_READER，先明确测试读现状。
        snapshot = await page.evaluate(FORM_READER)
        assert snapshot and len(snapshot['headers']) == 4 and len(snapshot['rows']) == 1
        assert snapshot['headers'][-1] == '操作' and snapshot['rows'][0][-1] == '清空'
        await verify_filled(page, CHART)
        if case in ('old_success', 'removed_old_success'):
            # 来源：旧脚本 test_visible_old_success_cannot_prove_this_save / removed_old_success。
            await page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div role=alert>保存成功</div>')")
        # 来源：旧脚本 pending；异步驱动保存监听必须在以下 click_save 之前安装。
        result = await pending_result(page, CHART, 'local.xls', '待保存')
        if case == 'removed_old_success':
            # 来源：旧脚本 test_removed_old_success_does_not_block_new_save。
            await page.locator('[role=alert]').evaluate('(node) => node.remove()')
        elif case == 'upload_success':
            # 来源：旧脚本 test_upload_success_is_not_save_success。
            await page.evaluate("saveMode = 'upload'")
        elif case == 'rejected':
            # 来源：旧脚本 test_submission_rejection。
            await page.evaluate("saveMode = 'fail'")
        elif case == 'changed_at_submit':
            # 来源：旧脚本 test_changed_field_at_submit_is_not_original_chart。
            await page.locator('#waist').fill('999')
        if case == 'no_click':
            # 来源：旧脚本 test_no_submission_has_no_save_evidence。
            await page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div role=alert>保存成功</div>')")
        else:
            await click_save(page)
        if case == 'changed_at_submit':
            # 来源：旧脚本 test_changed_field_at_submit_is_not_original_chart。
            await page.locator('#waist').fill('64.5')
        if case in ('success', 'removed_old_success'):
            assert (await confirm_saved(result)).saved
        else:
            await assert_rejected(result)
    finally:
        await context.close()


async def run(channel):
    # 来源：旧脚本 setUpClass/tearDownClass；仅同步改异步，channel 按平台选。
    from playwright.async_api import async_playwright
    runtime = await async_playwright().start()
    browser = None
    cases = ('success', 'old_success', 'removed_old_success', 'upload_success',
             'rejected', 'changed_at_submit', 'no_click')
    passed = []
    try:
        browser = await runtime.chromium.launch(channel=channel, headless=True)
        for case in cases:
            await run_case(browser, case)
            passed.append(case)
    finally:
        if browser is not None:
            await browser.close()
        await runtime.stop()
    return {"source": "local_html_only", "passed": passed,
            "count": len(passed), "real_page_verified": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--channel', choices=('chrome', 'msedge'),
                        default='msedge' if sys.platform == 'win32' else 'chrome')
    args = parser.parse_args(argv)
    print(json.dumps(asyncio.run(run(args.channel)), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
