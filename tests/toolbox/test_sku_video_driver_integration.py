"""新媒体模块调度与事务边界；假页面/适配器，不连接浏览器或店铺。"""
import asyncio
from copy import deepcopy
from pathlib import Path
import queue
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from tests.toolbox.test_materials import video
from toolbox.core.browser import BrowserSettings
from toolbox.drivers import real
from toolbox.engine import Engine
from toolbox.engine.driver import DriverError
from toolbox.engine.plan import default_plan
from toolbox.engine.real_gate import guard_driver_plan, AUTHORIZED_MODULES
from toolbox.gui.mode_policy import module_states, selfcheck_text, validate_mode_plan
from toolbox.gui.service import ToolboxService
from toolbox.materials.precheck import precheck_module
from toolbox.models import MODULE_ORDER, Task
from toolbox.state import StateStore


ITEM = '1234567890123'
OTHER = '1234567890124'
SKU_KEY = 'O1CN01fresh_!!123.jpg'
VIDEO_ID = '1835728379703134'


def media_plan(module, mode='dry'):
    plan = default_plan()
    plan['run_mode'] = mode
    plan['retry']['max_attempts'] = 1
    for name in MODULE_ORDER:
        plan['modules'][name]['enabled'] = name == module
    return plan


class Page:
    def __init__(self, calls):
        self.calls = calls
        self.url = real.EDIT_URL.format(item_id=ITEM)
        self.closed = False
        self.shop = '测试店'

    async def goto(self, url, **kwargs):
        self.calls.append(('goto', url))
        self.url = url

    async def wait_for_load_state(self, *args, **kwargs):
        pass

    async def evaluate(self, script, arg=None):
        if 'toolbox-smart-discount-read' in script:
            return []  # 本组媒体事务夹具的商品没有智能优惠字段。
        if 'toolbox-validation-text' in script:
            return ''
        raise AssertionError('未定义的假页面脚本：' + script)

    async def inner_text(self, selector):
        assert selector == 'body'
        return ''

    async def screenshot(self, path):
        self.calls.append(('screenshot', Path(path).name))

    async def close(self):
        self.calls.append(('close', self.url))
        self.closed = True


class Session:
    def __init__(self, calls):
        self.calls = calls
        self.pages = []
        self.settings = BrowserSettings(connection='cdp', cdp_url='http://127.0.0.1:9222',
                                        expected_shop_name='测试店')

    async def new_page(self):
        page = Page(self.calls)
        self.pages.append(page)
        self.calls.append(('new_page',))
        return page

    async def ensure_login(self, page):
        self.calls.append(('ensure_login',))

    def recheck_login(self):
        self.calls.append(('recheck_login',))


class SkuStub:
    def __init__(self, page, item_id, guard=None, log=None, *, recent=None, confirm_missing=None):
        self.page, self.guard = page, guard
        self.calls = page.calls
        self.snapshot = {'route': 'drawer', 'images': [
                            {'color': '白色', 'key': 'O1CN01old_!!123.jpg',
                             'url': '//img.alicdn.com/O1CN01old_!!123.jpg', 'value': '1'}],
                         'model': [{'skuId': 'sku-1', 'price': '241.43', 'quantity': 1000}]}
        self.fail_replace = False

    async def read(self):
        await self.guard()
        self.calls.append(('sku_read',))
        return deepcopy(self.snapshot)

    async def replace(self, material, keys):
        await self.guard()
        self.calls.append(('sku_replace', list(keys)))
        if self.fail_replace:
            raise DriverError('mismatch', '第二色未落地', module='sku_images')

    async def verify(self, material, keys, baseline=None):
        await self.guard()
        self.calls.append(('sku_verify', list(keys), deepcopy(baseline)))
        return True


