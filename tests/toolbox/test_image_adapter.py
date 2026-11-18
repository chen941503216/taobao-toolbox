"""阶段 5a：原图片方法在纯假页面上执行；不启动浏览器或访问网络。"""
import asyncio
import os
import re
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from toolbox.drivers.image_adapter import (
    DETAIL_PICK_JS, IMAGE_CARDS, ImagePublisherAdapter, MissingPreuploadedError,
    append_ledger, image_file_key, md5_of, validate_image_names,
)
from toolbox.engine.driver import DriverError
from toolbox.materials.naming import fingerprint_files
from toolbox.models import Precheck
from task_runner.executors import taobao_list_real as legacy


ITEM = '1099264469298'
REAL_URL = '//img.alicdn.com/imgextra/i2/3066501817/O1CN01tsOPyyQ7mLL1pITk_!!3066501817.jpg_320x320q80_.webp'
REAL_KEY = 'O1CN01tsOPyyQ7mLL1pITk_!!3066501817.jpg'


def material(tmp_path, module='images_34', count=2):
    files = []
    for index in range(count):
        path = tmp_path / '{}.jpeg'.format(index + 1)
        Image.new('RGB', (30, 40), (index * 80, 0, 0)).save(path, 'JPEG')
        files.append(path)
    return Precheck(module, 'ready', files=files, fingerprint=fingerprint_files(files))


@pytest.mark.parametrize('url', [REAL_URL, 'https:' + REAL_URL,
                                'http://other.example/a/' + REAL_KEY,
                                REAL_URL + '?x=1#fragment',
                                '//cdn.example/' + REAL_KEY])
def test_real_file_key_is_stable_across_domains_and_sizes(url):
    assert image_file_key(url) == REAL_KEY


@pytest.mark.parametrize('url', [None, '', '/ordinary.jpg', '/O1CNpicture',
                                '/O1CNpicture.svg', '/prefixO1CNx.jpg',
                                '/O1CNx.jpg/unrelated.png', '/O1CNx.jpg.exe',
                                'https://[broken'])
def test_unknown_file_keys_are_not_evidence(url):
    assert image_file_key(url) is None


def test_key_extension_is_preserved_and_no_false_equality():
    assert image_file_key('/O1CNabc_!!123.png_50x50.jpg') == 'O1CNabc_!!123.png'
    assert image_file_key('/O1CNabc_!!123.webp') == 'O1CNabc_!!123.webp'
    assert image_file_key('/O1CNdef_!!123.png') != image_file_key('/O1CNabc_!!123.png')


@pytest.mark.parametrize('module', list(IMAGE_CARDS))
def test_names_use_original_function_and_group_fingerprint(tmp_path, module):
    mat = material(tmp_path, module)
    names = validate_image_names(ITEM, module, mat)
    info = {'merchant_code': ITEM + '_' + mat.fingerprint[:6]}
    assert legacy.image_code(info) == info['merchant_code']
    assert re.fullmatch('[A-Za-z0-9_-]+', legacy.image_code(info))
    assert names == [legacy.image_name(info, IMAGE_CARDS[module][1], index)
                     for index in range(1, len(mat.files) + 1)]
    assert all(len(name.rsplit('.', 1)[0]) <= 32 for name in names)
    Image.new('RGB', (30, 40), 'white').save(mat.files[0], 'JPEG')
    mat.fingerprint = fingerprint_files(mat.files)
    assert all(old != new for old, new in zip(names, validate_image_names(ITEM, module, mat)))


def test_detail_name_limit_counts_stem_only(tmp_path):
    # 审核人 2026-11-12 澄清：32 个字符的上限只算主干。13 位 ID 的详情图主干 31 个字符，应通过。
    mat = material(tmp_path, 'detail')
    names = validate_image_names(ITEM, 'detail', mat)
    assert len(ITEM) == 13 and len(names[0].rsplit('.', 1)[0]) == 31
    with pytest.raises(DriverError, match='超过 32 字符') as caught:
        validate_image_names(ITEM + '00', 'detail', mat)      # 15 位 ID → 主干 33
    assert caught.value.kind == 'invalid_material'


