"""显式运行的隔离浏览器回归：真实 DOM，所有请求拦截，无店铺或外网。"""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.async_api import async_playwright
from toolbox.drivers import sku_adapter as sku
from toolbox.engine.driver import DriverError
OLD_BLACK, OLD_WHITE = 'O1CN01black_!!123.jpg', 'O1CN01white_!!123.jpg'


def rows():
    return [{'skuId': 100 + i, 'salePropKey': 'black_' + size, 'skuPrice': '306.00',
             'skuStock': 994, 'props': [
                 {'name': 'p-1627207', 'value': 1, 'text': '黑色', 'img': '//img.alicdn.com/' + OLD_BLACK},
                 {'name': 'p-20518', 'value': i, 'text': size}]} for i, size in enumerate(('XS', 'S'))]

URL = 'https://item.upload.taobao.com/sell/v2/edit.htm?itemId=1101170932942'
PIC = '<img style="width:30px;height:30px" src="//img.alicdn.com/{}" {}>'


def row_html(image_class='', badge='1', extra='', hidden=False, empty=False):
    image = '<div class="sell-color-option-image-empty">添加</div>' if empty else PIC.format(OLD_BLACK, 'class="' + image_class + '"')
    badge_html = '' if badge is None else '<span class="image-count-badge">' + badge + '</span>'
    return '<div class="sell-color-item-wrap" ' + ('style="display:none"' if hidden else '') + '><input placeholder="主色(必选)" value="黑色"><div class="sell-color-option-image-upload"><div class="sell-color-option-image-entry" aria-haspopup="true" aria-expanded="false">' + image + badge_html + extra + '</div></div></div>'


async def main():
    failures = []
    cases = [
        ('observed-no-image-class', row_html(), True),
        ('legacy-image-class', row_html('image-item', None).replace('class="sell-color-option-image-entry"', ''), True),
        ('renamed-style-class', row_html('future-image-style'), True),
        ('hidden-old-image', row_html(extra='<div style="display:none">' + PIC.format(OLD_WHITE, '') + '</div>'), True),
        ('hidden-empty-placeholder', row_html(extra='<div class="sell-color-option-image-empty" style="display:none"></div>'), True),
        ('hidden-color-row', row_html() + row_html(hidden=True), True),
        ('known-empty-slot', row_html(empty=True, badge=None), True),
        ('size-row-is-not-color', row_html('image-item', None).replace('class="sell-color-option-image-entry"', '') + '<div class="sell-color-item-wrap"><input placeholder="尺码" value="M"></div>', True),
        ('new-entry-without-count', row_html(badge=None), False),
        ('visible-image-and-empty', row_html(extra='<div class="sell-color-option-image-empty">添加</div>'), False),
        ('two-visible-images', row_html(extra=PIC.format(OLD_WHITE, '')), False),
        ('multi-image-badge', row_html('image-item', '2'), False),
        ('unknown-image-badge', row_html('image-item', '?'), False),
        ('duplicate-image-badge', row_html('image-item', '1', '<span class="image-count-badge">1</span>'), False),
        ('hidden-multi-image-badge', row_html('image-item', '2').replace('class="image-count-badge"', 'class="image-count-badge" style="display:none"'), False),
        ('duplicate-container', row_html('image-item', None).replace('</div></div></div>', '</div></div><div class="sell-color-option-image-upload" style="width:10px;height:10px"></div></div>'), False),
        ('outside-image-only', '<div class="sell-color-item-wrap"><input placeholder="主色(必选)" value="黑色">' + PIC.format(OLD_BLACK, '') + '</div>', False),
        ('empty-disagrees-with-model', row_html(empty=True, badge=None), False),
        ('image-disagrees-with-model', row_html(), False),
        ('nondefault-color-with-size-row', row_html().replace('placeholder="主色(必选)"', 'placeholder="款式"') + '<div class="sell-color-item-wrap"><input placeholder="尺码" value="M"></div>', True),
    ]
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel='msedge' if sys.platform == 'win32' else 'chrome', headless=True)
        try:
            for label, html, allowed in cases:
                model = deepcopy(rows()[:2])
                if label == 'known-empty-slot':
                    for row in model: row['props'][0]['img'] = None
                if label == 'image-disagrees-with-model':
                    for row in model: row['props'][0]['img'] = '//img.alicdn.com/' + OLD_WHITE
                if label == 'nondefault-color-with-size-row':
                    for row in model: row['props'][0]['name'] = 'p-1627208'
                document = '<!doctype html><meta charset="utf-8"><div id="sell-field-sku"></div>' + html + '''<script>
                const field=document.getElementById('sell-field-sku');
                const root={stateNode:{}};const wrapper={memoizedProps:{name:'sku',value:MODEL},return:root};
                const host={stateNode:field,memoizedProps:{},return:wrapper};root.child=wrapper;wrapper.child=host;root.stateNode.current=root;field.__reactFiber$fixture=host;
                </script>'''.replace('MODEL', json.dumps(model))
                context = await browser.new_context()
                async def route(r):
                    await r.fulfill(content_type='text/html', body=document) if r.request.is_navigation_request() else await r.fulfill(status=204, body='')
                await context.route('**/*', route)
                page = await context.new_page()
                await page.goto(URL)
                async def guard():
                    assert page.url == URL
                adapter = sku.SkuImageAdapter(page, '1101170932942', guard=guard)
                before = await page.content()
                error = ''
                try:
                    result = await adapter.read()
                    assert result['colors'] == ['黑色'] and result['model'] == model
                    passed = True
                except DriverError as exc:
                    passed, error = False, str(exc)
                if label in ('empty-disagrees-with-model', 'image-disagrees-with-model'):
                    assert '图片与 SKU 模型不一致' in error, (label, error)
                assert before == await page.content(), 'Read mutated DOM: ' + label
                if label == 'observed-no-image-class' and passed:
                    # 新入口只证实可读取；没有匹配菜单时绝不可凭缩略图猜测点击。
                    adapter.scope = page
                    clicks = []
                    await page.expose_function('recordClick', lambda: clicks.append(True))
                    await page.evaluate("document.addEventListener('click', () => window.recordClick())")
                    try:
                        await adapter._replace_color('黑色', {'key': OLD_WHITE})
                    except DriverError:
                        pass
                    else:
                        raise AssertionError('Unproven replacement menu accepted')
                    assert not clicks
                if passed != allowed:
                    failures.append((label, allowed, error))
                    print('FAIL', label, 'expected', allowed, error, flush=True)
                else:
                    print('PASS', label, flush=True)
                await context.close()
        finally:
            await browser.close()
    assert not failures, failures
    print('ALL', len(cases), 'DOM CASES PASSED')


if __name__ == '__main__':
    asyncio.run(main())