class VideoStub:
    def __init__(self, page, item_id, guard=None, log=None, ledger_path=None, output_dir=None):
        self.page, self.guard = page, guard
        self.calls = page.calls
        self.prepared = None
        self.fail_prepare = False
        self.fail_add = False

    async def read(self):
        await self.guard()
        self.calls.append(('video_read',))
        return {'videos': ['879372323538240']}

    def prepare(self, prepared):
        self.calls.append(('video_prepare', prepared['item_id']))
        if self.fail_prepare:
            raise DriverError('invalid_material', '删除前素材失效', module='video')
        self.prepared = prepared

    async def delete(self):
        await self.guard()
        assert self.prepared
        self.calls.append(('video_delete',))

    async def add(self):
        await self.guard()
        assert self.prepared
        self.calls.append(('video_add',))
        if self.fail_add:
            raise DriverError('mismatch', '视频身份不一致', module='video')
        return {'contentId': VIDEO_ID}

    async def verify(self, expected_id, expected_type=None):
        await self.guard()
        self.calls.append(('video_verify', expected_id, expected_type))
        return True


@pytest.fixture
def media(tmp_path):
    task = Task(ITEM, tmp_path / 'materials')
    folder = task.material_dir / 'SKU图'
    folder.mkdir(parents=True)
    Image.new('RGB', (32, 32), 'white').save(folder / '白色.jpg')
    video(task.material_dir / '视频.mp4')
    return task, {name: precheck_module(task, name) for name in MODULE_ORDER}


@pytest.fixture
def wired(tmp_path, monkeypatch):
    calls = []
    session = Session(calls)
    driver = real.RealDriver(session, output_dir=tmp_path / 'runtime')
    monkeypatch.setattr(real, 'SkuImageAdapter', SkuStub)
    monkeypatch.setattr(real, 'VideoAdapter', VideoStub)

    async def guard():
        calls.append(('guard',))

    async def guard_image(page):
        calls.append(('guard_library',))

    async def read_shop(timeout_ms=15000):
        assert timeout_ms in (15000, 2000)
        return driver.page.shop

    async def clear_overlays():
        calls.append(('clear_overlays',))

    class Uploader:
        def __init__(self, *args, **kwargs):
            pass

        async def prepare(self, page, item_id, materials):
            calls.append(('image_preupload', tuple(materials)))
            return {name: [SKU_KEY for _ in material.files] for name, material in materials.items()}

        def response_keys(self, item_id, module, material):
            calls.append(('upload_response_keys', module))
            return [SKU_KEY for _ in material.files]

    monkeypatch.setattr(real, 'ImagePreuploader', Uploader)
    monkeypatch.setattr(driver, '_guard', guard)
    monkeypatch.setattr(driver, '_guard_image_page', guard_image)
    monkeypatch.setattr(driver, 'read_shop_name', read_shop)
    monkeypatch.setattr(driver, '_dismiss_overlays', clear_overlays)
    return driver, session, calls


@pytest.mark.asyncio
async def test_sku_preupload_and_noop_delete_dispatch_then_readback(wired, media):
    driver, session, calls = wired
    task, checks = media
    material = checks['sku_images']
    assert driver.preparation_uses_page({'sku_images': material})
    await driver.prepare_materials(task, {'sku_images': material})
    assert session.pages[0].closed
    await driver.open(ITEM)
    baseline = await driver.read_current('sku_images')
    assert baseline['count'] == 1 and driver._sku_baseline['model'] == baseline['model']
    await driver.delete('sku_images')
    assert not any(row[0] in ('sku_replace', 'video_delete') for row in calls)
    await driver.add('sku_images', material)
    assert await driver.verify('sku_images', material)
    before_readback = len(calls)
    assert await driver.readback('sku_images', material)
    assert [row[0] for row in calls[before_readback:] if row[0].startswith('sku_')] == ['sku_verify']
    assert driver._sku_expected == [SKU_KEY]
    assert driver._sku_fingerprint == material.fingerprint
    assert next(row for row in calls if row[0] == 'sku_verify')[2] == driver._sku_baseline
    await driver.close()


@pytest.mark.parametrize('keys', [None, [], [None], [''], [SKU_KEY, SKU_KEY]])
@pytest.mark.asyncio
async def test_sku_incomplete_receipts_rejected_before_adapter_mutation(wired, media, keys):
    driver, session, calls = wired
    task, checks = media
    await driver.open(ITEM)
    driver._preuploaded_keys['sku_images'] = keys
    driver._prepared_image_fingerprints['sku_images'] = checks['sku_images'].fingerprint
    with pytest.raises(DriverError) as caught:
        await driver.add('sku_images', checks['sku_images'])
    assert caught.value.kind == 'invalid_material'
    assert not any(row[0] == 'sku_replace' for row in calls)
    assert driver._sku_expected is None


