"""真实驱动的预传前置、响应身份和失败留证；页面与上传器均为离线替身。"""
import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from toolbox.drivers import real
from toolbox.drivers.image_adapter import IMAGE_MODULES, image_file_key
from toolbox.engine import Engine
from toolbox.engine.driver import DriverError
from toolbox.engine import real_gate
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore

from .test_real_images import ITEM, NEW, OLD, OTHER, Page, material, plan, uploads


class Session:
    def __init__(self, *pages):
        self.pages = list(pages)
        self.opens = []
        self.logins = []

    async def new_page(self):
        assert len(self.opens) < len(self.pages), '测试不允许额外访问页面'
        page = self.pages[len(self.opens)]
        page.closed = False
        self.opens.append(page)
        return page

    async def ensure_login(self, page):
        self.logins.append(page)


@pytest.fixture(autouse=True)
def virtual_sleep(monkeypatch):
    async def sleep(seconds):
        pass
    from task_runner.executors import taobao_list_real as listing
    monkeypatch.setattr(listing, '_sleep', sleep)


def stub_uploader(monkeypatch, keys, failure=None, calls=None):
    calls = [] if calls is None else calls

    async def prepare(self, page, item_id, materials):
        calls.append(dict(page=page, item_id=item_id, modules=list(materials),
                          ledger=self.ledger_path, staging=self.staging_dir))
        page.url = 'https://myseller.taobao.com/home.htm/sucai-tu/home'
        if failure is not None:
            raise failure
        from toolbox.drivers.image_adapter import append_ledger, image_file_key, md5_of, validate_image_names
        for module, mat in materials.items():
            for name, path, key in zip(validate_image_names(item_id, module, mat), mat.files, keys.get(module, ())):
                if key and image_file_key(key) == key:
                    append_ledger({'type': 'file', 'status': 'ok', 'via': 'response', 'name': name,
                                   'url': 'https://img.alicdn.com/' + key, 'md5': md5_of(path),
                                   'size': path.stat().st_size}, self.ledger_path)
        return {module: list(value) for module, value in keys.items()}

    monkeypatch.setattr(real.ImagePreuploader, 'prepare', prepare)
    return calls


def make_driver(tmp_path, pages, notes=None):
    value = real.RealDriver(Session(*pages), output_dir=tmp_path / 'data',
                            status_callback=(notes.append if notes is not None else None),
                            clock=lambda: sum(page.now for page in pages))
    value.set_run_directory(tmp_path / 'runs' / 'test-run')
    return value


@pytest.mark.asyncio
async def test_prepares_all_images_in_one_same_session_tab_then_closes_before_edit(tmp_path, monkeypatch):
    upload_page, edit_page = Page(), Page()
    value = make_driver(tmp_path, [upload_page, edit_page])
    checks = {module: material(tmp_path, module) for module in IMAGE_MODULES}
    checks['size_chart'] = Precheck('size_chart', 'ready')
    keys = {module: [image_file_key(NEW)] for module in IMAGE_MODULES}
    calls = stub_uploader(monkeypatch, keys)

    await value.prepare_materials(Task(ITEM, tmp_path), checks)

    assert value.session.opens == value.session.logins == [upload_page]
    assert upload_page.closed
    assert value.page is None and value._preupload_page is None
    assert set(calls[0]['modules']) == IMAGE_MODULES
    assert calls[0]['item_id'] == ITEM
    assert calls[0]['ledger'] == value.output_dir / 'preupload_ledger.jsonl'
    assert value.run_directory in calls[0]['staging'].parents
    assert value._preuploaded_keys == keys
    assert value._prepared_image_fingerprints == {m: checks[m].fingerprint for m in IMAGE_MODULES}
    assert not any(call[0] in ('click', 'goto') for call in upload_page.calls)
    await value.open(ITEM)
    assert value.session.opens == [upload_page, edit_page]
    assert value.page is edit_page
    assert value._preuploaded_keys == keys


@pytest.mark.asyncio
async def test_size_chart_only_preparation_does_not_touch_session_or_state(tmp_path):
    value = make_driver(tmp_path, [])
    checks = {'size_chart': Precheck('size_chart', 'ready')}
    assert value.preparation_uses_page(checks) is False
    await value.prepare_materials(Task(ITEM, tmp_path), checks)
    assert value.session.opens == []
    assert value.item_id == '' and not value._preuploaded_keys


