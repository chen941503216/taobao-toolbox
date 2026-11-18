"""隔离 Chrome 验证视频确认加载态。默认 pytest 不启动浏览器或访问网络。

执行：.venv/bin/python tests/toolbox/_video_browser_check.py
所有 URL 都由本地 route.fulfill 响应；不连接真实浏览器或店铺。
"""
import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.async_api import async_playwright
from toolbox.drivers import video_adapter as video
from toolbox.engine.driver import DriverError

ITEM = '1099824357325'
CID = '1835728379703134'
FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures' / 'video_selector_confirm.html'


async def case(browser, mode):
    context = await browser.new_context()
    async def serve(route):
        if 'videoSelector.htm' in route.request.url:
            body = FIXTURE.read_text(encoding='utf-8')
        else:
            body = '''<!doctype html><iframe style="width:700px;height:500px"
              src="https://sucai.wangpu.taobao.com/videoSelector.htm?mode=MODE"></iframe>
              <script>window.clicks=[];window.addEventListener('message',e=>{
               if(e.data.type==='confirm'){window.clicks.push(e.data);document.querySelector('iframe').remove()}
              });</script>'''.replace('MODE', mode)
        await route.fulfill(content_type='text/html', body=body)
    await context.route('**/*', serve)
    page = await context.new_page()
    await page.goto('https://item.upload.taobao.com/sell/v2/edit.htm?itemId=' + ITEM)
    await page.locator('iframe').wait_for()
    selector = await page.locator('iframe').element_handle()
    selector = await selector.content_frame()
    await selector.wait_for_selector('button:visible')
    guard_calls = 0
    async def guard():
        nonlocal guard_calls
        guard_calls += 1
    driver = video.VideoAdapter(page, ITEM, guard=guard)
    driver.prepared = {'name': '1099824357325_uyolhs.mp4'}
    original_wait = page.wait_for_timeout
    async def local_wait(ms):
        await original_wait(min(ms, 20))
    page.wait_for_timeout = local_wait
    observations = []
    async def local_nap(a, b):
        if (a, b) == (1.0, 1.8):
            observations.append({
                'old_role_count': await selector.get_by_role('button', name=re.compile(r'^确认上传\s*\(\s*1\s*\)$')).count(),
                'state': await selector.evaluate(video.CONFIRM_BUTTONS_JS),
            })
        await asyncio.sleep(0)
    video.legacy._nap = local_nap
    async def verify(identity, kind):
        assert identity == CID and kind == '宝贝讲解'
        clicks = await page.evaluate('window.clicks')
        assert clicks == [{'type': 'confirm', 'unsafe': False, 'id': CID}]
        return True
    driver.verify = verify
    try:
        if mode in ('ready', 'hidden-old'):
            await driver._choose(selector, selector.url, CID)
            assert observations[0]['old_role_count'] == 0
            assert len(observations[0]['state']) == 1
            assert observations[0]['state'][0]['loading'] is True
            assert guard_calls >= 5
        else:
            try:
                await driver._choose(selector, selector.url, CID)
            except DriverError:
                pass
            else:
                raise AssertionError('unsafe video confirmation accepted: ' + mode)
            assert await page.evaluate('window.clicks') == []
        print('PASS video-confirm', mode, flush=True)
    finally:
        await context.close()


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel='chrome', headless=True)
        try:
            for mode in ('ready', 'hidden-old', 'duplicate-visible', 'disabled', 'aria-disabled',
                         'two-selected', 'wrong-identity', 'stuck-loading'):
                await case(browser, mode)
        finally:
            await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
