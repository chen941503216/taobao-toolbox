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
async def test_same_name_copy_accepted_and_pinned_for_verify_and_readback(tmp_path, monkeypatch, module):
    value, item, edit, library = await ready(tmp_path, monkeypatch, module)
    names = validate_image_names(ITEM, module, item)
    calls = lookup(monkeypatch, {names[0]: [image_file_key(NEW), image_file_key(OLD)]})
    await value.add(module, item)
    assert value.expected_image_keys[module] == [image_file_key(OLD), image_file_key(OTHER)]
    assert await value.verify(module, item)
    note = next(note for note in value.notes if '点到了同名副本' in note)
    assert '第 1 槽' in note and names[0] in note and '2 份' in note
    assert len(calls) == 1 and calls[0] == (library, ITEM, module)
    assert library.closed and value._duplicate_page is None
    assert value.session.logins[-1] is library
    value._submitted = True
    await value.close()
    await value.open(ITEM)
    assert await value.readback(module, item)
    edit.sources[module][0] = NEW  # 即使是预传键，回读也不能更改已固定的身份。
    with pytest.raises(DriverError, match='应有文件键') as caught:
        await value.readback(module, item)
    assert caught.value.kind == 'mismatch' and len(calls) == 1
    assert image_file_key(NEW) in str(caught.value) and image_file_key(OLD) in str(caught.value)


@pytest.mark.parametrize('evidence', ['none', 'wrong_name', 'partial'])
async def test_every_mismatching_slot_requires_its_own_name_and_only_one_search(
        tmp_path, monkeypatch, evidence):
    value, item, edit, library = await ready(tmp_path, monkeypatch, sources=[OLD, NEW])
    names = validate_image_names(ITEM, 'images_11', item)
    copies = {'none': {}, 'wrong_name': {names[1]: [image_file_key(OLD)], names[0]: [image_file_key(NEW)]},
              'partial': {names[0]: [image_file_key(OLD)]}}[evidence]
    calls = lookup(monkeypatch, copies)
    for _ in range(2):
        edit.sources['images_11'] = []
        with pytest.raises(DriverError, match='同名副本证据不足') as caught:
            await value.add('images_11', item)
        assert caught.value.kind == 'mismatch'
        assert '应有文件键' in str(caught.value) and '读到的文件键' in str(caught.value)
    assert len(calls) == 1 and library.closed
    assert value.expected_image_keys == {}
    assert ('click', '提交宝贝信息') not in edit.calls


@pytest.mark.parametrize('kind', ['captcha', 'slider', 'login_expired', None])
async def test_failed_lookup_stops_or_rejects_without_submit_and_reports_exact_keys(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(real_gate, 'verified_modules', lambda path=None: IMAGE_MODULES)
    preupload, edit, library = Page(), Page(), Page()
    value = make_driver(tmp_path, [preupload, edit, library])
    item = material(tmp_path, 'images_11')
    stub_uploader(monkeypatch, {'images_11': [LONG_KEY]})
    uploads(monkeypatch, sources=['https://img.alicdn.com/' + ACTUAL_KEY])
    calls = lookup(monkeypatch, failure=DriverError(kind, '查库需要人工') if kind else None)
    checks = {module: item if module == 'images_11' else Precheck(module, 'no_material')
              for module in MODULE_ORDER}
    tasks = [Task(ITEM, tmp_path)]
    if kind:
        tasks.append(Task('1234567891', tmp_path))
    with StateStore(tmp_path / 'state.sqlite3') as store:
        result = await Engine(value, store, prechecker=lambda task: checks,
                              lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs').run_batch(
                                  tasks, plan(['images_11'], 'auto'))
        row = store.get_module(ITEM, 'images_11')
        assert row['error_type'] == (kind or 'mismatch')
        assert row['action'] == 'add'
        assert LONG_KEY in row['reason'] and ACTUAL_KEY in row['reason']
        assert '应有文件键' in row['reason'] and '读到的文件键' in row['reason']
        assert Path(row['screenshot_path']).is_file()
        assert not store.unresolved_submissions()
        if kind:
            assert result['status'] == 'attention'
            assert len(result['items']) == 1
        else:
            assert result['items'][0]['status'] == 'failed'
            workbook = load_workbook(result['report_path'], read_only=True)
            try:
                reason = workbook['失败']['D2'].value
                assert LONG_KEY in reason and ACTUAL_KEY in reason
            finally:
                workbook.close()
    assert len(calls) == 1 and len(value.session.opens) == 3
    assert library.closed and edit.closed and preupload.closed
    assert ('click', '提交宝贝信息') not in edit.calls


@pytest.mark.parametrize('failure', [TimeoutError('搜索超时'), RuntimeError('读取失败')])
async def test_lookup_error_cannot_trigger_retry_or_lose_keys(tmp_path, monkeypatch, failure):
    value, item, edit, library = await ready(tmp_path, monkeypatch)
    calls = lookup(monkeypatch, failure=failure)
    with pytest.raises(DriverError) as caught:
        await value.add('images_11', item)
    assert caught.value.kind == 'mismatch'
    assert '应有文件键' in str(caught.value) and '读到的文件键' in str(caught.value)
    assert len(calls) == 1 and library.closed


@pytest.mark.parametrize('kind', [None, 'captcha'])
async def test_lookup_close_failure_requires_attention_and_preserves_original(tmp_path, monkeypatch, kind):
    value, item, edit, library = await ready(tmp_path, monkeypatch)
    names = validate_image_names(ITEM, 'images_11', item)
    lookup(monkeypatch, {names[0]: [image_file_key(OLD)]},
           failure=DriverError(kind, '原验证码') if kind else None)

    async def close():
        raise RuntimeError('页仍未关')
    library.close = close
    with pytest.raises(DriverError) as caught:
        await value.add('images_11', item)
    assert caught.value.kind == (kind or 'attention')
    assert '标签页关闭失败' in str(caught.value)
    assert '应有文件键' in str(caught.value)
    if kind:
        assert '原验证码' in str(caught.value)
    assert value._duplicate_page is library
    assert value.expected_image_keys == {}


async def test_search_supplement_keeps_weak_note_and_warns_of_possible_duplicates(tmp_path, monkeypatch):
    calls = lookup(monkeypatch)
    value, item, edit, library = await ready(tmp_path, monkeypatch, expected=[None, None])
    await value.add('images_11', item)
    note = next(note for note in value.notes if '核对较弱' in note)
    assert '可能有同名副本' in note and '未完成上传身份核对' in note
    assert calls == []
