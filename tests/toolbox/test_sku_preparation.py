"""SKU 离线校验与图片预传；与页面适配器分开验证。"""
import asyncio
from pathlib import Path

import pytest
from PIL import Image

from toolbox.drivers.image_adapter import ImagePublisherAdapter, validate_image_names
from toolbox.drivers.real import RealDriver
from toolbox.engine.driver import DriverError
from toolbox.materials.naming import fingerprint_files
from toolbox.models import Precheck, Task
from tests.toolbox.test_image_adapter import ITEM, REAL_KEY
from tests.toolbox.test_preupload_adapter import (
    Page, prohibit_scripts_ledger_io, uploader,
)


def sku_material(tmp_path, colors=('雾蓝', '米白'), suffix='.jpeg', image_format='JPEG'):
    folder = tmp_path / 'SKU图'
    folder.mkdir(exist_ok=True)
    files = []
    for index, color in enumerate(colors):
        path = folder / (color + suffix)
        Image.new('RGB', (32, 32), (index * 70, 10, 20)).save(path, image_format)
        files.append(path)
    return Precheck('sku_images', 'ready', files=files,
                    fingerprint=fingerprint_files(files), payload={'colors': list(colors)})


@pytest.mark.parametrize('mode,keys', [('response', [REAL_KEY, REAL_KEY]),
                                     ('mixed', [REAL_KEY, None]), ('search', [None, None])])
def test_sku_preupload_uses_original_names_order_bytes_and_resume(tmp_path, monkeypatch, mode, keys):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    before = [path.read_bytes() for path in mat.files]
    prefix = ITEM + '_' + mat.fingerprint[:6]
    names = [prefix + '_sku_01.jpg', prefix + '_sku_02.jpg']
    assert validate_image_names(ITEM, 'sku_images', mat) == names
    page = Page(mode)
    assert asyncio.run(up.prepare(page, ITEM, {'sku_images': mat})) == {'sku_images': keys}
    assert page.names == names
    assert [Path(path).read_bytes() for path in page.rounds[0]] == before
    assert [path.read_bytes() for path in mat.files] == before
    records = list(up.legacy.load_ledger().values())
    assert [record['kind'] for record in records] == ['sku', 'sku']
    assert [record['src'] for record in records] == [str(path) for path in mat.files]
    assert all(Path(path).is_relative_to(up.staging_dir) for path in page.rounds[0])
    if keys[1] is None:
        assert records[1]['via'] == 'search' and 'url' not in records[1]
    resumed = Page()
    resumed.names = list(page.names)
    if None in keys:
        # 只按名字补记的旧记录没有响应键，不能用同名图片冒充已核对的原图。
        with pytest.raises(DriverError, match='无法确认远端图片'):
            asyncio.run(up.prepare(resumed, ITEM, {'sku_images': mat}))
    else:
        assert asyncio.run(up.prepare(resumed, ITEM, {'sku_images': mat})) == {'sku_images': keys}
    assert resumed.rounds == []
    assert any(7 <= wait <= 11 for wait in up.waits)


@pytest.mark.parametrize('colors', [None, (), [], ['雾蓝'], ['雾蓝', '米白', '黑'],
                                  ['', '米白'], [1, '米白'], ['雾蓝 ', '米白'],
                                  ['雾', '米白'], ['01雾蓝', '米白'], ['米白', '雾蓝']])
def test_invalid_color_mapping_is_rejected_before_navigation(tmp_path, monkeypatch, colors):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    mat.payload['colors'] = colors
    page = Page()
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'sku_images': mat}))
    assert caught.value.kind == 'invalid_material'
    assert page.visits == page.rounds == []


@pytest.mark.parametrize('field,value', [('module', 'images_11'), ('status', 'invalid'),
                                       ('status', 'no_material'), ('files', []),
                                       ('payload', None), ('fingerprint', 'a' * 64)])
def test_invalid_precheck_is_rejected_before_navigation(tmp_path, monkeypatch, field, value):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    setattr(mat, field, value)
    page = Page()
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'sku_images': mat}))
    assert caught.value.kind == 'invalid_material'
    assert page.visits == page.rounds == []


@pytest.mark.parametrize('colors', [('雾蓝', '雾蓝'), ('Blue', 'blue')])
def test_duplicate_color_names_are_rejected_case_insensitively(tmp_path, monkeypatch, colors):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path, colors=colors)
    page = Page()
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'sku_images': mat}))
    assert caught.value.kind == 'invalid_material'
    assert page.visits == page.rounds == []


