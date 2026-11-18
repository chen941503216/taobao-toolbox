"""SKU 离线校验与图片预传；与页面适配器分开验证。"""
import asyncio
from pathlib import Path

import pytest
from PIL import Image

from toolbox.drivers import preupload_adapter
from toolbox.drivers.image_adapter import ImagePublisherAdapter, validate_image_names
from toolbox.drivers.preupload_adapter import append_ledger, load_ledger, md5_of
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


def test_sku_preupload_uses_original_names_order_bytes_and_resume(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    before = [path.read_bytes() for path in mat.files]
    prefix = ITEM + '_' + mat.fingerprint[:6]
    names = [prefix + '_sku_01.jpg', prefix + '_sku_02.jpg']
    assert validate_image_names(ITEM, 'sku_images', mat) == names
    page = Page('response')
    assert asyncio.run(up.prepare(page, ITEM, {'sku_images': mat})) == {'sku_images': [REAL_KEY, REAL_KEY]}
    assert page.names == names
    assert [p["buffer"] for p in page.rounds[0]] == before
    assert [path.read_bytes() for path in mat.files] == before
    records = list(load_ledger(up.ledger_path).values())
    assert [record['kind'] for record in records] == ['sku', 'sku']
    assert [record['src'] for record in records] == [str(path) for path in mat.files]
    assert [p["name"] for p in page.rounds[0]] == names
    resumed = Page()
    assert asyncio.run(up.prepare(resumed, ITEM, {'sku_images': mat})) == {'sku_images': [REAL_KEY, REAL_KEY]}
    assert resumed.visits == []
    assert resumed.rounds == []
    assert any(7 <= wait <= 11 for wait in up.waits)

    # 旧 search 弱记录不含响应键，必须触发补传以获取强响应回执。
    weak = uploader(tmp_path / 'weak', monkeypatch)
    for name, src in zip(names, mat.files):
        append_ledger({'type': 'file', 'status': 'ok', 'name': name, 'md5': md5_of(src), 'via': 'search'}, weak.ledger_path)
    weak_page = Page('response')
    assert asyncio.run(weak.prepare(weak_page, ITEM, {'sku_images': mat})) == {'sku_images': [REAL_KEY, REAL_KEY]}
    assert len(weak_page.rounds) == 1
    assert all(rec['via'] == 'response' for rec in load_ledger(weak.ledger_path).values())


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
    assert caught.value.kind == ('material_changed' if field == 'fingerprint' or (field == 'files' and value) else 'invalid_material')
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
    assert caught.value.kind == ('material_changed' if corruption in ('missing', 'changed') else 'invalid_material')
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
    record = next(iter(load_ledger(up.ledger_path).values()))
    record['md5'] = 'different'
    append_ledger(record, up.ledger_path)
    page = Page()
    with pytest.raises(DriverError, match='md5 不一致') as caught:
        asyncio.run(up.prepare(page, ITEM, {'sku_images': mat}))
    assert caught.value.item_failure is True
    assert page.visits == page.rounds == []


def test_source_change_during_plan_hash_is_rejected_before_navigation(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    signature = preupload_adapter.FingerprintCache._signature
    calls = []
    def change_after_initial_stat(path):
        if not calls:
            calls.append(path)
            before = signature(path)
            Image.new('RGB', (32, 32), 'red').save(path, 'JPEG')
            return before
        return signature(path)
    monkeypatch.setattr(preupload_adapter.FingerprintCache, '_signature', staticmethod(change_after_initial_stat))
    page = Page()
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'sku_images': mat}))
    assert caught.value.kind == 'material_changed'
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


@pytest.mark.parametrize('via', ['search', 'unknown'])
def test_sku_page_use_refuses_search_only_identity(tmp_path, monkeypatch, via):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    names = validate_image_names(ITEM, 'sku_images', mat)
    for name, src in zip(names, mat.files):
        append_ledger({'type': 'file', 'status': 'ok', 'name': name, 'md5': md5_of(src), 'via': via}, up.ledger_path)
    with pytest.raises(DriverError, match='上传响应'):
        up.response_keys(ITEM, 'sku_images', mat)


def test_sku_page_use_requires_response_source_and_matching_content(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path)
    asyncio.run(up.prepare(Page(), ITEM, {'sku_images': mat}))
    assert up.response_keys(ITEM, 'sku_images', mat) == [REAL_KEY, REAL_KEY]
    records = load_ledger(up.ledger_path)
    next(iter(records.values()))['via'] = 'unknown'
    monkeypatch.setattr(preupload_adapter, 'load_ledger', lambda path: records)
    with pytest.raises(DriverError, match='上传响应'):
        up.response_keys(ITEM, 'sku_images', mat)
