"""Plan B lazy recovery: strong ledger cache skips search/upload; forced recovery runs one round."""
import asyncio

import pytest

from toolbox.drivers import preupload_adapter
from toolbox.drivers.preupload_adapter import append_ledger, load_ledger
from toolbox.engine.driver import DriverError
from tests.toolbox.test_image_adapter import ITEM, REAL_KEY, REAL_URL, material
from tests.toolbox.test_preupload_adapter import Page, uploader
from tests.toolbox.test_sku_preparation import sku_material


def seed(up, mat, module, *, via='response', url=REAL_URL):
    up.ledger_path.parent.mkdir(parents=True, exist_ok=True)
    plan = up._plan(ITEM, module, mat, {})
    for item in plan['items']:
        entry = {'type': 'file', 'name': item['name'], 'md5': item['md5'], 'status': 'ok', 'via': via}
        if url is not None:
            entry['url'] = url
        append_ledger(entry, up.ledger_path)
    return plan


def test_strong_ledger_skips_navigation_and_upload_completely(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    seed(up, mat, 'images_34')
    assert up.needs_upload(ITEM, {'images_34': mat}) is False
    page = Page()
    assert asyncio.run(up.prepare(page, ITEM, {'images_34': mat})) == {'images_34': [REAL_KEY, REAL_KEY]}
    assert page.visits == []
    assert page.rounds == []


def test_legacy_weak_search_record_needs_upload_to_get_response_receipt(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    seed(up, mat, 'images_34', via='search', url=None)
    assert up.needs_upload(ITEM, {'images_34': mat}) is True
    page = Page()
    new_key = 'O1CN01UPGRADED_!!123.jpg'
    page.response_url = REAL_URL.replace(REAL_KEY, new_key)
    keys = asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert keys == {'images_34': [new_key, new_key]}
    assert len(page.rounds) == 1
    assert all(rec['via'] == 'response' for rec in load_ledger(up.ledger_path).values())


@pytest.mark.parametrize('module', ['images_34', 'images_11', 'long_image', 'detail', 'sku_images'])
def test_forced_single_missing_recovery_uploads_only_missing_file_in_one_round(tmp_path, monkeypatch, module):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path) if module == 'sku_images' else material(tmp_path, module)
    plan = seed(up, mat, module)
    history = up.ledger_path.read_text(encoding='utf-8')
    missing_name = plan['items'][-1]['name']
    page = Page()
    new_key = 'O1CN01NEWRECEIPT_!!123.jpg'
    page.response_url = REAL_URL.replace(REAL_KEY, new_key)
    keys = asyncio.run(up.prepare(page, ITEM, {module: mat}, force_names=[missing_name]))
    assert len(page.rounds) == 1
    assert len(page.rounds[0]) == 1 and page.rounds[0][0]["name"] == missing_name
    expected = [REAL_KEY] * (len(mat.files) - 1) + [new_key]
    assert keys[module] == expected
    assert up.ledger_path.read_text(encoding='utf-8').startswith(history)


@pytest.mark.parametrize('mode', ['missing', 'rejected'])
def test_forced_recovery_does_not_retry_multiple_rounds_or_use_history(tmp_path, monkeypatch, mode):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    plan = seed(up, mat, 'images_34')
    page = Page(mode)
    with pytest.raises(DriverError):
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}, force_names=[plan['items'][0]['name']]))
    assert len(page.rounds) == 1


def test_forced_recovery_rejects_keyless_response(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    plan = seed(up, mat, 'images_34')
    page = Page()
    page.response_url = None
    with pytest.raises(DriverError, match='缺少可识别的文件键') as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}, force_names=[plan['items'][0]['name']]))
    assert caught.value.kind == 'mismatch'
    assert len(page.rounds) == 1
