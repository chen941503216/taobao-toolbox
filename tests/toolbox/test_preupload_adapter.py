"""原生素材中心预传与台账在假页面上的离线回归。"""
import asyncio
import hashlib
import builtins
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from toolbox.drivers import preupload_adapter
from toolbox.drivers.image_adapter import (ImagePublisherAdapter, MissingPreuploadedError, image_file_key,
                                           validate_image_names)
from toolbox.drivers.preupload_adapter import (
    DUPLICATE_IMAGES_JS, ImagePreuploader, append_ledger, load_ledger, md5_of,
)
from toolbox.engine.driver import DriverError
from task_runner.executor_base import AttentionRequired
from task_runner.executors import taobao_list_real as listing
from tests.toolbox.test_image_adapter import ITEM, Page as EditPage, material, REAL_KEY, REAL_URL


class Locator:
    def __init__(self, page, selector, has_text=None):
        self.page, self.selector, self.has_text = page, selector, has_text

    @property
    def first(self):
        return self

    @property
    def last(self):
        return self

    def locator(self, selector, has_text=None):
        return Locator(self.page, selector, has_text)

    def get_by_text(self, text, exact=False):
        if text == preupload_adapter.FOLDER_NAME:
            return Locator(self.page, 'folder-option', has_text=text)
        return Locator(self.page, 'text-node', has_text=text)

    async def count(self):
        if 'next-dialog-close' in self.selector:
            return 0
        if self.selector == 'folder-option':
            return int(self.page.folder_exists)
        if self.has_text == '新文件夹名称':
            return int(self.page.create_dialog_open)
        return 1

    async def bounding_box(self):
        return {'x': 1, 'y': 1, 'width': 20, 'height': 10}

    async def inner_text(self):
        if self.has_text == '新文件夹名称':
            return (
                f'新建文件夹\n所属上级文件夹\n{self.page.create_parent_name}\n'
                '新文件夹名称0/20\n确定\n取消'
            )
        return '上传至\n自动上架' if self.page.folder_selected else f'上传至\n{self.page.root_folder_name}'

    async def input_value(self):
        return self.page.typed_text

    async def click(self):
        self.page.clicks.append((self.selector, self.has_text))
        if self.selector == 'folder-option':
            self.page.folder_selected = True
        elif self.has_text == '新建文件夹':
            self.page.create_dialog_open = True
            self.page.typed_text = ''
        elif self.has_text == '确定':
            if not self.page.create_dialog_stuck:
                self.page.create_dialog_open = False
                if self.page.can_create_folder and self.page.typed_text == preupload_adapter.FOLDER_NAME:
                    self.page.created_folders.append(self.page.typed_text)
                    if self.page.create_needs_reload:
                        self.page._pending_folder_on_reload = True
                    else:
                        self.page.folder_exists = True
                        if self.page.auto_select_on_create:
                            self.page.folder_selected = True

    async def set_input_files(self, payloads):
        assert all(p["mimeType"] == "image/jpeg" and isinstance(p["buffer"], bytes) for p in payloads)
        self.page.rounds.append(list(payloads))
        for payload in payloads:
            name = payload["name"]
            self.page.names.append(name)
            if self.page.mode == 'rejected':
                body = {'success': False, 'errorCode': 'PICTURE_NOT_SAFE', 'message': '不安全图片'}
            elif self.page.mode in ('missing', 'search', 'mixed'):
                body = None
                if self.page.mode == 'mixed' and len(self.page.names) == 1:
                    body = {'success': True, 'object': {'fileName': name, 'fileId': 1, 'url': REAL_URL}}
            else:
                body = {'success': True, 'object': {'fileName': name, 'fileId': 1, 'url': self.page.response_url}}
            request = Request(json.dumps(body) if body else None)
            self.page.handlers['request'](request)
            self.page.handlers['requestfinished'](request)


class Request:
    method = 'POST'
    url = 'https://stream-upload.taobao.com/api/upload.api?folderId=123'
    def __init__(self, body):
        self.body = body

    async def response(self):
        return self

    status = 200

    async def text(self):
        return self.body