@pytest.mark.asyncio
async def test_video_local_preparation_precedes_delete_and_identity_is_retained(wired, media):
    driver, session, calls = wired
    task, checks = media
    assert not driver.preparation_uses_page({'video': checks['video']})
    await driver.prepare_materials(task, {'video': checks['video']})
    assert session.pages == []
    await driver.open(ITEM)
    assert (await driver.read_current('video'))['count'] == 1
    await driver.delete('video')
    names = [row[0] for row in calls]
    assert names.index('video_prepare') < names.index('video_delete')
    await driver.add('video', checks['video'])
    assert driver._video_expected == VIDEO_ID
    assert await driver.verify('video', checks['video'])
    assert await driver.readback('video', checks['video'])
    assert calls[-1] == ('video_verify', VIDEO_ID, '宝贝讲解')


@pytest.mark.parametrize('prepared', [False, True])
@pytest.mark.asyncio
async def test_video_delete_requires_fresh_preparation(wired, media, prepared):
    driver, session, calls = wired
    task, checks = media
    if prepared:
        await driver.prepare_materials(task, {'video': checks['video']})
    await driver.open(ITEM)
    if prepared:
        driver._video_adapter().fail_prepare = True
    with pytest.raises(DriverError) as caught:
        await driver.delete('video')
    assert caught.value.kind == 'invalid_material'
    assert not any(row[0] == 'video_delete' for row in calls)


@pytest.mark.asyncio
async def test_video_material_change_blocks_add_after_delete(wired, media):
    driver, session, calls = wired
    task, checks = media
    await driver.prepare_materials(task, {'video': checks['video']})
    await driver.open(ITEM)
    await driver.delete('video')
    checks['video'].files[0].write_bytes(b'changed')
    with pytest.raises(DriverError) as caught:
        await driver.add('video', checks['video'])
    assert caught.value.kind == 'invalid_material'
    assert not any(row[0] == 'video_add' for row in calls)
    assert driver._video_expected is None


@pytest.mark.asyncio
async def test_preparation_cannot_reset_expectations_while_edit_page_is_open(wired, media):
    driver, session, calls = wired
    task, checks = media
    await driver.open(ITEM)
    driver._sku_expected = [SKU_KEY]
    with pytest.raises(DriverError) as caught:
        await driver.prepare_materials(task, {'video': checks['video']})
    assert caught.value.kind == 'attention'
    assert driver._sku_expected == [SKU_KEY]
    assert driver._video_prepared is None


@pytest.mark.asyncio
async def test_media_guard_rejects_shop_change_before_sku_noop_or_adapter(wired):
    driver, session, calls = wired
    await driver.open(ITEM)
    driver.page.shop = '另一店'
    with pytest.raises(DriverError) as caught:
        await driver.delete('sku_images')
    assert caught.value.kind == 'account_mismatch'
    assert not any(row[0] == 'sku_replace' for row in calls)


@pytest.mark.parametrize('submitted,next_id,preserved', [(True, ITEM, True), (False, ITEM, False),
                                                       (True, OTHER, False)])
@pytest.mark.asyncio
async def test_expectations_survive_only_same_item_submitted_reopen(wired, submitted, next_id, preserved):
    driver, session, calls = wired
    driver.item_id = ITEM
    driver._submitted = submitted
    driver._sku_expected = [SKU_KEY]
    driver._sku_baseline = {'model': ['original']}
    driver._sku_fingerprint = 'sku-fingerprint'
    driver._video_expected = VIDEO_ID
    driver._video_fingerprint = 'video-fingerprint'
    driver._sku_adapter_instance = object()
    driver._video_adapter_instance = object()
    await driver.open(next_id)
    assert (driver._sku_expected == [SKU_KEY]) is preserved
    assert (driver._sku_baseline == {'model': ['original']}) is preserved
    assert (driver._video_expected == VIDEO_ID) is preserved
    assert driver._sku_adapter_instance is driver._video_adapter_instance is None
    assert driver._submitted is False


