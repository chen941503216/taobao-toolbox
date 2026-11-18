"""同名副本判断进入真实驱动事务；全部用假页面，无网络和浏览器。"""
from pathlib import Path

import pytest
from openpyxl import load_workbook

from toolbox.drivers import real
from toolbox.drivers.image_adapter import IMAGE_MODULES, image_file_key, validate_image_names
from toolbox.engine import Engine, real_gate
from toolbox.engine.driver import DriverError
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore
from task_runner.executors import taobao_list_real as legacy

from .test_real_images import ITEM, NEW, OLD, OTHER, Page, material, plan, uploads
from .test_real_preupload import make_driver, stub_uploader
from .test_image_key_evidence import LONG_KEY, ACTUAL_KEY


@pytest.fixture(autouse=True)
def virtual_sleep(monkeypatch):
    async def sleep(seconds):
        pass
    monkeypatch.setattr(legacy, '_sleep', sleep)


def lookup(monkeypatch, copies=None, failure=None):
    calls = []

    async def read(self, page, item_id, module, item):
        calls.append((page, item_id, module))
        if failure:
            raise failure
        return copies or {}

    monkeypatch.setattr(real.ImagePreuploader, 'lookup_duplicates', read)
    return calls


async def ready(tmp_path, monkeypatch, module='images_11', expected=None, sources=None):
    preupload, edit, library = Page(), Page(), Page()
    value = make_driver(tmp_path, [preupload, edit, library, edit])
    item = material(tmp_path, module, count=2)
    stub_uploader(monkeypatch, {module: expected or [image_file_key(NEW), image_file_key(OTHER)]})
    uploads(monkeypatch, sources=sources or [OLD, OTHER])
    await value.prepare_materials(Task(ITEM, tmp_path), {module: item})
    await value.open(ITEM)
    await value.read_current(module)
    await value.delete(module)
    return value, item, edit, library


@pytest.mark.parametrize('module', sorted(IMAGE_MODULES))
async def test_all_keys_match_never_searches(tmp_path, monkeypatch, module):
    calls = lookup(monkeypatch)
    value, item, edit, library = await ready(tmp_path, monkeypatch, module, sources=[NEW, OTHER])
    await value.add(module, item)
    assert await value.verify(module, item)
    assert calls == [] and len(value.session.opens) == 2
    assert not library.calls


@pytest.mark.parametrize('module', sorted(IMAGE_MODULES))
async def test_same_name_different_key_cannot_commit(tmp_path, monkeypatch, module):
    value, item, edit, library = await ready(tmp_path, monkeypatch, module)
    names = validate_image_names(ITEM, module, item)
    calls = lookup(monkeypatch, {names[0]: [image_file_key(NEW), image_file_key(OLD)]})
    with pytest.raises(DriverError) as caught:
        await value.add(module, item)
    assert caught.value.kind == 'mismatch'
    assert '应有文件键' in str(caught.value) and '读到的文件键' in str(caught.value)
    assert value.expected_image_keys == {}
    assert calls == [] and not library.calls
    assert ('click', '提交宝贝信息') not in edit.calls


@pytest.mark.parametrize('wrong_key', [None, '', 'O1CNwrong_123.jpg'])
async def test_wrong_prepared_slot_stops_at_delete_entry(tmp_path, monkeypatch, wrong_key):
    module = 'images_11'
    preupload, edit = Page(), Page()
    value = make_driver(tmp_path, [preupload, edit])
    item = material(tmp_path, module)
    stub_uploader(monkeypatch, {module: [image_file_key(NEW)]})
    await value.prepare_materials(Task(ITEM, tmp_path), {module: item})
    await value.open(ITEM)
    value._preuploaded_keys[module][0] = wrong_key
    async def unexpected_clear(*args):
        pytest.fail('preupload identity must be checked before deleting')
    from toolbox.drivers.image_adapter import ImagePublisherAdapter
    monkeypatch.setattr(ImagePublisherAdapter, '_clear_card', unexpected_clear)
    with pytest.raises(DriverError) as caught:
        await value.delete(module)
    assert caught.value.kind == 'mismatch'
    assert value.expected_image_keys == {}