class Page:
    def __init__(self, mode='response'):
        self.mode, self.handlers = mode, {}
        self.rounds, self.names, self.clicks, self.visits, self.shots = [], [], [], [], []
        self.folder_exists, self.folder_selected = True, False
        self.root_folder_name = preupload_adapter.ROOT_FOLDER_NAME
        self.create_parent_name = preupload_adapter.ROOT_FOLDER_NAME
        self.can_create_folder = True
        self.create_needs_reload = False
        self.auto_select_on_create = False
        self.create_dialog_open = False
        self.create_dialog_stuck = False
        self._pending_folder_on_reload = False
        self.typed_text = ''
        self.created_folders = []
        self.url, self.frames = '', []
        self.response_url = REAL_URL
        self.captcha, self.fail_shot, self.fail_navigation = False, False, False
        self.mouse = SimpleNamespace(move=self.nothing)
        self.keyboard = SimpleNamespace(press=self._key_press, type=self._key_type)

    async def nothing(self, *args, **kwargs):
        pass

    async def _key_press(self, key):
        if key == 'Backspace':
            self.typed_text = ''

    async def _key_type(self, text):
        self.typed_text += text

    def on(self, event, callback):
        self.handlers[event] = callback

    async def goto(self, url, **kwargs):
        self.visits.append(url)
        if self.fail_navigation:
            raise TimeoutError('offline fake timeout')
        if self._pending_folder_on_reload and url == preupload_adapter.SUCAI_URL:
            self.folder_exists = True
            self._pending_folder_on_reload = False
        self.url = 'https://login.taobao.com/' if self.mode == 'login' else url

    async def title(self):
        return ''

    def locator(self, selector, has_text=None):
        return Locator(self, selector, has_text)

    async def evaluate(self, expression, *args):
        if expression == DUPLICATE_IMAGES_JS:
            return [{'name': name, 'src': self.response_url} for name in self.names]
        if 'document.body.innerText' in expression:
            return '\n'.join(self.names) if self.mode == 'mixed' else ''
        if 'document.body &&' in expression:
            return ''
        if '.baxia-dialog, .baxia-dialog-mask' in expression:
            return self.captcha
        return False

    async def screenshot(self, path):
        self.shots.append(path)
        if self.fail_shot:
            raise OSError('fake screenshot error')
        Path(path).write_bytes(b'fake screenshot')


def uploader(tmp_path, monkeypatch, log=None):
    waits = []
    async def sleep(seconds):
        waits.append(seconds)
        await asyncio.sleep(0)
    result = ImagePreuploader(tmp_path / 'data' / 'preupload.jsonl', tmp_path / 'run' / 'preupload', log, sleep=sleep)
    result.waits = waits
    return result


