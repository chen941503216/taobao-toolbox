"""同名副本只读查库：原搜索在假页面执行，归属 JS 在内存假 DOM 执行。"""
import asyncio
import json
import subprocess

import pytest
from playwright._impl._driver import compute_driver_executable

from toolbox.drivers import preupload_adapter
from toolbox.drivers.image_adapter import validate_image_names
from toolbox.drivers.preupload_adapter import DUPLICATE_IMAGES_JS
from toolbox.engine.driver import DriverError
from task_runner.executors import taobao_list_real as listing
from tests.toolbox.test_image_adapter import ITEM, REAL_KEY, REAL_URL, material
from tests.toolbox.test_preupload_adapter import Page, uploader


OTHER_KEY = 'O1CN01another_!!3066501817.jpg'
OTHER_URL = 'https://img.alicdn.com/imgextra/i1/3066501817/' + OTHER_KEY + '_120x120q90?t=1'


class SearchPage(Page):
    def __init__(self):
        super().__init__()
        self.typed, self.reads = [], []
        self.rows = []
        self.captcha_after_read = False
        self.keyboard.type = self.type_character

    async def type_character(self, character):
        self.typed.append(character)

    async def evaluate(self, expression, *args):
        if expression == DUPLICATE_IMAGES_JS:
            self.reads.append(args[0])
            if self.captcha_after_read:
                self.captcha = True
            return self.rows
        return await super().evaluate(expression)


@pytest.mark.parametrize('module', ['images_34', 'images_11', 'long_image', 'detail'])
def test_original_search_runs_once_for_module_without_upload_or_ledger(tmp_path, monkeypatch, module):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path, module)
    names = validate_image_names(ITEM, module, mat)
    page = SearchPage()
    page.rows = [
        {'name': names[0], 'src': REAL_URL},
        {'name': names[0], 'src': OTHER_URL},
        {'name': names[0], 'src': REAL_URL + '?another-size=1'},
        {'name': names[0], 'src': '/icon.svg'},
        {'name': 'another_module_01.jpg', 'src': REAL_URL},
        {'name': names[1], 'src': OTHER_URL},
        None,
    ]
    for function in ('load_ledger', 'append_ledger'):
        monkeypatch.setattr(preupload_adapter, function, lambda *a, **kw: pytest.fail('must not upload/read/write ledger'))
    result = asyncio.run(up.lookup_duplicates(page, ITEM, module, mat))
    assert result == {names[0]: [REAL_KEY, OTHER_KEY], names[1]: [OTHER_KEY]}
    assert len(page.visits) == 1
    prefix = names[0].rsplit('_', 1)[0] + '_'
    assert ''.join(page.typed) == prefix
    assert page.reads == [{'prefix': prefix, 'names': names}]
    assert page.rounds == []
    assert not up.ledger_path.exists()
    assert any(7 <= wait <= 11 for wait in up.waits)
    assert any(4 <= wait <= 6 for wait in up.waits)


def test_missing_or_paginated_results_are_not_researched(tmp_path, monkeypatch):
    up, page = uploader(tmp_path, monkeypatch), SearchPage()
    mat = material(tmp_path)
    names = validate_image_names(ITEM, mat.module, mat)
    assert asyncio.run(up.lookup_duplicates(page, ITEM, mat.module, mat)) == {name: [] for name in names}
    assert len(page.reads) == 1
    assert ''.join(page.typed) == names[0].rsplit('_', 1)[0] + '_'


@pytest.mark.parametrize('when', ['open', 'after_read'])
def test_original_captcha_guard_stops_readonly_lookup(tmp_path, monkeypatch, when):
    up, page = uploader(tmp_path, monkeypatch), SearchPage()
    page.captcha = when == 'open'
    page.captcha_after_read = when == 'after_read'
    mat = material(tmp_path)
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.lookup_duplicates(page, ITEM, mat.module, mat))
    assert caught.value.kind == 'captcha'
    assert caught.value.module == mat.module
    assert len(page.reads) == (1 if when == 'after_read' else 0)
    assert page.shots


def test_failed_captcha_screenshot_does_not_hide_attention(tmp_path, monkeypatch):
    up, page = uploader(tmp_path, monkeypatch), SearchPage()
    page.captcha, page.fail_shot = True, True
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.lookup_duplicates(page, ITEM, 'images_34', material(tmp_path)))
    assert caught.value.kind == 'captcha'


def test_captcha_appearing_during_search_stops_before_reading_keys(tmp_path, monkeypatch):
    up, page = uploader(tmp_path, monkeypatch), SearchPage()
    async def press(key):
        if key == 'Enter':
            page.captcha = True
    page.keyboard.press = press
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.lookup_duplicates(page, ITEM, 'images_34', material(tmp_path)))
    assert caught.value.kind == 'captcha'
    assert page.reads == []