@pytest.mark.asyncio
async def test_size_chart_only_new_batch_clears_same_item_image_identity(tmp_path):
    value = make_driver(tmp_path, [])
    value.item_id = ITEM
    value._submitted = True
    value.expected_image_keys = {'images_11': [image_file_key(NEW)]}
    value._image_fingerprints = {'images_11': 'previous-fingerprint'}
    value._preuploaded_keys = {'images_11': [image_file_key(NEW)]}
    value._prepared_image_fingerprints = {'images_11': 'previous-fingerprint'}
    await value.prepare_materials(Task(ITEM, tmp_path), {'size_chart': Precheck('size_chart', 'ready')})
    assert value.expected_image_keys == value._image_fingerprints == {}
    assert value._preuploaded_keys == value._prepared_image_fingerprints == {}
    assert value.session.opens == []


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['deterministic', 'timeout', 'captcha', 'login_expired'])
async def test_prepare_failure_captures_current_tab_and_closes_it(tmp_path, monkeypatch, kind):
    page = Page()
    value = make_driver(tmp_path, [page])
    failure = DriverError(kind, '原预传失败证据', module='images_11')
    stub_uploader(monkeypatch, {}, failure)
    with pytest.raises(DriverError) as caught:
        await value.prepare_materials(Task(ITEM, tmp_path), {'images_11': material(tmp_path, 'images_11')})
    assert caught.value is failure
    assert caught.value.kind == kind
    assert str(caught.value).startswith('原预传失败证据；截图：')
    shot = Path(caught.value.screenshot_path)
    assert shot.is_file() and value.run_directory / 'shots' in shot.parents
    assert page.calls[-2:] == [('screenshot', str(shot)), ('close',)]
    assert page.closed and value.page is None and value._preupload_page is None
    assert value.expected_image_keys == value._preuploaded_keys == value._prepared_image_fingerprints == {}


@pytest.mark.asyncio
async def test_screenshot_failure_does_not_replace_captcha_or_original_message(tmp_path, monkeypatch):
    page, notes = Page(), []
    async def screenshot(**kwargs):
        raise OSError('磁盘不可写')
    page.screenshot = screenshot
    value = make_driver(tmp_path, [page], notes)
    failure = DriverError('captcha', '原验证码证据', module='images_11')
    stub_uploader(monkeypatch, {}, failure)
    with pytest.raises(DriverError) as caught:
        await value.prepare_materials(Task(ITEM, tmp_path), {'images_11': material(tmp_path, 'images_11')})
    assert caught.value is failure
    assert str(caught.value) == '原验证码证据'
    assert caught.value.screenshot_path == ''
    assert any('截图未能保存' in note for note in notes)
    assert page.closed


