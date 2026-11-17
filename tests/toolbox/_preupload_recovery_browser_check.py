"""Explicit offline DOM check from the observed 2026-11-17 material-library search."""
import asyncio
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.async_api import async_playwright
from toolbox.drivers.preupload_adapter import LIBRARY_SEARCH_STATE_JS, DUPLICATE_IMAGES_JS, LIBRARY_REVALIDATE_JS

WORD = '1100037360134_no_existing_file_probe_20261117'
HTML = Path(__file__).with_name('fixtures').joinpath('library-empty-observed.html').read_text(encoding='utf-8-sig')

async def main():
    cases = [
        ('observed-empty-input-cleared', HTML, WORD, True),
        ('wrong-query', HTML, WORD + 'other', False),
        ('duplicate-main', HTML + HTML, WORD, False),
        ('no-main', HTML.replace('PicturesShow_PicturesShow_main__', 'unrecognized__'), WORD, False),
        ('sidebar-empty-only', '<aside>暂无图片</aside>' + HTML.replace('Empty_empty__', 'unknown__'), WORD, False),
        ('hidden-empty', HTML.replace('class="Empty_empty__', 'style="display:none" class="Empty_empty__'), WORD, False),
        ('result-photo', HTML.replace('<div class="Empty_empty__', '<img src="https://example.invalid/photo.jpg"><div class="Empty_empty__'), WORD, False),
        ('png-result-photo', HTML.replace('<div class="Empty_empty__', '<img src="https://example.invalid/photo.png"><div class="Empty_empty__'), WORD, False),
        ('busy-main', HTML.replace('class="PicturesShow_PicturesShow_main__', 'aria-busy="true" class="PicturesShow_PicturesShow_main__'), WORD, False),
        ('loading-overlay', HTML.replace('<div class="Empty_empty__', '<div class="next-loading">加载中</div><div class="Empty_empty__'), WORD, False),
        ('error-main', HTML.replace('暂无图片', '网络异常 暂无图片'), WORD, False),
        ('unrelated-notification', '<aside>发货异常 暂无数据</aside>' + HTML, WORD, True),
        ('unknown-result-region', HTML.replace('<div class="Empty_empty__', '<div>unknown results</div><div class="Empty_empty__'), WORD, False),
        ('different-art', HTML.replace('tps-400-400.png', 'another.png'), WORD, False),
    ]
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel='msedge' if sys.platform == 'win32' else 'chrome', headless=True)
        context = await browser.new_context()
        await context.route('**/*', lambda route: route.abort())
        page = await context.new_page()
        for name, markup, word, expected in cases:
            await page.set_content(markup)
            state = await page.evaluate(LIBRARY_SEARCH_STATE_JS, word)
            assert (state.get('empty') is True) == expected, (name, state)
            print('PASS', name)
        filename = '123456_abcdef_m34_01.jpg'
        card = '<div>' + filename + '<img style="width:40px;height:40px" src="https://example.invalid/old.jpg"></div>'
        scoped_cases = [
            ('empty-with-sidebar-old-key', '<aside>' + card + '</aside>' + HTML),
            ('empty-with-hidden-old-key', HTML.replace('<div class="Empty_empty__', '<div style="display:none">' + card + '</div><div class="Empty_empty__')),
        ]
        for name, markup in scoped_cases:
            await page.set_content(markup)
            rows = await page.evaluate(DUPLICATE_IMAGES_JS, {'prefix': '123456_abcdef_m34_', 'names': [filename], 'searchScoped': True})
            assert rows == [], (name, rows)
            snapshot = await page.evaluate(LIBRARY_REVALIDATE_JS, {'word': WORD, 'prefix': '123456_abcdef_m34_', 'names': [filename]})
            assert snapshot == {'state': {'ready': True, 'empty': True}, 'rows': []}, (name, snapshot)
            print('PASS', name)
        await browser.close()
    print(str(len(cases) + len(scoped_cases)) + ' offline DOM cases passed')

if __name__ == '__main__':
    asyncio.run(main())