@pytest.mark.parametrize('module', ['sku_images', 'video'])
@pytest.mark.parametrize('mode', ['confirm', 'auto'])
def test_new_modules_allow_authorized_confirm_and_auto_without_verification_claim(wired, tmp_path, module, mode):
    driver, session, calls = wired
    registry = tmp_path / 'unverified.json'
    registry.write_text('{}', encoding='utf-8')
    states = module_states(driver.implemented_modules, set())
    assert states[module] == 'authorized'
    guard_driver_plan(driver, media_plan(module, mode), registry)
    validate_mode_plan(media_plan(module, mode), 'real', states)
    guard_driver_plan(driver, media_plan(module), registry)
    validate_mode_plan(media_plan(module), 'real', states)
    assert calls == []


@pytest.mark.parametrize('module', ['sku_images', 'video'])
@pytest.mark.asyncio
async def test_authorized_media_submit_clicks_once_and_refuses_repeat(wired, module, monkeypatch):
    driver, session, calls = wired
    await driver.open(ITEM)
    if module == 'sku_images':
        driver._sku_expected = [SKU_KEY]
    else:
        driver._video_expected = VIDEO_ID
    async def pending(page, *_args):
        return SimpleNamespace(page=page, edit_url=page.url, verification_token='test-save-token')
    async def proof(page):
        return {'token': 'test-save-token', 'url': page.url, 'clicked': ('submit_click',) in calls}
    async def errors():
        return set()
    class Button:
        async def scroll_into_view_if_needed(self):
            pass
        async def click(self):
            calls.append(('submit_click',))
    monkeypatch.setattr(real, 'pending_result', pending)
    monkeypatch.setattr(real, 'read_save_proof', proof)
    monkeypatch.setattr(driver, '_mandatory_messages', errors)
    driver.page.get_by_role = lambda role, name: Button()
    await driver.submit()
    assert driver._submitted is True
    assert driver.pending is not None
    with pytest.raises(DriverError) as caught:
        await driver.submit()
    assert caught.value.kind == 'unknown'
    assert calls.count(('submit_click',)) == 1


def test_video_gui_summary_uses_video_count_unit():
    summary = ToolboxService._current_summary('video', {'count': 1, 'videos': [VIDEO_ID]})
    assert summary == {'count': 1, 'summary': '现有 1 个视频'}
    text = selfcheck_text({'modules': [{'module': 'video', 'current_summary': {'count': 1}}]})
    assert '现有 1 个视频' in text
    assert '现有 1 张' not in text


@pytest.mark.asyncio
async def test_engine_combined_media_dry_run_verifies_twice_and_never_submits(wired, media, tmp_path):
    driver, session, calls = wired
    task, checks = media
    plan = media_plan('sku_images')
    plan['modules']['video']['enabled'] = True
    with StateStore(tmp_path / 'state.sqlite3') as store:
        engine = Engine(driver, store, prechecker=lambda task: deepcopy(checks),
                        lock_path=tmp_path / 'test.lock', run_dir=tmp_path / 'runs')
        result = await engine.run_batch([task], plan)
        assert result['items'][0]['status'] == 'dry'
        assert store.get_module(ITEM, 'video')['status'] != 'done'
        assert store.get_module(ITEM, 'sku_images')['status'] != 'done'
    names = [row[0] for row in calls]
    assert names.index('video_add') < names.index('sku_replace')
    assert names.count('video_verify') == names.count('sku_verify') == 2
    assert driver.pending is None and driver._submitted is False
    assert all(page.closed for page in session.pages)


@pytest.mark.parametrize('module', ['sku_images', 'video'])
@pytest.mark.asyncio
async def test_engine_stops_failed_replacement_and_closes_owned_pages(wired, media, tmp_path, monkeypatch, module):
    driver, session, calls = wired
    task, checks = media
    if module == 'sku_images':
        async def fail(self, material, keys):
            self.calls.append(('sku_replace_failed',))
            raise DriverError('mismatch', '串色守卫中止', module=module)
        monkeypatch.setattr(SkuStub, 'replace', fail)
    else:
        async def fail(self):
            self.calls.append(('video_add_failed',))
            raise DriverError('mismatch', '回填身份不符', module=module)
        monkeypatch.setattr(VideoStub, 'add', fail)
    with StateStore(tmp_path / 'state.sqlite3') as store:
        engine = Engine(driver, store, prechecker=lambda task: deepcopy(checks),
                        lock_path=tmp_path / 'test.lock', run_dir=tmp_path / 'runs')
        result = await engine.run_batch([task], media_plan(module))
        assert result['items'][0]['status'] == 'failed'
        state = store.get_module(ITEM, module)
        assert state['status'] == 'failed' and state['screenshot_path']
    assert session.pages and all(page.closed for page in session.pages)
    assert any(row[0] == ('sku_replace_failed' if module == 'sku_images' else 'video_add_failed')
               for row in calls)
    assert driver.page is None and driver.pending is None and driver._submitted is False
    assert driver._sku_expected is driver._video_expected is None