@pytest.mark.asyncio
async def test_close_preupload_failure_requires_attention_and_prevents_edit(tmp_path, monkeypatch):
    page = Page()
    async def close():
        raise RuntimeError('标签页关闭失败')
    page.close = close
    value = make_driver(tmp_path, [page])
    stub_uploader(monkeypatch, {'images_11': [image_file_key(NEW)]})
    with pytest.raises(DriverError) as caught:
        await value.prepare_materials(Task(ITEM, tmp_path), {'images_11': material(tmp_path, 'images_11')})
    assert caught.value.kind == 'attention'
    assert '预传标签页关闭失败' in str(caught.value)
    assert Path(caught.value.screenshot_path).is_file()
    assert value._preupload_page is page and value.page is None
    assert value._preuploaded_keys == {}
    with pytest.raises(DriverError, match='上一张操作页尚未关闭'):
        await value.prepare_materials(Task(ITEM, tmp_path), {'images_11': material(tmp_path, 'images_11')})
    assert len(value.session.opens) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('original_kind,final_kind', [
    ('deterministic', 'attention'), ('captcha', 'captcha'), ('login_expired', 'login_expired'),
])
async def test_original_prepare_error_and_failed_close_preserve_evidence_and_stop(
        tmp_path, monkeypatch, original_kind, final_kind):
    page = Page()
    async def close():
        raise RuntimeError('标签页仍未关闭')
    page.close = close
    value = make_driver(tmp_path, [page])
    stub_uploader(monkeypatch, {}, DriverError(original_kind, '原预传失败原因', module='images_11'))
    with pytest.raises(DriverError) as caught:
        await value.prepare_materials(Task(ITEM, tmp_path), {'images_11': material(tmp_path, 'images_11')})
    assert caught.value.kind == final_kind
    assert '原预传失败原因' in str(caught.value)
    assert '预传标签页关闭失败' in str(caught.value)
    assert caught.value.module == 'images_11'
    assert Path(caught.value.screenshot_path).is_file()
    assert value._preupload_page is page
    assert value._preuploaded_keys == value._prepared_image_fingerprints == {}
    assert value.page is None and len(value.session.opens) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('expected,weak', [
    ([image_file_key(NEW), image_file_key(OTHER)], False),
    ([image_file_key(NEW), None], True),
    ([None, None], True),
])
async def test_response_keys_must_be_complete_and_ordered(tmp_path, monkeypatch, expected, weak):
    upload_page, page = Page(), Page()
    value = make_driver(tmp_path, [upload_page, page, page])
    item = material(tmp_path, 'images_11', count=2)
    stub_uploader(monkeypatch, {'images_11': expected})
    uploads(monkeypatch, sources=[NEW, OTHER])
    await value.prepare_materials(Task(ITEM, tmp_path), {'images_11': item})
    await value.open(ITEM)
    baseline = await value.read_current('images_11')
    assert baseline['preuploaded_file_keys'] == expected
    if weak:
        assert '文件键不完整' in baseline['verification_note']
        with pytest.raises(DriverError) as rejected:
            await value.delete('images_11')
        assert rejected.value.kind == 'mismatch'
        assert page.sources['images_11'] == [OLD]
        return
    await value.delete('images_11')
    await value.add('images_11', item)
    assert value.expected_image_keys['images_11'] == [image_file_key(NEW), image_file_key(OTHER)]
    assert await value.verify('images_11', item)
    assert any('按上传响应文件键核对' in note for note in value.notes)
    value._submitted = True
    await value.close()
    await value.open(ITEM)
    assert await value.readback('images_11', item)
    # 回读不能接受另一个键。
    page.sources['images_11'][1] = OLD
    with pytest.raises(DriverError) as caught:
        await value.readback('images_11', item)
    assert caught.value.kind == 'mismatch'
    assert Path(caught.value.screenshot_path).is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize('expected,actual', [
    ([image_file_key(NEW), image_file_key(OTHER)], [OTHER, NEW]),
    ([image_file_key(NEW), None], [OTHER, NEW]),
])
async def test_response_mismatch_never_submits_and_report_keeps_screenshot(tmp_path, monkeypatch, expected, actual):
    page, upload_page = Page(), Page()
    value = make_driver(tmp_path, [page, upload_page])
    item = material(tmp_path, 'images_11', count=2)
    stub_uploader(monkeypatch, {'images_11': expected})
    uploads(monkeypatch, sources=actual)
    checks = {module: item if module == 'images_11' else Precheck(module, 'no_material')
              for module in MODULE_ORDER}
    with StateStore(tmp_path / 'state.sqlite3') as store:
        result = await Engine(value, store, prechecker=lambda task: checks,
                              lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs').run_batch(
                                  [Task(ITEM, tmp_path)], plan(['images_11']))
        assert result['items'][0]['status'] == 'failed'
        assert not store.unresolved_submissions()
        row = store.get_module(ITEM, 'images_11')
        assert row['error_type'] == 'mismatch' and row['action'] == ('material_recheck' if None in expected else 'add')
        if None in expected:
            assert page.sources['images_11'] == [OLD] and ('upload', 'images_11') not in page.calls
        shot = Path(row['screenshot_path'])
        assert shot.is_file() and tmp_path / 'runs' / result['run_id'] / 'shots' in shot.parents
        baseline = json.loads(Path(row['baseline_path']).read_text(encoding='utf-8'))['data']
        assert baseline['preuploaded_file_keys'] == expected
        assert ('文件键不完整' in baseline['verification_note']) is (None in expected)
        workbook = load_workbook(result['report_path'], read_only=True)
        try:
            report_rows = list(workbook['失败'].iter_rows(values_only=True))
        finally:
            workbook.close()
        assert report_rows[1][7] == str(shot)
    assert ('click', '提交宝贝信息') not in page.calls
    assert page.closed and upload_page.closed
    assert value.expected_image_keys == {}