def test_invalid_fingerprint_and_oversized_id_fail_closed(tmp_path):
    mat = material(tmp_path)
    with pytest.raises(DriverError, match='超过 32'):
        validate_image_names(ITEM + '000000', 'images_34', mat)   # 19 位 ID → 主干 33
    mat.fingerprint = 'bad'
    with pytest.raises(DriverError, match='指纹'):
        validate_image_names(ITEM, 'images_34', mat)


def test_detail_limit_and_filter_match_original_rule(tmp_path):
    mat = material(tmp_path, 'detail', 1)
    mat.files = mat.files * 101
    with pytest.raises(DriverError, match='100 张'):
        validate_image_names('1234567890', 'detail', mat)
    mat.files = mat.files[:1]
    Image.new('RGB', (30, 61)).save(mat.files[0], 'JPEG')
    assert legacy.detail_too_tall(mat.files[0])
    with pytest.raises(DriverError, match='高/宽 > 2'):
        validate_image_names('1234567890', 'detail', mat)
    Image.new('RGB', (30, 60)).save(mat.files[0], 'JPEG')
    assert not legacy.detail_too_tall(mat.files[0])
    assert validate_image_names('1234567890', 'detail', mat)


class Locator:
    def __init__(self, page, selector, has_text=None):
        self.page, self.selector, self.has_text = page, selector, has_text

    @property
    def first(self):
        return self

    def filter(self, **kwargs):
        if kwargs.get('has_text'):
            self.has_text = kwargs['has_text']
        return self

    async def count(self):
        if self.selector == '.next-dialog:visible' or '[aria-busy=' in self.selector:
            return 0
        if 'PicList_PicturesShow_main-show' in self.selector and not hasattr(self, 'title'):
            return len(self.page.library)
        return 1

    async def is_enabled(self):
        return True

    async def input_value(self):
        return self.page.word

    def nth(self, index):
        card = Locator(self.page, self.selector)
        card.title = self.page.library[index]
        return card

    def locator(self, selector):
        child = Locator(self.page, selector)
        child.title = self.title
        return child

    async def inner_text(self):
        return self.title

    async def get_attribute(self, name):
        return REAL_URL if name == 'src' else None

    async def is_visible(self):
        return True

    async def scroll_into_view_if_needed(self):
        pass

    async def hover(self):
        pass

    async def click(self):
        if 'PicList_PicturesShow_main-show' in self.selector:
            self.page.filled.append(REAL_URL)
        elif self.has_text == '删除':
            self.page.filled.pop(0)


class Chooser:
    def __init__(self, page):
        self.page = page

    async def set_files(self, files):
        self.page.uploads.extend(Path(path) for path in files)


class ChooserContext:
    def __init__(self, page):
        self.page = page

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    @property
    async def value(self):
        return Chooser(self.page)


class Selector:
    url = 'https://fixture.invalid/sucai-selector-ng'

    def __init__(self, page):
        self.page = page

    def is_detached(self):
        return False

    def locator(self, selector, has_text=None):
        return Locator(self.page, selector, has_text)

    async def evaluate(self, script, arg=None):
        if script == legacy.CAPTCHA_JS:
            return None
        if script == legacy.SELECTOR_TITLES_JS:
            return list(self.page.library)
        if 'J_MIDDLEWARE_FRAME_WIDGET' in script:
            return False
        if 'open:true' in script or 'open: true' in script:
            return {'open': True, 'ok': True}
        if 'const names = p.names' in script:
            self.page.selected = arg['names']
            return len(self.page.selected)
        if 'if (/^确定/' in script:
            self.page.detail = [REAL_URL] * len(self.page.selected)
            return '确定（{}）'.format(len(self.page.selected))
        if 'return t;' in script and '本地上传' not in script:
            return '确定'
        if 'PicList_PicturesShow_main-show' in script:
            if '.length' in script:
                return len(self.page.uploads)
            return []
        return True