@pytest.mark.parametrize('module', ['sku_images', 'video'])
@pytest.mark.asyncio
async def test_service_selfcheck_reads_and_closes_without_preparing_or_mutating(wired, media, module, tmp_path):
    from toolbox.gui.shop_profiles import ShopProfiles
    driver, session, calls = wired
    task, checks = media
    service = ToolboxService.__new__(ToolboxService)
    service._profiles = ShopProfiles(tmp_path / 'service-data')
    service._profiles.ensure_default()
    service.active_shop_id = 'default'
    service.events = queue.Queue()
    service._closing = threading.Event()
    service._loop = asyncio.get_running_loop()
    service._session = session
    service._store = SimpleNamespace(get_module=lambda *_: {"status": "pending"})
    service._engine = SimpleNamespace(driver=driver, prechecker=lambda task: checks,
                                     _stopped=threading.Event())
    service._task = lambda item_id: task
    service._browser_status = lambda text: None
    service._selfcheck_confirmation = None
    current = {'items': [{'item_id': ITEM, 'status': 'runnable'}], 'plan': media_plan(module)}
    pending = asyncio.create_task(service._selfcheck(current))
    for _ in range(30):
        if service._selfcheck_confirmation is not None or pending.done():
            break
        await asyncio.sleep(0)
    assert service._selfcheck_confirmation is not None
    service._selfcheck_confirmation[1].set_result(False)
    assert await pending is False
    names = [row[0] for row in calls]
    assert ('sku_read' if module == 'sku_images' else 'video_read') in names
    assert not set(names) & {'clear_overlays', 'image_preupload', 'sku_replace', 'video_prepare',
                             'video_delete', 'video_add'}
    assert driver._video_prepared is None and driver._preuploaded_keys == {}
    assert all(page.closed for page in session.pages)
    evidence = next(event for event in list(service.events.queue) if event['type'] == 'selfcheck_confirmation')
    assert evidence['evidence']['modules'][0]['current_summary']['count'] == 1


@pytest.mark.asyncio
async def test_sku_dom_timeout_reaches_real_driver_abort_and_engine_closes_without_submit(wired, media, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from toolbox.drivers.sku_adapter import SkuImageAdapter
    from tests.toolbox.test_h1_sku_waits import ClockPage, Node
    driver, session, calls = wired
    task, checks = media
    slow_page = ClockPage()
    slow_page.field.children['编辑规格'] = Node()  # 抽屉永不就绪
    adapter = SkuImageAdapter(slow_page, ITEM)
    adapter._check = AsyncMock()
    async def timeout(self, material, keys):
        await adapter._open_drawer()
    monkeypatch.setattr(SkuStub, 'replace', timeout)
    submitted = AsyncMock(side_effect=AssertionError('超时后绝不能提交'))
    monkeypatch.setattr(driver, 'submit', submitted)
    with StateStore(tmp_path / 'timeout.sqlite3') as store:
        engine = Engine(driver, store, prechecker=lambda task: deepcopy(checks),
                        lock_path=tmp_path / 'timeout.lock', run_dir=tmp_path / 'timeout-runs')
        result = await engine.run_batch([task], media_plan('sku_images', mode='auto'))
        assert result['items'][0]['status'] == 'failed'
        assert store.get_module(ITEM, 'sku_images')['status'] == 'failed'
        assert store.list_run_items(result['run_id'])[0]['error_type'] == 'timeout'
        assert not store.unresolved_submissions()
    submitted.assert_not_awaited()
    assert 9900 <= sum(slow_page.waits) <= 10000
    assert session.pages and all(page.closed for page in session.pages)
    assert driver.page is None and driver._submitted is False
