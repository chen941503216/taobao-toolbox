"""视频替换的身份链、来源台账和中止边界；不访问店铺。"""
import json
import asyncio
import subprocess
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from playwright._impl._driver import compute_driver_executable

from toolbox.drivers import video_adapter as adapter
from toolbox.drivers.video_adapter import VideoAdapter, video_id, video_model, pick_identity_card, publish_identity
from toolbox.drivers.video_material import prepare_video_material, video_upload_record
from toolbox.engine.driver import DriverError
from tests.toolbox.test_video_material import material_at


CID = '1835728379703134'


def test_model_supports_current_nested_id_and_rejects_cover_identity():
    old = [{'videoId': 123, 'videoInfo': {'videoId': 123}, 'videoType': '宝贝讲解'}]
    new = [{'videoInfo': {'videoId': int(CID)}, 'videoType': '宝贝讲解'}]
    assert video_model(old) == (['123'], ['宝贝讲解'])
    assert video_model(new) == ([CID], ['宝贝讲解'])
    assert video_model([]) == ([], [])
    for bad in [None, {}, [{'videoInfo': {'coverUrl': 'https://img/a.jpg'}}],
                [{'videoId': 1, 'videoInfo': {'videoId': 2}}],
                [{'videoId': 1}, {'videoId': 1}], [{'videoId': None, 'videoInfo': {'videoId': 2}}]]:
        with pytest.raises(DriverError):
            video_model(bad)


@pytest.mark.parametrize('bad', [True, False, None, '', '0', ' 1', '1 ', 0, -1, 1.5, '1.5', 'https://x/123.mp4', 'cover.jpg'])
def test_video_id_requires_platform_numeric_identity(bad):
    with pytest.raises(DriverError):
        video_id(bad)


def test_publish_requires_structured_success_and_identity():
    assert publish_identity({'ret': ['SUCCESS::调用成功'], 'data': {'contentId': int(CID)}}) == CID
    for bad in [None, {}, {'ret': ['FAIL::NOT_SUCCESS'], 'data': {'contentId': 1}},
                {'ret': ['SUCCESS', 'ERROR'], 'data': {'contentId': 1}},
                {'ret': ['SUCCESS'], 'data': {}}, {'ret': 'SUCCESS', 'data': {'contentId': 1}}]:
        with pytest.raises(DriverError):
            publish_identity(bad)


def cards(name='1234567890123_123456.mp4'):
    return [{'index': n, 'title': name[:20], 'contentId': CID, 'currentTreeResolved': True} for n in range(2)]


def test_duplicate_dom_cards_require_same_current_id_not_only_title():
    name = '1234567890123_123456.mp4'
    rows = cards(name)
    assert pick_identity_card(rows, name, CID) == rows[0]
    for key, value in [('contentId', '999'), ('contentId', None), ('title', 'another'), ('currentTreeResolved', False)]:
        wrong = deepcopy(rows)
        wrong[1][key] = value
        with pytest.raises(DriverError):
            pick_identity_card(wrong, name, CID)
    with pytest.raises(DriverError, match='不重复上传'):
        pick_identity_card([], name, CID)


class Page:
    url = 'https://item.upload.taobao.com/sell/v2/publish.htm?itemId=1234567890123'

    def __init__(self):
        self.frames = []
        self.evaluate = AsyncMock(return_value={'unchanged': True})
        self.wait_for_timeout = AsyncMock()

    def locator(self, value):
        locator = AsyncMock()
        locator.count.return_value = 0
        return locator


def prepared_adapter(tmp_path, monkeypatch):
    task, material = material_at(tmp_path)
    prepared = prepare_video_material(task, material)
    page = Page()
    driver = VideoAdapter(page, task.item_id, guard=AsyncMock(), output_dir=tmp_path / 'uploads',
                          ledger_path=tmp_path / 'ledger.jsonl')
    monkeypatch.setattr(adapter.page_ops, '_nap', AsyncMock())
    driver.prepare(prepared)
    return driver, prepared


def receipt(prepared):
    return video_upload_record(prepared, {'ok': True, 'contentId': CID})