class Page:
    def __init__(self):
        self.filled, self.detail, self.uploads, self.selected = [], [], [], []
        self.library = []
        self.word = ""
        self.url = 'https://item.upload.taobao.com/sell/v2/publish.htm?itemId=' + ITEM
        self.card_label = '3:4主图'
        self.frames = [Selector(self)]
        self.mouse = SimpleNamespace(move=self.mouse_action, click=self.open_picker)
        self.keyboard = SimpleNamespace(press=self.mouse_action, type=self.type_word)

    async def type_word(self, word, **kwargs):
        self.word = word

    async def mouse_action(self, *args, **kwargs):
        pass

    async def open_picker(self, *args, **kwargs):
        self.frames.append(Selector(self))

    def locator(self, selector, has_text=None):
        return Locator(self, selector, has_text)

    def expect_file_chooser(self, **kwargs):
        return ChooserContext(self)

    async def evaluate(self, script, arg=None):
        if script == legacy.CAPTCHA_JS:
            return None
        if 'document.body' in script:
            return ''
        if script == legacy.CARD_IMAGE_SOURCES_JS:
            return {self.card_label: list(self.filled)}
        if script in (legacy.LONG_SPLIT_JS, legacy.IMG_CROP_JS):
            return None
        if 'map(x => !!x.querySelector' in script:
            return [True] * len(self.filled) + [False] * 5
        if 'const d = [...w.querySelectorAll' in script:
            return {'x': 10, 'y': 10} if self.filled else None
        if 'i.getAttribute' in script:
            self.card_label = arg
            return list(self.filled)
        if 'let xy = null' in script:
            return {'x': 10, 'y': 10}
        if "desc.querySelectorAll" in script and "=== '清空'" in script:
            self.detail = []
            return True
        if "desc.querySelectorAll" in script and "=== '图片'" in script:
            self.frames.append(Selector(self))
            return True
        if "#sell-field-descRepublicOfSell img').length" in script:
            return len(self.detail)
        if "img.getAttribute('src')" in script:
            return self.detail
        return True

    async def evaluate_handle(self, script, arg=None):
        assert script in (legacy.CARD_IMAGE_TRIGGER_JS, legacy.CARD_DELETE_MENU_JS)
        assert arg == {'label': self.card_label, 'sources': list(self.filled)}
        locator = Locator(self, 'ul.sell-component-material-item-media-operator li', '删除')
        class Handle:
            def as_element(self):
                return locator
            async def dispose(self):
                pass
        return Handle()


@pytest.fixture
def virtual_sleep(monkeypatch):
    waits = []
    async def sleep(seconds):
        waits.append(seconds)
    monkeypatch.setattr(legacy, '_sleep', sleep)
    return waits


