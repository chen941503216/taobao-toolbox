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
    IMAGE_CARDS, ImagePublisherAdapter, image_file_key, validate_image_names,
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
        return 0 if self.selector == '.next-dialog:visible' else 1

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
        self.url = 'https://item.upload.taobao.com/sell/v2/publish.htm?itemId=' + ITEM
        self.card_label = '3:4主图'
        self.frames = [Selector(self)]
        self.mouse = SimpleNamespace(move=self.mouse_action, click=self.open_picker)
        self.keyboard = SimpleNamespace(press=self.mouse_action, type=self.mouse_action)

    async def mouse_action(self, *args, **kwargs):
        pass

    async def open_picker(self, *args, **kwargs):
        self.frames = [Selector(self)]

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


def test_adapter_inherits_original_methods_without_running_legacy_constructor(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('must not read 商品信息.json or inspect old material folders')
    monkeypatch.setattr(legacy.RealPublisher, '__init__', forbidden)
    adapter = ImagePublisherAdapter(Page(), ITEM, 'images_34', output_dir=tmp_path)
    for name in ('_card_tile_srcs', '_clear_card', '_upload_card_images', 'fill_detail'):
        assert getattr(type(adapter), name) is getattr(legacy.RealPublisher, name)
    assert not adapter.out.exists()
    assert adapter.timings == []


def record_preuploaded(adapter):
    from toolbox.drivers.preupload_adapter import load_preupload_module
    preupload = load_preupload_module(adapter.ledger_path, adapter.out / 'preupload')
    adapter.ledger_path.parent.mkdir(parents=True, exist_ok=True)
    for name, source in zip(adapter.names, adapter.files):
        preupload.append_ledger({'type': 'file', 'status': 'ok', 'name': name,
                                 'md5': preupload.md5_of(source), 'url': REAL_URL, 'via': 'response'})
    adapter.page.library = adapter.names


@pytest.mark.parametrize('module', list(IMAGE_CARDS))
def test_original_card_read_delete_upload_with_isolated_ledger(tmp_path, monkeypatch, virtual_sleep, module):
    mat = material(tmp_path, module)
    page = Page()
    page.filled = [REAL_URL]
    adapter = ImagePublisherAdapter(page, ITEM, module, mat, tmp_path / 'data')
    record_preuploaded(adapter)
    label, kind = IMAGE_CARDS[module]
    ledger_reads = []
    original_read = legacy.preuploaded_names
    def read_only_own_ledger(path=None):
        target = path or legacy.preupload_ledger_path()
        ledger_reads.append(target)
        assert target == adapter.ledger_path
        assert target.exists()
        return original_read(path)
    monkeypatch.setattr(legacy, 'preuploaded_names', read_only_own_ledger)
    monkeypatch.setenv('PREUPLOAD_LEDGER', '/forbidden/scripts/preupload_ledger.jsonl')

    async def exercise():
        assert await adapter._card_tile_srcs(label) == [REAL_URL]
        assert await adapter._clear_card(label)
        assert await adapter._card_tile_srcs(label) == []
        assert await adapter.upload() == len(mat.files)
    asyncio.run(exercise())

    assert ledger_reads == [adapter.ledger_path]
    assert os.environ['PREUPLOAD_LEDGER'] == '/forbidden/scripts/preupload_ledger.jsonl'
    assert adapter.ledger_path.exists()
    assert page.uploads == []  # 原函数已预传分支只点取，不打开本地上传。
    assert virtual_sleep[:4] == [0.8, 0.4, 1.0, 1.0]
    assert any(record['step'] == '_upload_card_images' and record['ok'] for record in adapter.timings)


def test_original_detail_receives_only_accepted_files_in_precheck_order(tmp_path, monkeypatch, virtual_sleep):
    mat = material(tmp_path, 'detail', 3)
    # 顺序以预检传入为准，且原素材扩展名为 .jpeg；内部副本只改名字、不改内容。
    mat.files = [mat.files[2], mat.files[0], mat.files[1]]
    mat.fingerprint = fingerprint_files(mat.files)
    page = Page()
    adapter = ImagePublisherAdapter(page, '1234567890', 'detail', mat, tmp_path / 'data')
    record_preuploaded(adapter)
    ledger_reads = []
    original_read = legacy.preuploaded_names
    def read_only_own_ledger(path=None):
        assert legacy.preupload_ledger_path() == adapter.ledger_path
        ledger_reads.append(legacy.preupload_ledger_path())
        return original_read(path)
    monkeypatch.setattr(legacy, 'preuploaded_names', read_only_own_ledger)
    result = asyncio.run(adapter.upload())
    assert result == {'uploaded': 3, 'picked': 3, 'module_imgs': 3}
    assert ledger_reads == [adapter.ledger_path]
    assert page.uploads == []
    assert [path.read_bytes() for path in sorted((adapter.folder / '详情图').iterdir())] == [path.read_bytes() for path in mat.files]
    assert [path.name for path in sorted((adapter.folder / '详情图').iterdir())] == ['001.jpg', '002.jpg', '003.jpg']
    assert adapter.timings[-1]['step'] == 'fill_detail'
    assert adapter.timings[-1]['ok']
    assert adapter.ledger_path.exists()


def test_ledger_environment_restored_after_failure_and_without_previous_value(tmp_path, monkeypatch):
    adapter = ImagePublisherAdapter(Page(), ITEM, 'images_34', output_dir=tmp_path)
    monkeypatch.delenv('PREUPLOAD_LEDGER', raising=False)
    with pytest.raises(RuntimeError):
        with adapter.isolated_ledger():
            assert Path(os.environ['PREUPLOAD_LEDGER']) == adapter.ledger_path
            raise RuntimeError('simulated original operation failure')
    assert 'PREUPLOAD_LEDGER' not in os.environ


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
    with pytest.raises(DriverError, match='选择器搜不到图片') as caught:
        asyncio.run(adapter.upload())
    assert caught.value.kind == 'deterministic'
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
    with pytest.raises(RuntimeError, match=reason):
        asyncio.run(adapter.upload())