def test_resume_only_bound_upload_response_with_unchanged_source(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    record = receipt(prepared)
    driver._append_record(record)
    driver.prepare(prepared)
    assert driver.receipt == record
    prepared['source'].write_bytes(prepared['source'].read_bytes() + b'changed')
    with pytest.raises(DriverError):
        driver.prepare(prepared)


@pytest.mark.parametrize('key,value', [('via', 'search'), ('md5', '0' * 32), ('fingerprint', '0' * 64),
                                     ('item_id', '9876543210123'), ('size', 1), ('contentId', None),
                                     ('type', 'image'), ('status', 'unknown')])
def test_resume_rejects_unbound_or_search_only_records(tmp_path, monkeypatch, key, value):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    record = receipt(prepared)
    record[key] = value
    driver._append_record(record)
    with pytest.raises(DriverError):
        driver.prepare(prepared)


def test_pending_or_conflicting_uploads_do_not_retry(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    record = receipt(prepared)
    pending = {key: record[key] for key in ('item_id', 'name', 'fingerprint', 'md5', 'size', 'type')}
    pending['status'] = 'uploading'
    driver._append_record(pending)
    with pytest.raises(DriverError, match='结果不明'):
        driver.prepare(prepared)
    driver._append_record(record)
    driver.prepare(prepared)
    assert driver.receipt['contentId'] == CID
    driver._append_record(dict(record, contentId='999'))
    with pytest.raises(DriverError, match='多个上传'):
        driver.prepare(prepared)


def test_corrupt_ledger_and_legacy_scripts_path_fail_closed(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    driver.ledger_path.write_text('{broken', encoding='utf-8')
    with pytest.raises(DriverError, match='台账损坏'):
        driver.prepare(prepared)
    with pytest.raises(DriverError, match='scripts'):
        VideoAdapter(Page(), driver.item_id, ledger_path=adapter.Path(__file__).resolve().parents[2] / 'scripts' / 'video.jsonl')


@pytest.mark.asyncio
async def test_read_uses_current_model_and_crosschecks_dom(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    root = AsyncMock()
    root.count.return_value = 1
    driver.page.locator = lambda value: root
    monkeypatch.setattr(adapter, 'read_current_field', AsyncMock(return_value=[{'videoInfo': {'videoId': int(CID)}, 'videoType': '宝贝讲解'}]))
    monkeypatch.setattr(adapter.page_ops, 'block_state', AsyncMock(return_value={'slots': 5, 'filled': 1}))
    result = await driver.read()
    assert result['videos'] == [CID]
    assert result['types'] == ['宝贝讲解']
    adapter.page_ops.block_state.return_value['filled'] = 0
    with pytest.raises(DriverError, match='数量不符'):
        await driver.read()


@pytest.mark.asyncio
async def test_delete_requires_material_and_supported_baseline_before_click(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    driver.prepared = None
    driver.read = AsyncMock()
    with pytest.raises(DriverError, match='先绑定'):
        await driver.delete()
    driver.read.assert_not_called()
    for current in [{'videos': ['1', '2'], 'types': ['宝贝讲解', '宝贝讲解'], 'slots': 5},
                    {'videos': ['1'], 'types': ['未知类型'], 'slots': 5},
                    {'videos': [], 'types': [], 'slots': 0}]:
        driver.prepare(prepared)
        driver.read.return_value = current
        with pytest.raises(DriverError) as caught:
            await driver.delete()
        assert caught.value.kind == 'no_entry'


@pytest.mark.asyncio
async def test_delete_empty_video_does_not_open_menu(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    driver.read = AsyncMock(return_value={'videos': [], 'types': [], 'slots': 5})
    menu = AsyncMock()
    monkeypatch.setattr(adapter, 'require_anchored_menu', menu)
    await driver.delete()
    menu.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', [False, True])
async def test_delete_rechecks_menu_after_preparation_before_click(tmp_path, monkeypatch, changed):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    before = {'videos': ['123'], 'types': ['宝贝讲解'], 'slots': 5}
    driver.read = AsyncMock(side_effect=[before, before, before, {'videos': [], 'types': [], 'slots': 5}])
    target, action = AsyncMock(), AsyncMock()
    target.count.return_value = action.count.return_value = 1
    menu = type('Menu', (), {'get_by_role': lambda self, *args, **kwargs: action})()
    empty = AsyncMock()
    empty.count.return_value = 0
    driver.page.locator = lambda value: empty if value == '#sell-field-sku' else target
    first = AsyncMock(return_value=menu)
    final = AsyncMock(return_value=menu)
    if changed:
        final.side_effect = DriverError('mismatch', 'menu moved to another slot')
    monkeypatch.setattr(adapter, 'require_anchored_menu', first)
    monkeypatch.setattr(adapter, 'validate_anchored_menu', final)
    if changed:
        with pytest.raises(DriverError, match='menu moved'):
            await driver.delete()
        action.click.assert_not_called()
    else:
        await driver.delete()
        action.click.assert_awaited_once()
    first.assert_awaited_once()
    final.assert_awaited_once_with(driver.page, target, adapter.VIDEO_MENU)


@pytest.mark.asyncio
async def test_target_and_risk_errors_stop_without_becoming_success(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    driver.page.url = driver.page.url.replace(driver.item_id, '9999999999999')
    with pytest.raises(DriverError) as caught:
        await driver._guard()
    assert caught.value.kind == 'target_mismatch'
    driver.page.url = Page.url
    driver.guard_callback.side_effect = DriverError('captcha', 'stop')
    with pytest.raises(DriverError) as caught:
        await driver._guard()
    assert caught.value.kind == 'captcha'


@pytest.mark.asyncio
async def test_add_reuses_receipt_searches_stem_and_never_uploads_again(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    driver._append_record(receipt(prepared))
    driver.read = AsyncMock(return_value={'videos': []})
    selector = type('Selector', (), {'url': 'https://sucai.wangpu.taobao.com/videoSelector.htm'})()
    driver._open_selector = AsyncMock(return_value=selector)
    driver._assert_selector = AsyncMock()
    driver._upload = AsyncMock(side_effect=AssertionError('must not reupload'))
    search = AsyncMock()
    driver._search_selector = search
    driver._choose = AsyncMock()
    got = await driver.add()
    assert got['contentId'] == CID
    search.assert_awaited_once_with(selector, selector.url, prepared['name'].rsplit('.', 1)[0])
    driver._choose.assert_awaited_once_with(selector, selector.url, CID)
    driver._upload.assert_not_called()


@pytest.mark.asyncio
async def test_add_stops_if_existing_video_or_other_fields_changed(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    driver.read = AsyncMock(return_value={'videos': ['123']})
    driver._open_selector = AsyncMock()
    with pytest.raises(DriverError, match='未清空'):
        await driver.add()
    driver._open_selector.assert_not_called()
    driver.other_baseline = {'unchanged': False}
    with pytest.raises(DriverError, match='其他图片或表单'):
        await driver._check_others()


@pytest.mark.asyncio
async def test_verify_readback_requires_id_and_kind(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    driver.read = AsyncMock(return_value={'videos': [CID], 'types': ['宝贝讲解']})
    assert await driver.verify(CID, '宝贝讲解')
    driver.read.return_value['videos'] = ['1']
    with pytest.raises(DriverError):
        await driver.verify(CID, '宝贝讲解')
    driver.read.return_value = {'videos': [CID], 'types': ['other']}
    with pytest.raises(DriverError):
        await driver.verify(CID, '宝贝讲解')


def test_selector_identity_reads_current_fiber_not_stale_dom_pointer():
    node = compute_driver_executable()[0]
    script = r'''
const card={offsetParent:{},querySelector:()=>({textContent:'title'})};
const currentCard={stateNode:card,key:'1835728379703134'};
const currentRoot={child:currentCard};
const staleRoot={stateNode:{current:currentRoot}};
card.__reactFiber$test={key:'old',return:staleRoot};
global.document={querySelectorAll:()=>[card]};
global.getComputedStyle=()=>({visibility:'visible'});
const result=(FUNCTION)();
process.stdout.write(JSON.stringify(result));
'''.replace('FUNCTION', adapter.CURRENT_CARDS_JS)
    result = subprocess.run([node, '-e', script], text=True, capture_output=True, check=True)
    assert json.loads(result.stdout) == [{'index': 0, 'title': 'title', 'contentId': CID, 'currentTreeResolved': True}]


class UploadPage(Page):
    def __init__(self):
        super().__init__()
        self.handlers = []
        self.emitted = []

    def on(self, event, handler):
        assert event == 'response'
        self.handlers.append(handler)

    def remove_listener(self, event, handler):
        self.handlers.remove(handler)


class UploadFrame:
    url = 'https://sucai.wangpu.taobao.com/videoSelector.htm'

    def __init__(self, page, body, foreign_frame=False):
        self.page = page
        self.body = body
        self.foreign_frame = foreign_frame
        self.input = self
        self.first = self
        self.uploads = []

    def is_detached(self):
        return False

    async def frame_element(self):
        return self

    async def is_visible(self):
        return True

    def locator(self, value):
        assert value == 'input[type=file]'
        return self

    def get_by_role(self, *args, **kwargs):
        return self

    async def count(self):
        return 0  # 上传完成页没有额外按钮也允许旧函数返回

    async def set_input_files(self, path):
        self.uploads.append(path)
        response = type('Response', (), {})()
        response.url = 'https://h5api.m.taobao.com/h5/' + adapter.page_ops.PUBLISH_API + '/1.0/'
        response.request = type('Request', (), {'frame': object() if self.foreign_frame else self})()
        response.json = AsyncMock(return_value=self.body)
        response.text = AsyncMock(return_value=json.dumps(self.body))
        for handler in tuple(self.page.handlers):
            handler(response)
        await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['success', 'foreign_frame', 'not_success', 'missing_id', 'risk'])
async def test_real_legacy_upload_is_bound_to_frame_and_explicit_success(tmp_path, monkeypatch, mode):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    driver.page = UploadPage()
    body = {'ret': ['SUCCESS::调用成功'], 'data': {'contentId': CID}}
    if mode == 'not_success':
        body['ret'] = ['FAIL::NOT_SUCCESS']
    if mode == 'missing_id':
        body['data'] = {}
    frame = UploadFrame(driver.page, body, foreign_frame=mode == 'foreign_frame')
    driver.page.frames = [frame]
    monkeypatch.setattr(adapter.page_ops, '_sleep', AsyncMock())
    risk = AsyncMock()
    if mode == 'risk':
        risk.side_effect = DriverError('captcha', 'risk appeared')
    monkeypatch.setattr(adapter.page_ops, '_risk_stop', risk)
    if mode == 'success':
        record = await driver._upload(frame, frame.url)
        assert record['contentId'] == CID and record['via'] == 'upload_response'
        assert len(frame.uploads) == 1
        assert adapter.Path(frame.uploads[0]).read_bytes() == prepared['source'].read_bytes()
        assert driver._load_receipt()['contentId'] == CID
    else:
        with pytest.raises(DriverError) as caught:
            await driver._upload(frame, frame.url)
        if mode == 'risk':
            assert caught.value.kind == 'captcha'
        records = [json.loads(line) for line in driver.ledger_path.read_text().splitlines()]
        assert [row['status'] for row in records] == ['uploading']
        with pytest.raises(DriverError, match='结果不明'):
            driver.prepare(prepared)
    assert driver.page.handlers == []


@pytest.mark.asyncio
async def test_current_selector_identity_rejects_detached_hidden_and_changed_frame(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    frame = UploadFrame(driver.page, {})
    driver.page.frames = [frame]
    await driver._assert_selector(frame, frame.url)
    with pytest.raises(DriverError, match='身份已变化'):
        await driver._assert_selector(frame, frame.url + '?old')
    frame.is_visible = AsyncMock(return_value=False)
    with pytest.raises(DriverError, match='唯一当前'):
        await driver._assert_selector(frame, frame.url)
    frame.is_visible.return_value = True
    frame.is_detached = lambda: True
    with pytest.raises(DriverError, match='身份已变化'):
        await driver._assert_selector(frame, frame.url)


def test_confirmation_state_rejects_multiple_visible_and_wrong_count():
    ready = {'index': 3, 'text': '确认上传(1)', 'n': 1, 'disabled': False, 'loading': False}
    assert adapter.confirmation_state([ready]) == ready
    assert adapter.confirmation_state([]) is None
    for rows in [[ready, ready], [dict(ready, n=2, text='确认上传(2)')],
                 [dict(ready, n=1, text='确认上传(01)')], [dict(ready, n=None)]]:
        with pytest.raises(DriverError):
            adapter.confirmation_state(rows)


@pytest.mark.asyncio
async def test_wait_confirmation_loading_preserves_guard_and_has_bound(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    rows = cards(prepared['name'])
    loading = {'index': 2, 'text': '确认上传(1)', 'n': 1, 'disabled': False, 'loading': True}
    selector = type('Selector', (), {})()
    selector.evaluate = AsyncMock(side_effect=lambda code: rows if code == adapter.CURRENT_CARDS_JS else [loading])
    driver._assert_selector = AsyncMock()
    with pytest.raises(DriverError, match='15秒'):
        await driver._wait_confirm_ready(selector, 'url', CID)
    assert driver._assert_selector.await_count == 31
    assert driver.page.wait_for_timeout.await_count == 30
    assert sum(call.args[0] for call in driver.page.wait_for_timeout.await_args_list) == 15000


@pytest.mark.asyncio
async def test_video_side_effect_guard_checks_hidden_sku_identity(tmp_path, monkeypatch):
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    driver.other_baseline = {'unchanged': True}
    driver.other_sku_baseline = [{'skuId': 1, 'skuStock': 1000}]
    root = AsyncMock()
    root.count.return_value = 1
    driver.page.locator = lambda value: root
    reader = AsyncMock(return_value=[{'skuId': 2, 'skuStock': 1000}])
    monkeypatch.setattr(adapter, 'read_current_field', reader)
    with pytest.raises(DriverError, match='SKU 身份'):
        await driver._check_others()
    reader.return_value = driver.other_sku_baseline
    await driver._check_others()
    root.count.return_value = 2
    with pytest.raises(DriverError, match='SKU 字段不唯一'):
        await driver._check_others()


@pytest.mark.asyncio
@pytest.mark.parametrize('stuck', [False, True])
async def test_choose_waits_for_initial_loading_before_clicking_card(tmp_path, monkeypatch, stuck):
    from types import SimpleNamespace
    driver, prepared = prepared_adapter(tmp_path, monkeypatch)
    rows = cards(prepared['name'])
    button = AsyncMock()
    target = AsyncMock()
    target.bounding_box.return_value = {'width': 100, 'height': 100}
    selector = SimpleNamespace(url='url')
    selector.is_detached = lambda: button.click.await_count > 0
    selector.locator = lambda css: SimpleNamespace(nth=lambda index: target if css == adapter.VIDEO_CARD else button)
    states = []
    async def evaluate(code):
        if code == adapter.CURRENT_CARDS_JS:
            return rows
        loading = stuck or len(states) < 3
        n = int(target.click.await_count > 0)
        states.append(loading)
        return [{'index': 0, 'text': '确认上传({})'.format(n), 'n': n,
                 'loading': loading, 'disabled': False}]
    selector.evaluate = evaluate
    driver._assert_selector = AsyncMock()
    driver._guard = AsyncMock()
    driver.verify = AsyncMock()
    if stuck:
        with pytest.raises(DriverError, match='5秒'):
            await driver._choose(selector, selector.url, CID)
        assert sum(call.args[0] for call in driver.page.wait_for_timeout.await_args_list) == 5000
        target.click.assert_not_awaited()
        button.click.assert_not_awaited()
        assert driver._assert_selector.await_count == 10
    else:
        await driver._choose(selector, selector.url, CID)
        assert states[:4] == [True, True, True, False]
        assert [call.args[0] for call in driver.page.wait_for_timeout.await_args_list[:3]] == [500] * 3
        target.click.assert_awaited_once()
        button.click.assert_awaited_once()
        driver.verify.assert_awaited_once_with(CID, '宝贝讲解')


async def test_native_opener_rechecks_target_after_hover_before_click(tmp_path, monkeypatch):
    driver, _ = prepared_adapter(tmp_path, monkeypatch)
    driver.page.evaluate.return_value = {'x': 10, 'y': 20}
    driver.page.mouse = AsyncMock()
    async def drift(lo, hi):
        assert (lo, hi) == (0.8, 1.5)
        driver.page.url = driver.page.url.replace(driver.item_id, '9999999999')
    monkeypatch.setattr(adapter.page_ops, '_nap', drift)
    monkeypatch.setattr(adapter.page_ops, '_sleep', AsyncMock())
    with pytest.raises(DriverError) as error:
        await driver._open_selector()
    assert error.value.kind == 'target_mismatch'
    driver.page.mouse.move.assert_awaited_once_with(10, 20, steps=8)
    driver.page.mouse.click.assert_not_awaited()


async def test_native_search_keeps_input_pacing_and_frame_identity(tmp_path, monkeypatch):
    from types import SimpleNamespace
    driver, _ = prepared_adapter(tmp_path, monkeypatch)
    box = AsyncMock()
    frame = SimpleNamespace(url='frame-url', locator=lambda css: SimpleNamespace(first=box),
                            evaluate=AsyncMock(return_value=[]))
    driver.page.keyboard = AsyncMock()
    driver._assert_selector = AsyncMock()
    risk = AsyncMock()
    monkeypatch.setattr(adapter.page_ops, '_risk_stop', risk)
    await driver._search_selector(frame, frame.url, 'wanted')
    assert 70 <= driver.page.keyboard.type.await_args.kwargs['delay'] <= 130
    assert [call.args for call in adapter.page_ops._nap.await_args_list] == [(1, 2.5), (0.3, 0.8), (3.5, 5)]
    assert [call.args for call in driver.page.keyboard.press.await_args_list] == [
        ('ControlOrMeta+a',), ('Backspace',), ('Enter',)]
    assert risk.await_count == 2
    assert driver._assert_selector.await_count == 8
    assert all(call.args == (frame, frame.url) for call in driver._assert_selector.await_args_list)