def test_risk_widget_appearing_after_reading_keys_still_requires_attention(tmp_path, monkeypatch):
    up, page = uploader(tmp_path, monkeypatch), SearchPage()
    async def risk_visible(active_page):
        assert active_page is page
        return bool(page.reads)
    monkeypatch.setattr(listing, 'risk_widget_visible', risk_visible)
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.lookup_duplicates(page, ITEM, 'images_34', material(tmp_path)))
    assert caught.value.kind == 'captcha'
    assert len(page.reads) == 1


# Playwright 已依赖并自带 Node。这里只执行字符串函数和内存树，既不启浏览器，
# 也不调用 driver CLI、页面或网络；没有引入 jsdom 等第三方依赖。
FAKE_DOM_JS = r"""
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
class Element {
    constructor(data, parent = null) {
        this.tag = data.tag || 'div';
        this.text = data.text || '';
        this.src = data.src || '';
        this.parentElement = parent;
        this.children = (data.children || []).map(child => new Element(child, this));
    }
    get innerText() { return [this.text, ...this.children.map(c => c.innerText)].join('\n'); }
    querySelectorAll(selector) {
        if (selector !== 'img') throw Error('unexpected selector');
        return this.children.flatMap(c => [
            ...(c.tag === 'img' ? [c] : []), ...c.querySelectorAll(selector)
        ]);
    }
}
const root = new Element({tag: 'html', children: [{tag: 'body', children: input.children}]});
global.document = {documentElement: root, body: root.children[0],
    querySelectorAll: selector => root.querySelectorAll(selector)};
const read = eval('(' + input.script + ')');
process.stdout.write(JSON.stringify(read(input.args)));
"""


NAME = '1099264469298_abcdef_m11_01.jpg'
SECOND = '1099264469298_abcdef_m11_02.jpg'
PREFIX = '1099264469298_abcdef_m11_'


def pic(src=REAL_URL):
    return {'tag': 'img', 'src': src}


def card(name=NAME, src=REAL_URL):
    return {'children': [{'children': [pic(src)]}, {'tag': 'span', 'text': name}]}


@pytest.mark.parametrize('children,expected', [
    ([card()], [{'name': NAME, 'src': REAL_URL}]),
    ([card(), card(NAME, OTHER_URL)], [{'name': NAME, 'src': REAL_URL}, {'name': NAME, 'src': OTHER_URL}]),
    # 最近的独立卡有效，即使更高层同时包含多个模块文件名。
    ([{'children': [card(), card(SECOND, OTHER_URL)]}],
     [{'name': NAME, 'src': REAL_URL}, {'name': SECOND, 'src': OTHER_URL}]),
    ([{'text': NAME + '\n' + SECOND, 'children': [pic()]}], []),
    ([{'text': NAME + '\n' + NAME, 'children': [pic()]}], []),
    # 不在 wanted 里的本模块名仍计入歧义，不能被漏掉后误归属。
    ([{'text': NAME + '\n' + PREFIX + '03.jpg', 'children': [pic()]}], []),
    # 审核人 2026-11-12 按探查第 20 条的原始数据修正：真实图片卡里除缩略图外还有操作图标
    # （.svg / tps-72-72.png），它们不是候选缩略图，不应让整张卡被拒绝。
    ([{'text': NAME, 'children': [pic(), pic('/notice.svg')]}], [{'name': NAME, 'src': REAL_URL}]),
    ([{'text': NAME, 'children': [pic(), pic('https://img.alicdn.com/imgextra/i3/O1CN01ItZEEl1zT415gP6rB_!!6000000006714-2-tps-72-72.png')]}],
     [{'name': NAME, 'src': REAL_URL}]),
    # 最近的命名祖先里有两张 .jpg 候选图时拒绝，也不向上拼出另一种解释。
    ([{'text': NAME, 'children': [pic(), pic(OTHER_URL)]}], []),
    ([{'children': [pic(OTHER_URL), card()]}], [{'name': NAME, 'src': REAL_URL}]),
    ([pic(OTHER_URL), card()], [{'name': NAME, 'src': REAL_URL}]),
    # body 不作为归属卡；只有游离文件名和公告图片时没有证据。
    ([pic(OTHER_URL), {'text': NAME}], []),
    ([card('prefix' + NAME), card(NAME + '.backup')], []),
    ([card(NAME[:-4]), card('something_else_01.jpg')], []),
])
def test_actual_read_script_uses_nearest_unambiguous_image_card(children, expected):
    node, _ = compute_driver_executable()
    result = subprocess.run(
        [node, '-e', FAKE_DOM_JS],
        input=json.dumps({'script': DUPLICATE_IMAGES_JS, 'children': children,
                          'args': {'prefix': PREFIX, 'names': [NAME, SECOND]}}),
        text=True, capture_output=True, timeout=10, check=True,
    )
    assert json.loads(result.stdout) == expected
