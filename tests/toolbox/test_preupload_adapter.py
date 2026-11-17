"""原素材中心 Uploader / upload_product 在假页面上的离线回归。"""
import asyncio
import builtins
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from toolbox.drivers.preupload_adapter import DUPLICATE_IMAGES_JS, LIBRARY_SEARCH_STATE_JS, LIBRARY_REVALIDATE_JS, ImagePreuploader, load_preupload_module
from toolbox.drivers.image_adapter import ImagePublisherAdapter, pick_only_method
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

    def locator(self, selector):
        return Locator(self.page, selector)

    def get_by_text(self, text, exact=False):
        return Locator(self.page, 'folder-option')

    async def count(self):
        if 'next-dialog-close' in self.selector:
            return 0
        if self.selector == 'folder-option':
            return int(self.page.folder_exists)
        return 1

    async def bounding_box(self):
        return {'x': 1, 'y': 1, 'width': 20, 'height': 10}

    async def inner_text(self):
        return '上传至\n自动上架' if self.page.folder_selected else '上传至\n全部图片'

    async def click(self):
        self.page.clicks.append((self.selector, self.has_text))
        if self.selector == 'folder-option':
            self.page.folder_selected = True

    async def set_input_files(self, paths):
        self.page.rounds.append(list(paths))
        for path in paths:
            name = Path(path).name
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
        self.url, self.frames = '', []
        self.response_url = REAL_URL
        self.captcha, self.fail_shot, self.fail_navigation = False, False, False
        self.mouse = SimpleNamespace(move=self.nothing)
        self.keyboard = SimpleNamespace(press=self.nothing, type=self.nothing)

    async def nothing(self, *args, **kwargs):
        pass

    def on(self, event, callback):
        self.handlers[event] = callback

    async def goto(self, url, **kwargs):
        self.visits.append(url)
        if self.fail_navigation:
            raise TimeoutError('offline fake timeout')
        self.url = 'https://login.taobao.com/' if self.mode == 'login' else url

    async def title(self):
        return ''

    def locator(self, selector, has_text=None):
        return Locator(self, selector, has_text)

    async def evaluate(self, expression, *args):
        if expression == LIBRARY_REVALIDATE_JS:
            return {'state': await self.evaluate(LIBRARY_SEARCH_STATE_JS, args[0]['word']),
                    'rows': await self.evaluate(DUPLICATE_IMAGES_JS, args[0])}
        if expression == LIBRARY_SEARCH_STATE_JS:
            return {'ready': True, 'empty': False}
        if expression == DUPLICATE_IMAGES_JS:
            return [{'name': name, 'src': self.response_url} for name in self.names]
        if 'document.body.innerText' in expression:
            return '\n'.join(self.names) if self.mode in ('search', 'mixed') else ''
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
    result = ImagePreuploader(tmp_path / 'data' / 'preupload.jsonl', tmp_path / 'run' / 'preupload', log)
    waits = []
    async def sleep(seconds):
        waits.append(seconds)
        await asyncio.sleep(0)
    monkeypatch.setattr(result.legacy, 'asyncio', SimpleNamespace(sleep=sleep, ensure_future=asyncio.ensure_future))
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


def test_isolated_import_binds_default_paths_without_global_side_effects(tmp_path, monkeypatch):
    monkeypatch.setenv('PREUPLOAD_LEDGER', '/forbidden/scripts/preupload_ledger.jsonl')
    previous_path = list(sys.path)
    legacy = load_preupload_module(tmp_path / 'one.jsonl', tmp_path / 'stage')
    second = load_preupload_module(tmp_path / 'two.jsonl', tmp_path / 'other-stage')
    assert sys.path == previous_path
    assert os.environ['PREUPLOAD_LEDGER'] == '/forbidden/scripts/preupload_ledger.jsonl'
    assert legacy.LEDGER == tmp_path / 'one.jsonl'
    assert legacy.append_ledger.__defaults__ == legacy.load_ledger.__defaults__ == (legacy.LEDGER,)
    assert second.LEDGER == tmp_path / 'two.jsonl'
    assert legacy.STAGING == tmp_path / 'stage'
    assert not list(tmp_path.iterdir())
    for name in ('upload_product', 'attribute_responses', 'find_in_library'):
        assert Path(getattr(legacy, name).__code__.co_filename).name == 'preupload.py'
    for name in ('open_home', 'upload_round', 'search_names'):
        assert Path(getattr(legacy.Uploader, name).__code__.co_filename).name == 'preupload.py'
    # 不调用可能遍历素材、连 CDP 或启动视频的入口。
    for name in ('run', 'main', 'plan_product', 'resolve_folders', 'publish_names'):
        monkeypatch.setattr(legacy, name, lambda *args, **kwargs: pytest.fail('CLI entry must not execute'))