def test_native_adapter_does_not_inherit_legacy_publisher_or_create_dirs(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('must not read 商品信息.json or inspect old material folders')
    monkeypatch.setattr(legacy.RealPublisher, '__init__', forbidden)
    adapter = ImagePublisherAdapter(Page(), ITEM, 'images_34', output_dir=tmp_path)
    assert ImagePublisherAdapter.__bases__ == (object,)
    for name in ('_card_tile_srcs', '_clear_card', '_upload_card_images', 'fill_detail'):
        assert hasattr(adapter, name)
    assert not adapter.out.exists()


def record_preuploaded(adapter):
    adapter.ledger_path.parent.mkdir(parents=True, exist_ok=True)
    for name, source in zip(adapter.names, adapter.files):
        append_ledger({'type': 'file', 'status': 'ok', 'name': name,
                       'md5': md5_of(source), 'url': REAL_URL, 'via': 'response'}, adapter.ledger_path)
    adapter.page.library = adapter.names


@pytest.mark.parametrize('module', list(IMAGE_CARDS))
def test_original_card_read_delete_upload_without_env_ledger_mutation(tmp_path, monkeypatch, virtual_sleep, module):
    mat = material(tmp_path, module)
    page = Page()
    page.filled = [REAL_URL]
    adapter = ImagePublisherAdapter(page, ITEM, module, mat, tmp_path / 'data')
    record_preuploaded(adapter)
    label, kind = IMAGE_CARDS[module]
    monkeypatch.setenv('PREUPLOAD_LEDGER', '/forbidden/scripts/preupload_ledger.jsonl')

    async def exercise():
        assert await adapter._card_tile_srcs(label) == [REAL_URL]
        assert await adapter._clear_card(label)
        assert await adapter._card_tile_srcs(label) == []
        assert await adapter.upload() == len(mat.files)
    asyncio.run(exercise())

    assert os.environ['PREUPLOAD_LEDGER'] == '/forbidden/scripts/preupload_ledger.jsonl'
    assert adapter.ledger_path.exists()
    assert page.uploads == []
    assert virtual_sleep[:4] == [0.8, 0.4, 1.0, 1.0]


def test_original_detail_receives_only_accepted_files_in_precheck_order(tmp_path, monkeypatch, virtual_sleep):
    mat = material(tmp_path, 'detail', 3)
    # 顺序以预检传入为准，且原素材扩展名为 .jpeg；内部副本只改名字、不改内容。
    mat.files = [mat.files[2], mat.files[0], mat.files[1]]
    mat.fingerprint = fingerprint_files(mat.files)
    page = Page()
    adapter = ImagePublisherAdapter(page, '1234567890', 'detail', mat, tmp_path / 'data')
    record_preuploaded(adapter)
    monkeypatch.setenv('PREUPLOAD_LEDGER', '/forbidden/scripts/preupload_ledger.jsonl')
    result = asyncio.run(adapter.upload())
    assert result == {'uploaded': 3, 'picked': 3, 'module_imgs': 3}
    assert os.environ['PREUPLOAD_LEDGER'] == '/forbidden/scripts/preupload_ledger.jsonl'
    assert page.uploads == []
    assert [path.read_bytes() for path in sorted((adapter.folder / '详情图').iterdir())] == [path.read_bytes() for path in mat.files]
    assert [path.name for path in sorted((adapter.folder / '详情图').iterdir())] == ['001.jpg', '002.jpg', '003.jpg']
    assert adapter.ledger_path.exists()


def test_select_card_disambiguates_duplicate_titles_by_expected_key(tmp_path):
    wrong_key = 'O1CN01OLD_!!123.jpg'
    want_key = 'O1CN01WANT_!!123.jpg'
    stem = ITEM + '_abc123_m34_01'

    class FakeCard:
        def __init__(self, title_text, src_url):
            self.title_text = title_text
            self.src_url = src_url

        def locator(self, selector):
            class Child:
                def __init__(self, parent, sel):
                    self.parent, self.sel = parent, sel

                async def count(self):
                    return 1

                async def inner_text(self):
                    return self.parent.title_text

                async def get_attribute(self, attr):
                    assert attr == 'src'
                    return self.parent.src_url
            return Child(self, selector)

    class FakeCollection:
        def __init__(self, items):
            self.items = items

        async def count(self):
            return len(self.items)

        def nth(self, index):
            return self.items[index]

    fallback = FakeCard(stem + '.jpg', '//img.alicdn.com/' + wrong_key)
    wanted = FakeCard(stem + '.jpg', '//img.alicdn.com/' + want_key)
    sel = SimpleNamespace(locator=lambda selector, **kw: FakeCollection([fallback, wanted]))
    old_exact = legacy.exact_title_card
    legacy.exact_title_card = lambda s, st: fallback
    try:
        adapter = ImagePublisherAdapter(Page(), ITEM, 'images_34', material(tmp_path), tmp_path / 'data')
        picked = asyncio.run(adapter._select_card(sel, stem + ".jpg", expected_key=want_key))
        assert picked is wanted
    finally:
        legacy.exact_title_card = old_exact


def test_detail_pick_js_selects_ascending_names_and_matching_keys():
    import subprocess
    from playwright._impl._driver import compute_driver_executable

    js = r"""
    const fn = eval('(' + process.argv[1] + ')');
    class El {
        constructor(title, src, checked = false) {
            this.offsetParent = {};
            this._title = title;
            this._src = src;
            this.cb = {checked, clicks: 0, click() { this.checked = !this.checked; this.clicks++; }};
        }
        querySelector(sel) {
            if (sel.includes('tip_title')) return {textContent: this._title};
            if (sel === 'img') return {getAttribute: () => this._src, src: this._src};
            if (sel === 'input[type=checkbox]') return this.cb;
            return null;
        }
    }
    const staleWrong = new El('a_detail_01.jpg', '//img.alicdn.com/O1CN01OLD_!!1.jpg', true);
    const goodFirst = new El('a_detail_01.jpg', '//img.alicdn.com/O1CN01NEW1_!!1.jpg', false);
    const goodSecond = new El('a_detail_02.jpg', '//img.alicdn.com/O1CN01NEW2_!!1.jpg', false);
    const unreadable = new El('a_detail_03.jpg', '', true);
    const unrelated = new El('other.jpg', '//img.alicdn.com/O1CN01OTHER_!!1.jpg', true);
    const cards = [staleWrong, goodFirst, goodSecond, unrelated, unreadable];
    global.document = {querySelectorAll: () => cards};
    const count = fn({
        names: ['a_detail_02.jpg', 'a_detail_01.jpg', 'a_detail_03.jpg'],
        keys: {'a_detail_01.jpg': 'O1CN01NEW1_!!1.jpg', 'a_detail_02.jpg': 'O1CN01NEW2_!!1.jpg', 'a_detail_03.jpg': 'O1CN01NEW3_!!1.jpg'},
    });
    console.log(JSON.stringify({
        count,
        picked: cards.map(card => card.cb.checked),
    }));
    """
    node, _ = compute_driver_executable()
    res = subprocess.run([node, '-e', js, DETAIL_PICK_JS], text=True, capture_output=True, check=True)
    assert json.loads(res.stdout) == {'count': 2, 'picked': [False, True, True, False, False]}


def test_fill_detail_ignores_stale_iframe_and_preexisting_dialog(tmp_path, virtual_sleep):
    mat = material(tmp_path, 'detail', 2)

    class GuardedDetailPage(Page):
        def __init__(self):
            super().__init__()
            self.stale_frame = Selector(self)
            self.fresh_frame = Selector(self)
            self.frames = [self.stale_frame]
            self.confirm_calls = []

        async def evaluate(self, script, arg=None):
            if 'getBoundingClientRect().height > 60).length' in script:
                return 1  # pre-existing unrelated dialog
            if '(baseline)' in script:
                self.confirm_calls.append(arg)
                return False  # no newly opened dialog
            if "desc.querySelectorAll" in script and "=== '图片'" in script:
                self.frames.append(self.fresh_frame)
                return True
            return await super().evaluate(script, arg)

    page = GuardedDetailPage()
    adapter = ImagePublisherAdapter(page, '1234567890', 'detail', mat, tmp_path / 'data')
    record_preuploaded(adapter)
    async def fail_stale(*a, **kw):
        raise AssertionError('stale cached iframe must not be evaluated')
    page.stale_frame.evaluate = fail_stale
    res = asyncio.run(adapter.upload())
    assert res == {'uploaded': 2, 'picked': 2, 'module_imgs': 2}
    assert page.confirm_calls == [1]


def test_adapter_rejects_output_inside_old_scripts_without_reading_or_writing():
    root = Path(__file__).resolve().parents[2]
    with pytest.raises(DriverError, match='不能位于 scripts/'):
        ImagePublisherAdapter(Page(), ITEM, 'images_34', output_dir=root / 'scripts' / 'new-ledger')


def test_missing_or_conflicting_record_cannot_enter_selector(tmp_path, monkeypatch):
    adapter = ImagePublisherAdapter(Page(), ITEM, 'images_34', material(tmp_path), output_dir=tmp_path / 'data')
    monkeypatch.setenv('PREUPLOAD_LEDGER', 'previous')
    with pytest.raises(DriverError, match='尚未预传成功'):
        asyncio.run(adapter.upload())
    record_preuploaded(adapter)
    rows = [json.loads(row) for row in adapter.ledger_path.read_text().splitlines()]
    rows[0]['md5'] = 'wrong'
    adapter.ledger_path.write_text('\n'.join(json.dumps(row) for row in rows))
    with pytest.raises(DriverError, match='md5 不一致'):
        asyncio.run(adapter.upload())
    assert os.environ['PREUPLOAD_LEDGER'] == 'previous'


@pytest.mark.parametrize('module', ['images_34', 'detail'])
def test_selector_missing_names_never_falls_back_to_local_upload(tmp_path, virtual_sleep, module):
    adapter = ImagePublisherAdapter(Page(), ITEM, module, material(tmp_path, module), output_dir=tmp_path / 'data')
    record_preuploaded(adapter)
    adapter.page.library = []
    original_find = legacy.find_preuploaded_in_selector
    with pytest.raises(DriverError, match='搜索未确认') as caught:
        asyncio.run(adapter.upload())
    assert caught.value.kind == 'timeout'
    assert adapter.page.uploads == []
    assert legacy.find_preuploaded_in_selector is original_find


@pytest.mark.parametrize('dialog,reason', [(legacy.LONG_SPLIT_JS, '长图分割'), (legacy.IMG_CROP_JS, '图片裁剪')])
def test_original_detail_error_survives_screenshot_and_log_failure(tmp_path, virtual_sleep, dialog, reason):
    class FailedShotPage(Page):
        async def evaluate(self, script, arg=None):
            if script == dialog:
                return 'fixture dialog'
            return await super().evaluate(script, arg)
        async def screenshot(self, **kwargs):
            raise OSError('screenshot failed')
    def log(message):
        if '图片截图失败' in message:
            raise RuntimeError('callback failed')
    adapter = ImagePublisherAdapter(FailedShotPage(), ITEM, 'detail', material(tmp_path, 'detail'),
                                    output_dir=tmp_path / 'data', log=log)
    record_preuploaded(adapter)
    with pytest.raises(DriverError, match=reason) as caught:
        asyncio.run(adapter.upload())
    assert caught.value.kind == 'invalid_material'
    assert caught.value.module == 'detail'
    assert caught.value.item_failure is True


def test_detail_prefix_grid_shortfall_does_not_recover_confirmed_files(tmp_path, virtual_sleep, monkeypatch):
    from unittest.mock import AsyncMock
    adapter = ImagePublisherAdapter(Page(), ITEM, 'detail', material(tmp_path, 'detail'), output_dir=tmp_path / 'data')
    record_preuploaded(adapter)
    adapter.page.library = adapter.names[:1]
    checked = AsyncMock(return_value=object())
    adapter._search_card = checked
    original_eval = Selector.evaluate
    async def evaluate(self, script, arg=None):
        if script == DETAIL_PICK_JS:
            return 1
        return await original_eval(self, script, arg)
    monkeypatch.setattr(Selector, 'evaluate', evaluate)
    with pytest.raises(DriverError) as caught:
        asyncio.run(adapter.upload())
    assert caught.value.kind == 'add_failed'
    assert not isinstance(caught.value, MissingPreuploadedError)
    assert checked.await_args.args[2:] == (adapter.names[1], REAL_KEY)