@pytest.mark.asyncio
async def test_prepare_failure_report_contains_screenshot_without_edit_page(tmp_path, monkeypatch):
    edit_page, upload_page = Page(), Page()
    value = make_driver(tmp_path, [edit_page, upload_page])
    stub_uploader(monkeypatch, {}, DriverError('deterministic', '平台拒收，没传上', module='images_11'))
    item = material(tmp_path, 'images_11')
    checks = {module: item if module == 'images_11' else Precheck(module, 'no_material')
              for module in MODULE_ORDER}
    with StateStore(tmp_path / 'state.sqlite3') as store:
        result = await Engine(value, store, prechecker=lambda task: checks,
                              lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs').run_batch(
                                  [Task(ITEM, tmp_path)], plan(['images_11']))
        row = store.get_module(ITEM, 'images_11')
        assert result['items'][0]['status'] == 'failed'
        assert row['action'] == 'prepare_materials'
        assert Path(row['screenshot_path']).is_file()
        assert store.list_run_items(result['run_id'])[0]['counted'] is True
        workbook = load_workbook(result['report_path'], read_only=True)
        try:
            assert list(workbook['失败'].iter_rows(values_only=True))[1][7] == row['screenshot_path']
        finally:
            workbook.close()
    assert len(value.session.opens) == 2
    assert upload_page.closed and edit_page.closed
    assert not any(call[0] == 'click' for call in edit_page.calls)


@pytest.mark.asyncio
async def test_explicit_save_failure_keeps_screenshot_in_report_without_resubmit(tmp_path, monkeypatch):
    # 测试内存放行，仅验证提交状态机；不修改仓库真实验证登记。
    monkeypatch.setattr(real_gate, 'verified_modules', lambda path=None: IMAGE_MODULES)
    page, upload_page = Page(), Page()
    page.success, page.save_error = False, '保存失败'
    value = make_driver(tmp_path, [page, upload_page])
    stub_uploader(monkeypatch, {'images_11': [image_file_key(NEW)]})
    uploads(monkeypatch, sources=[NEW])
    item = material(tmp_path, 'images_11')
    checks = {module: item if module == 'images_11' else Precheck(module, 'no_material')
              for module in MODULE_ORDER}
    with StateStore(tmp_path / 'state.sqlite3') as store:
        result = await Engine(value, store, prechecker=lambda task: checks,
                              lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs').run_batch(
                                  [Task(ITEM, tmp_path)], plan(['images_11'], 'auto'))
        row = store.get_module(ITEM, 'images_11')
        assert result['items'][0]['status'] == 'failed'
        assert row['action'] == 'confirm_saved' and row['error_type'] == 'save_failed'
        assert Path(row['screenshot_path']).is_file()
        assert not store.unresolved_submissions()
        workbook = load_workbook(result['report_path'], read_only=True)
        try:
            assert list(workbook['失败'].iter_rows(values_only=True))[1][7] == row['screenshot_path']
        finally:
            workbook.close()
    assert page.calls.count(('click', '提交宝贝信息')) == 1
    assert len(value.session.opens) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['read_current', 'delete', 'add', 'verify', 'readback'])
async def test_image_operation_failure_always_captures_current_page(tmp_path, monkeypatch, action):
    upload_page, page = Page(), Page()
    value = make_driver(tmp_path, [upload_page, page])
    item = material(tmp_path, 'images_11')
    stub_uploader(monkeypatch, {'images_11': [image_file_key(NEW)]})
    await value.prepare_materials(Task(ITEM, tmp_path), {'images_11': item})
    await value.open(ITEM)
    if action == 'read_current':
        page.sources['images_11'] = None
    elif action == 'delete':
        page.stuck_delete = True
    elif action == 'add':
        page.sources['images_11'] = []
        uploads(monkeypatch, count=0)
    with pytest.raises(DriverError) as caught:
        args = ('images_11',) if action in ('read_current', 'delete') else ('images_11', item)
        await getattr(value, action)(*args)
    assert Path(caught.value.screenshot_path).is_file()
    assert action in Path(caught.value.screenshot_path).name
    assert ('click', '提交宝贝信息') not in page.calls