def test_original_uploader_success_and_resume_are_compatible_with_picker(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    page = Page()
    keys = asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert keys == {'images_34': [REAL_KEY, REAL_KEY]}
    assert len(page.rounds) == 1
    assert len(page.visits) == 1
    assert up.legacy.load_ledger().keys() == listing.preuploaded_names(up.ledger_path)
    assert [Path(p).read_bytes() for p in page.rounds[0]] == [p.read_bytes() for p in mat.files]
    second = Page()
    second.names = list(page.names)
    assert asyncio.run(up.prepare(second, ITEM, {'images_34': mat})) == keys
    assert second.rounds == []
    assert len(up.legacy.load_ledger()) == 2
    assert any(7 <= wait <= 11 for wait in up.waits)


@pytest.mark.parametrize('module', ['images_34', 'images_11', 'long_image', 'detail'])
def test_original_preupload_records_drive_original_picker_without_local_upload(tmp_path, monkeypatch, module):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path, module)
    preupload_page = Page()
    asyncio.run(up.prepare(preupload_page, ITEM, {module: mat}))
    page = EditPage()
    page.library = list(up.legacy.load_ledger())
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
    assert len(page.rounds) == 3
    assert not up.legacy.load_ledger()
    assert any(20 <= wait <= 40 for wait in up.waits)


@pytest.mark.parametrize('mode,expected', [('search', [None, None]), ('mixed', [REAL_KEY, None])])
def test_original_search_supplements_records_without_claiming_a_file_key(tmp_path, monkeypatch, mode, expected):
    up = uploader(tmp_path, monkeypatch)
    page = Page(mode)
    result = asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert result == {'images_34': expected}
    assert len(page.rounds) == 1
    records = list(up.legacy.load_ledger().values())
    assert any(record['via'] == 'search' and 'url' not in record for record in records)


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


def test_missing_folder_is_actionable_and_never_created(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    page = Page()
    page.folder_exists = False
    with pytest.raises(DriverError, match='请先在图片空间建一个名为「自动上架」的文件夹') as caught:
        asyncio.run(up.prepare(page, ITEM, {'images_34': material(tmp_path)}))
    assert caught.value.kind == 'deterministic'
    assert not page.rounds
    assert all('新建' not in str(click) for click in page.clicks)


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
    record = next(iter(up.legacy.load_ledger().values()))
    record['md5'] = 'different'
    up.legacy.append_ledger(record)
    page = Page()
    with pytest.raises(DriverError, match='md5 不一致'):
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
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

def test_pick_only_policy_retains_original_body_and_timing_without_global_patch(tmp_path):
    adapter = ImagePublisherAdapter(EditPage(), ITEM, 'images_34', output_dir=tmp_path)
    before = listing.find_preuploaded_in_selector
    original = adapter._upload_card_images.__func__
    bound = pick_only_method(adapter._upload_card_images)
    assert bound.__wrapped__.__code__ is original.__wrapped__.__code__
    assert bound.__code__ is original.__code__
    assert bound.__wrapped__.__globals__ is not original.__wrapped__.__globals__
    assert listing.find_preuploaded_in_selector is before


@pytest.mark.parametrize('module', ['images_34', 'detail'])
def test_ledger_disappearing_after_md5_check_still_cannot_fall_back_to_upload(tmp_path, monkeypatch, module):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path, module)
    asyncio.run(up.prepare(Page(), ITEM, {module: mat}))
    page = EditPage()
    page.library = list(up.legacy.load_ledger())
    async def sleep(seconds):
        pass
    monkeypatch.setattr(listing, '_sleep', sleep)
    # 模拟读到完整台账并完成内容校验后，原点取方法再次检查台账时已丢失。
    monkeypatch.setattr(listing, 'all_preuploaded', lambda *args, **kwargs: False)
    adapter = ImagePublisherAdapter(page, ITEM, module, mat, tmp_path / 'edit', ledger_path=up.ledger_path)
    with pytest.raises(DriverError, match='预传台账已变动'):
        asyncio.run(adapter.upload())
    assert not page.uploads