@pytest.fixture(autouse=True)
def prohibit_scripts_ledger_io(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    def check(path):
        if isinstance(path, (str, Path)):
            value = Path(path).resolve()
            assert not (value.suffix == '.jsonl' and scripts in value.parents), 'old ledger access forbidden'
    open_file, read_text, is_file = builtins.open, Path.read_text, Path.is_file
    def guarded_open(path, *args, **kwargs):
        check(path)
        return open_file(path, *args, **kwargs)
    def guarded_read(path, *args, **kwargs):
        check(path)
        return read_text(path, *args, **kwargs)
    def guarded_is_file(path):
        check(path)
        return is_file(path)
    monkeypatch.setattr(builtins, 'open', guarded_open)
    monkeypatch.setattr(Path, 'read_text', guarded_read)
    monkeypatch.setattr(Path, 'is_file', guarded_is_file)


def test_independent_preuploader_paths_do_not_touch_env_or_create_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv('PREUPLOAD_LEDGER', '/forbidden/scripts/preupload_ledger.jsonl')
    first = ImagePreuploader(tmp_path / 'one.jsonl', tmp_path / 'stage')
    second = ImagePreuploader(tmp_path / 'two.jsonl', tmp_path / 'other-stage')
    assert os.environ['PREUPLOAD_LEDGER'] == '/forbidden/scripts/preupload_ledger.jsonl'
    assert first.ledger_path == (tmp_path / 'one.jsonl').resolve()
    assert second.ledger_path == (tmp_path / 'two.jsonl').resolve()
    assert first.staging_dir == (tmp_path / 'stage').resolve()
    assert not list(tmp_path.iterdir())


def test_original_uploader_success_and_resume_are_compatible_with_picker(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    page = Page()
    keys = asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert keys == {'images_34': [REAL_KEY, REAL_KEY]}
    assert len(page.rounds) == 1
    assert len(page.visits) == 1
    assert load_ledger(up.ledger_path).keys() == listing.preuploaded_names(up.ledger_path)
    assert [p["buffer"] for p in page.rounds[0]] == [p.read_bytes() for p in mat.files]
    second = Page()
    second.names = list(page.names)
    assert asyncio.run(up.prepare(second, ITEM, {'images_34': mat})) == keys
    assert second.visits == []
    assert second.rounds == []
    assert len(load_ledger(up.ledger_path)) == 2
    assert any(7 <= wait <= 11 for wait in up.waits)


@pytest.mark.parametrize('module', ['images_34', 'images_11', 'long_image', 'detail'])
def test_original_preupload_records_drive_original_picker_without_local_upload(tmp_path, monkeypatch, module):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path, module)
    preupload_page = Page()
    asyncio.run(up.prepare(preupload_page, ITEM, {module: mat}))
    page = EditPage()
    page.library = list(load_ledger(up.ledger_path))
    async def sleep(seconds):
        pass
    monkeypatch.setattr(listing, '_sleep', sleep)
    adapter = ImagePublisherAdapter(page, ITEM, module, mat, tmp_path / 'edit', ledger_path=up.ledger_path)
    result = asyncio.run(adapter.upload())
    assert result == ({'uploaded': 2, 'picked': 2, 'module_imgs': 2} if module == 'detail' else 2)
    assert not page.uploads
    assert len(page.detail if module == 'detail' else page.filled) == len(mat.files)


@pytest.mark.parametrize('mode,phrase', [('rejected', '平台拒收'), ('missing', '没传上')])
def test_rejected_or_unconfirmed_after_original_three_rounds_is_deterministic(tmp_path, monkeypatch, mode, phrase):
    up = uploader(tmp_path, monkeypatch)
    page = Page(mode)
    with pytest.raises(DriverError, match=phrase) as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert caught.value.kind == 'deterministic'
    assert caught.value.module == 'images_34'
    assert caught.value.item_failure is (mode == 'rejected')
    assert len(page.rounds) == 3
    assert not load_ledger(up.ledger_path)
    assert any(20 <= wait <= 40 for wait in up.waits)


def test_legacy_search_record_is_upgraded_to_strong_response_on_prepare(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    plan = up._plan(ITEM, 'images_34', mat, {})
    for item in plan['items']:
        append_ledger({'type': 'file', 'status': 'ok', 'name': item['name'], 'md5': item['md5'], 'via': 'search'}, up.ledger_path)
    page = Page()
    result = asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert result == {'images_34': [REAL_KEY, REAL_KEY]}
    assert len(page.rounds) == 1
    records = list(load_ledger(up.ledger_path).values())
    assert all(rec['via'] == 'response' and rec['url'] == REAL_URL for rec in records)


def test_partial_unconfirmed_upload_fails_without_search_fallback(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    page = Page('mixed')
    with pytest.raises(DriverError, match='没传上') as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert caught.value.kind == 'deterministic'
    assert caught.value.item_failure is False
    assert len(page.rounds) == 3
    records = list(load_ledger(up.ledger_path).values())
    assert len(records) == 1 and records[0]['via'] == 'response'


@pytest.mark.parametrize('fail_shot', [False, True])
def test_original_captcha_stops_even_if_original_screenshot_fails(tmp_path, monkeypatch, fail_shot):
    log = []
    up = uploader(tmp_path, monkeypatch, log.append)
    page = Page()
    page.captcha, page.fail_shot = True, fail_shot
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert caught.value.kind == 'captcha'
    assert not page.rounds
    assert Path(page.shots[0]).parent == up.staging_dir
    if fail_shot:
        assert '截图失败' in log[0]


def test_captcha_error_survives_failing_screenshot_log_callback(tmp_path, monkeypatch):
    def log(message):
        raise RuntimeError('callback failed')
    up = uploader(tmp_path, monkeypatch, log)
    page = Page()
    page.captcha = page.fail_shot = True
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert caught.value.kind == 'captcha'


def test_original_guard_detects_login_during_preupload(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    page = Page('login')
    with pytest.raises(AttentionRequired) as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert caught.value.kind == 'login_expired'
    assert not page.rounds


@pytest.mark.parametrize('create_needs_reload', [False, True])
@pytest.mark.parametrize('auto_select_on_create', [False, True])
def test_missing_folder_is_auto_created_at_root_and_selected(
        tmp_path, monkeypatch, create_needs_reload, auto_select_on_create):
    up = uploader(tmp_path, monkeypatch)
    page = Page()
    page.folder_exists = False
    page.create_needs_reload = create_needs_reload
    page.auto_select_on_create = auto_select_on_create
    result = asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert result == {'images_34': [REAL_KEY, REAL_KEY]}
    assert page.created_folders == [preupload_adapter.FOLDER_NAME]
    assert page.folder_selected is True
    assert len(page.rounds) == 1
    assert len(page.visits) == (2 if create_needs_reload else 1)


@pytest.mark.parametrize('wrong_where', ['upload_dialog_head', 'create_dialog_parent'])
def test_missing_folder_refuses_auto_create_outside_root_folder(tmp_path, monkeypatch, wrong_where):
    up = uploader(tmp_path, monkeypatch)
    page = Page()
    page.folder_exists = False
    if wrong_where == 'upload_dialog_head':
        page.root_folder_name = '店铺旧目录'
    else:
        page.create_parent_name = '店铺旧目录'
    with pytest.raises(DriverError, match='全部图片') as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert caught.value.kind == 'deterministic'
    assert page.created_folders == []
    assert not page.rounds


@pytest.mark.parametrize('reason', ['still_missing', 'stuck_open'])
def test_missing_folder_fails_closed_when_creation_does_not_produce_folder(tmp_path, monkeypatch, reason):
    up = uploader(tmp_path, monkeypatch)
    page = Page()
    page.folder_exists = False
    if reason == 'still_missing':
        page.can_create_folder = False
    else:
        page.create_dialog_stuck = True
    with pytest.raises(DriverError, match=preupload_adapter.FOLDER_NAME) as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert caught.value.kind == 'deterministic'
    assert not page.rounds
    assert page.folder_selected is False


def test_original_navigation_exhaustion_is_retryable(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    page = Page()
    page.fail_navigation = True
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert caught.value.kind == 'timeout'
    assert len(page.visits) == 3
    assert up.waits == [30, 60, 90]


def test_conflicting_md5_prevents_any_platform_navigation(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    asyncio.run(up.prepare(Page(), ITEM, {'images_34': mat}))
    record = next(iter(load_ledger(up.ledger_path).values()))
    record['md5'] = 'different'
    append_ledger(record, up.ledger_path)
    page = Page()
    with pytest.raises(DriverError, match='md5 不一致') as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert caught.value.item_failure is True
    assert page.visits == page.rounds == []


@pytest.mark.parametrize('url', [None, 'https://example.invalid/unknown.jpg'])
def test_response_without_file_identity_cannot_use_search_fallback(tmp_path, monkeypatch, url):
    up = uploader(tmp_path, monkeypatch)
    page = Page()
    page.response_url = url
    with pytest.raises(DriverError, match='缺少可识别的文件键') as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert caught.value.kind == 'mismatch'


def test_scripts_paths_are_rejected_before_ledger_io(tmp_path):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    for ledger, stage in [(scripts / 'anything.jsonl', tmp_path),
                          (tmp_path / 'safe.jsonl', scripts / 'stage')]:
        with pytest.raises(DriverError, match='不能位于 scripts/'):
            ImagePreuploader(ledger, stage)


def test_scripts_symlink_is_rejected_before_ledger_io(tmp_path, make_symlink):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    make_symlink(tmp_path / 'alias', scripts, target_is_directory=True)
    with pytest.raises(DriverError, match='不能位于 scripts/'):
        ImagePreuploader(tmp_path / 'alias' / 'anything.jsonl', tmp_path)

@pytest.mark.parametrize('module', ['images_34', 'detail'])
def test_missing_ledger_record_before_adapter_upload_never_falls_back_to_upload(tmp_path, monkeypatch, module):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path, module)
    asyncio.run(up.prepare(Page(), ITEM, {module: mat}))
    page = EditPage()
    page.library = list(load_ledger(up.ledger_path))
    async def sleep(seconds):
        pass
    monkeypatch.setattr(listing, '_sleep', sleep)
    # 模拟台账被清空或仅含弱记录时，适配器拒绝本地上传并失败退出。
    up.ledger_path.write_text('', encoding='utf-8')
    adapter = ImagePublisherAdapter(page, ITEM, module, mat, tmp_path / 'edit', ledger_path=up.ledger_path)
    with pytest.raises(DriverError, match='尚未预传成功'):
        asyncio.run(adapter.upload())
    assert not page.uploads


def test_cleanup_error_does_not_lose_response_receipt(tmp_path, monkeypatch):
    from toolbox.drivers.preupload_adapter import _SucaiUploader
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path, count=2)
    page = Page()
    timeout = TimeoutError('cleanup timeout')
    original = _SucaiUploader.close_dialogs
    async def close_dialogs(self):
        if self.page is page and page.rounds:
            raise timeout
        await original(self)
    monkeypatch.setattr(_SucaiUploader, 'close_dialogs', close_dialogs)
    with pytest.raises(TimeoutError) as error:
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert error.value is timeout
    receipts = load_ledger(up.ledger_path)
    assert len(receipts) == 2
    for payload in page.rounds[0]:
        name, raw = payload['name'], payload['buffer']
        assert receipts[name]['md5'] == hashlib.md5(raw).hexdigest()
        assert receipts[name]['size'] == len(raw)
        assert (ITEM, name, REAL_KEY) in up.uploaded_receipts
    retry = Page()
    assert asyncio.run(up.prepare(retry, ITEM, {'images_34': mat})) == {'images_34': [REAL_KEY] * 2}
    assert not retry.rounds


@pytest.mark.parametrize('scenario', ['normal', 'oversize', 'partial'])
def test_payload_budget_uses_actual_bytes_and_keeps_successful_subbatches(tmp_path, monkeypatch, scenario):
    from toolbox.drivers import preupload_adapter
    from toolbox.materials.naming import fingerprint_files
    mat = material(tmp_path, 'detail', count=6)
    for index, path in enumerate(mat.files):
        target = (51 if scenario == 'oversize' and index == 0 else 9) * 1024 * 1024
        with path.open('r+b') as stream:
            stream.truncate(target)
    mat.fingerprint = fingerprint_files(mat.files)
    up = uploader(tmp_path, monkeypatch)
    page = Page('mixed' if scenario == 'partial' else 'response')
    if scenario == 'oversize':
        with pytest.raises(DriverError) as caught:
            asyncio.run(up.prepare(page, ITEM, {'detail': mat}))
        assert caught.value.kind == 'invalid_material' and not page.visits and not page.rounds
    elif scenario == 'partial':
        monkeypatch.setattr(preupload_adapter, 'MAX_RETRY_ROUNDS', 1)
        with pytest.raises(DriverError, match='没传上'):
            asyncio.run(up.prepare(page, ITEM, {'detail': mat}))
        assert [len(part) for part in page.rounds] == [5, 1, 5]
        assert page.names.count(page.names[0]) == 1
        assert len(load_ledger(up.ledger_path)) == 1
    else:
        asyncio.run(up.prepare(page, ITEM, {'detail': mat}))
        assert [len(part) for part in page.rounds] == [5, 1]
        assert all(sum(len(p['buffer']) for p in part) <= preupload_adapter.MAX_FILE_PAYLOAD_BYTES
                   for part in page.rounds)
        assert len(load_ledger(up.ledger_path)) == 6 and len(set(page.names)) == 6


@pytest.mark.parametrize('when', ['before_delivery', 'after_delivery', 'before_retry'])
def test_staged_disk_replacement_cannot_bind_wrong_upload_bytes(tmp_path, monkeypatch, when):
    from toolbox.drivers import preupload_adapter as adapter
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path, count=1)
    old = mat.files[0].read_bytes()
    page = Page('missing' if when == 'before_retry' else 'response')
    original_nap, original_input = adapter._SucaiUploader._nap, Locator.set_input_files
    def stage_file():
        return next(up.staging_dir.glob('*/*.jpg'))
    async def nap(self, lo, hi):
        await original_nap(self, lo, hi)
        if (when == 'before_delivery' and (lo, hi) == (1, 2.5)
                or when == 'before_retry' and (lo, hi) == (20, 40)):
            stage_file().write_bytes(b'wrong image bytes')
    async def deliver(self, payloads):
        if when == 'after_delivery':
            stage_file().write_bytes(b'wrong image bytes')
        await original_input(self, payloads)
        if when == 'after_delivery':
            stage_file().write_bytes(old)
    monkeypatch.setattr(adapter._SucaiUploader, '_nap', nap)
    monkeypatch.setattr(Locator, 'set_input_files', deliver)
    if when == 'after_delivery':
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
        assert page.rounds[0][0]['buffer'] == old
        assert next(iter(load_ledger(up.ledger_path).values()))['md5'] == md5_of(mat.files[0])
    else:
        with pytest.raises(DriverError) as error:
            asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
        assert error.value.kind == 'material_changed' and not load_ledger(up.ledger_path)
        assert len(page.rounds) == int(when == 'before_retry')


def test_detail_uses_per_file_precheck_digest_after_tall_filter(tmp_path, monkeypatch):
    from PIL import Image
    from toolbox.materials.precheck import precheck_module
    from toolbox.models import Task
    from toolbox.materials.naming import fingerprint_files
    folder = tmp_path / '详情图'
    folder.mkdir()
    short, tall = folder / 'a.jpg', folder / 'b.jpg'
    Image.new('RGB', (40, 40)).save(short)
    Image.new('RGB', (40, 100)).save(tall)
    mat = precheck_module(Task(ITEM, tmp_path), 'detail')
    assert mat.status == 'ready' and mat.files == [short]
    assert mat.fingerprint == fingerprint_files([short, tall])
    up = uploader(tmp_path, monkeypatch)
    assert up._plan(ITEM, 'detail', mat, {})['items'][0]['sha256'] == mat.payload['file_sha256s'][0]
    Image.new('RGB', (40, 40), 'red').save(short)
    page = Page()
    with pytest.raises(DriverError) as caught:
        asyncio.run(up.prepare(page, ITEM, {'detail': mat}))
    assert caught.value.kind == 'material_changed' and not page.visits


@pytest.mark.asyncio
async def test_sku_receipt_from_failed_cleanup_is_reused_on_outer_retry(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from toolbox.drivers import preupload_adapter as upload
    from toolbox.drivers.image_search import exact_image_card
    from toolbox.drivers.real import RealDriver
    from toolbox.engine import Engine
    from toolbox.engine.fake import FakeDriver
    from toolbox.models import MODULE_ORDER, Precheck, Task
    from toolbox.state import StateStore
    from .test_image_search_evidence import SearchFixture
    from .test_real_images import plan
    from .test_sku_preparation import sku_material

    class UploadPage(Page):
        async def close(self):
            self.closed = True

    first, second = UploadPage('mixed'), UploadPage()
    pages = iter((first, second))
    async def new_page():
        return next(pages)
    real_driver = RealDriver(SimpleNamespace(new_page=new_page, ensure_login=AsyncMock()), output_dir=tmp_path / 'real')
    monkeypatch.setattr(real_driver, '_guard_image_page', AsyncMock())
    # Yield locally so that the requestfinished response body is collected.
    async def offline_sleep(_seconds):
        await asyncio.sleep(0)
    monkeypatch.setattr(upload, '_sleep', offline_sleep)
    original_close = upload._SucaiUploader.close_dialogs
    async def close_dialogs(self):
        if self.page is first and first.rounds:
            raise TimeoutError('first round cleanup timeout')
        await original_close(self)
    monkeypatch.setattr(upload._SucaiUploader, 'close_dialogs', close_dialogs)

    mat = sku_material(tmp_path)
    task = Task(ITEM, tmp_path)
    names = validate_image_names(ITEM, 'sku_images', mat)
    fixture = SearchFixture('empty', name=names[0], key=REAL_KEY)
    independent = AsyncMock(return_value=True)
    events = []

    class Driver(FakeDriver):
        def set_run_directory(self, path):
            real_driver.set_run_directory(path)
        async def prepare_materials(self, task, materials):
            await real_driver.prepare_materials(task, materials)
        async def add(self, module, material):
            assert real_driver._preuploaded_keys[module][0] == REAL_KEY
            await exact_image_card(fixture, fixture.frame, fixture.box, names[0], REAL_KEY,
                                   module=module, file_key=image_file_key, search=fixture.search,
                                   guard=AsyncMock(), wait=fixture.wait, recent=real_driver._uploaded_this_run,
                                   confirm_missing=independent)
        async def recover_missing_materials(self, *args):
            pytest.fail('a newly uploaded cached receipt must not be uploaded again')

    config = plan(['sku_images'])
    config['retry']['max_attempts'] = 2
    checks = {m: mat if m == 'sku_images' else Precheck(m, 'no_material') for m in MODULE_ORDER}
    with StateStore(tmp_path / 'state.sqlite3') as store:
        result = await Engine(Driver(), store, prechecker=lambda _: checks, sleep=offline_sleep,
                              event_callback=events.append, lock_path=tmp_path / 'lock').run_batch([task], config)
    assert result['items'][0]['attempts'] == 2 and result['items'][0]['error_type'] == 'timeout'
    assert first.closed and second.closed and first.names == names and second.names == names[1:]
    assert fixture.attempts == 2 and real_driver._uploaded_this_run(names[0], REAL_KEY)
    assert any('cleanup timeout' in str(event) for event in events)
    independent.assert_not_awaited()