@pytest.mark.parametrize('corruption', ['png', 'disguised_png', 'truncated', 'missing', 'changed'])
def test_non_jpeg_unreadable_or_changed_source_is_rejected_before_navigation(tmp_path, monkeypatch, corruption):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path, suffix='.png' if corruption == 'png' else '.jpg',
                       image_format='PNG' if 'png' in corruption else 'JPEG')
    if corruption == 'truncated':
        mat.files[0].write_bytes(mat.files[0].read_bytes()[:-20])
        mat.fingerprint = fingerprint_files(mat.files)
    elif corruption == 'missing':
        mat.files[0].unlink()
    elif corruption == 'changed':
        Image.new('RGB', (32, 32), 'red').save(mat.files[0], 'JPEG')
    page = Page()
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'sku_images': mat}))
    assert caught.value.kind == 'invalid_material'
    assert page.visits == page.rounds == []


def test_original_color_whitespace_is_preserved_without_normalizing(tmp_path):
    mat = sku_material(tmp_path, colors=('雾蓝 ', ' 米白'))
    assert validate_image_names(ITEM, 'sku_images', mat) == [
        ITEM + '_' + mat.fingerprint[:6] + '_sku_01.jpg',
        ITEM + '_' + mat.fingerprint[:6] + '_sku_02.jpg',
    ]


def test_overlong_name_is_rejected_before_navigation(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    page = Page()
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, '1' * 20, {'sku_images': sku_material(tmp_path)}))
    assert caught.value.kind == 'invalid_material'
    assert page.visits == page.rounds == []


def test_conflicting_sku_ledger_md5_is_rejected_before_navigation(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    asyncio.run(up.prepare(Page(), ITEM, {'sku_images': mat}))
    record = next(iter(up.legacy.load_ledger().values()))
    record['md5'] = 'different'
    up.legacy.append_ledger(record)
    page = Page()
    with pytest.raises(DriverError, match='md5 不一致'):
        asyncio.run(up.prepare(page, ITEM, {'sku_images': mat}))
    assert page.visits == page.rounds == []


def test_source_change_during_md5_is_rejected_before_navigation(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    original = up.legacy.md5_of
    def change_after_md5(path):
        digest = original(path)
        Image.new('RGB', (32, 32), 'red').save(path, 'JPEG')
        return digest
    monkeypatch.setattr(up.legacy, 'md5_of', change_after_md5)
    page = Page()
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'sku_images': mat}))
    assert caught.value.kind == 'invalid_material'
    assert page.visits == page.rounds == []


@pytest.mark.parametrize('moment', ['navigation', 'upload'])
def test_source_change_during_async_preparation_never_returns_success(tmp_path, monkeypatch, moment):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    def change_source():
        Image.new('RGB', (32, 32), 'red').save(mat.files[0], 'JPEG')
    class ChangingPage(Page):
        async def goto(self, url, **kwargs):
            await super().goto(url, **kwargs)
            if moment == 'navigation':
                change_source()

        def on(self, event, callback):
            if event == 'requestfinished' and moment == 'upload':
                original_callback = callback
                def finished(request):
                    original_callback(request)
                    change_source()
                callback = finished
            super().on(event, callback)
    page = ChangingPage()
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'sku_images': mat}))
    assert caught.value.kind == 'invalid_material'
    if moment == 'navigation':
        assert page.rounds == []


def test_sku_uses_dedicated_page_adapter_not_main_image_cards(tmp_path):
    mat = sku_material(tmp_path)
    with pytest.raises(DriverError) as caught:
        ImagePublisherAdapter(Page(), ITEM, 'sku_images', mat, output_dir=tmp_path)
    assert caught.value.kind == 'not_implemented'
    driver = RealDriver(session=object(), output_dir=tmp_path)
    asyncio.run(driver.validate_materials(Task(ITEM, tmp_path), {'sku_images': mat}))
    assert driver.page is None


@pytest.mark.parametrize('mode', ['search', 'mixed'])
def test_sku_page_use_refuses_search_only_identity(tmp_path, monkeypatch, mode):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    asyncio.run(up.prepare(Page(mode), ITEM, {'sku_images': mat}))
    with pytest.raises(DriverError, match='上传响应'):
        up.response_keys(ITEM, 'sku_images', mat)


def test_sku_page_use_requires_response_source_and_matching_content(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    asyncio.run(up.prepare(Page(), ITEM, {'sku_images': mat}))
    assert up.response_keys(ITEM, 'sku_images', mat) == [REAL_KEY, REAL_KEY]
    records = up.legacy.load_ledger()
    next(iter(records.values()))['via'] = 'unknown'
    monkeypatch.setattr(up.legacy, 'load_ledger', lambda: records)
    with pytest.raises(DriverError, match='上传响应'):
        up.response_keys(ITEM, 'sku_images', mat)
