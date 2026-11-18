"""Browser-free selector tests with request/response and delayed grid fixtures."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest

from toolbox.drivers.image_adapter import image_file_key
from toolbox.drivers.image_search import CARD_SELECTOR, LOADING, exact_image_card
from toolbox.engine.driver import DriverError, MissingPreuploadedError

KEY = 'O1CNtrusted_000.jpg'
NAME = '123_abcdef_sku_01.jpg'
STEM = NAME[:-4]


def node(count=1, **kwargs):
    return SimpleNamespace(count=AsyncMock(return_value=count), **kwargs)


class SearchFixture:
    def __init__(self, mode, name=NAME, key=KEY):
        self.mode, self.name, self.key, self.stem = mode, name, key, name.rsplit('.', 1)[0]
        self.handlers = {}
        self.frame = SimpleNamespace(locator=self.locator)
        self.box = SimpleNamespace(input_value=AsyncMock(return_value=self.stem))
        self.ticks = self.attempts = 0
        self.card = SimpleNamespace(locator=self.child)

    def on(self, event, callback):
        self.handlers[event] = callback

    def remove_listener(self, event, callback):
        assert self.handlers.pop(event) == callback

    def locator(self, selector):
        if selector == LOADING:
            return node(int(self.mode == 'slow' and self.ticks < 3))
        assert selector == CARD_SELECTOR
        return node(int(self.mode in ('hit', 'slow', 'wrong', 'unreadable', 'stale')), nth=lambda _: self.card)

    def child(self, selector):
        if selector == 'img':
            key = 'O1CNwrong_000.jpg' if self.mode == 'wrong' else self.key
            src = 'https://img.alicdn.com/' + key if self.mode != 'unreadable' else None
            return node(get_attribute=AsyncMock(return_value=src))
        return node(inner_text=AsyncMock(return_value='old.jpg' if self.mode == 'stale' else self.stem))

    async def search(self, page, frame, stem, search_box):
        assert page is self and frame is self.frame and search_box is self.box and stem == self.stem
        self.attempts += 1
        if self.mode == 'blank':
            return
        word = 'another_query' if self.mode == 'unbound' else stem
        request = SimpleNamespace(frame=frame, post_data=None, url=(
            'https://fixture.invalid/h5/picturecenter.console.file.query/1.0/?' + urlencode({'word': word})))
        total = int(self.mode in ('hit', 'slow', 'wrong', 'unreadable'))
        response = SimpleNamespace(request=request, ok=True, json=AsyncMock(return_value={
            'ret': ['SUCCESS::OK'], 'data': {'success': True, 'total': total}}))
        request.response = AsyncMock(return_value=response)
        self.handlers['request'](request)
        await self.handlers['requestfinished'](request)

    async def wait(self, _seconds):
        self.ticks += 1

    async def pick(self, *, recent=False, independent=None):
        return await exact_image_card(self, self.frame, self.box, self.name, self.key,
                                      module='sku_images', file_key=image_file_key,
                                      search=self.search, guard=AsyncMock(), wait=self.wait,
                                      recent=lambda name, key: recent, confirm_missing=independent)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['slow', 'hit'])
async def test_stem_hit_waits_for_current_grid(mode):
    fixture = SearchFixture(mode)
    assert await fixture.pick() is fixture.card
    assert fixture.attempts == 1 and not fixture.handlers
    assert fixture.ticks == (3 if mode == 'slow' else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,kind', [('stale', 'timeout'), ('blank', 'timeout'), ('unbound', 'timeout'),
                                       ('wrong', 'mismatch'), ('unreadable', 'mismatch')])
async def test_unconfirmed_or_wrong_key_never_reuploads(mode, kind):
    fixture, independent = SearchFixture(mode), AsyncMock(return_value=True)
    with pytest.raises(DriverError) as exc:
        await fixture.pick(independent=independent)
    assert exc.value.kind == kind and not fixture.handlers
    independent.assert_not_awaited()
    assert fixture.attempts == (2 if kind == 'timeout' else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('recent,confirmed', [(False, True), (False, False), (True, True)])
async def test_only_historical_receipt_with_independent_absence_can_recover(recent, confirmed):
    fixture, independent = SearchFixture('empty'), AsyncMock(return_value=confirmed)
    recover = not recent and confirmed
    with pytest.raises(MissingPreuploadedError if recover else DriverError) as exc:
        await fixture.pick(recent=recent, independent=independent)
    assert fixture.attempts == 2 and not fixture.handlers
    if recent:
        independent.assert_not_awaited()
    else:
        independent.assert_awaited_once_with(NAME, KEY)
    if not recover:
        assert exc.value.kind == 'timeout'


def _mtop_jsonp_pair(frame, stem, page_num, files, *, callback='mtopjsonp8',
                     ret=('SUCCESS::调用成功',), extra_query=None):
    import json

    query = {'api': 'mtop.taobao.picturecenter.console.file.query', 'callback': callback,
             'data': json.dumps({'page': page_num, 'key': stem, 'type': 1}, separators=(',', ':'))}
    if extra_query:
        query.update(extra_query)
    request = SimpleNamespace(
        frame=frame,
        post_data=None,
        url='https://h5api.m.taobao.com/h5/mtop.taobao.picturecenter.console.file.query/1.0/?' + urlencode(query),
    )
    payload = {
        'api': 'mtop.taobao.picturecenter.console.file.query',
        'data': {'catModule': [], 'catNum': 0, 'fileModule': files, 'page': page_num, 'type': 1},
        'ret': list(ret),
        'v': '1.0',
    }
    response = SimpleNamespace(
        request=request,
        ok=True,
        text=AsyncMock(return_value='{}({});'.format(callback, json.dumps(payload, ensure_ascii=False))),
    )
    request.response = AsyncMock(return_value=response)
    return request, response


@pytest.mark.asyncio
async def test_mtop_jsonp_single_page_non_empty_and_empty_with_recovery():
    from toolbox.drivers.image_search import QueryEvidence

    frame = SimpleNamespace(name='home')
    req_hit, _ = _mtop_jsonp_pair(frame, STEM, 1, [{'name': STEM, 'pictureId': 1}, {'name': STEM + '_x', 'pictureId': 2}])
    ev_hit = QueryEvidence(SimpleNamespace(), frame, STEM)
    ev_hit.request(req_hit)
    await ev_hit.finished(req_hit)
    assert await ev_hit.total() == 2

    req_empty, _ = _mtop_jsonp_pair(frame, STEM, 1, [], extra_query={'key': 'ignored_top_param'})
    ev_empty = QueryEvidence(SimpleNamespace(), frame, STEM)
    ev_empty.request(req_empty)
    await ev_empty.finished(req_empty)
    assert await ev_empty.total() == 0

    req_top_key_only, _ = _mtop_jsonp_pair(frame, 'other_stem', 1, [], extra_query={'key': STEM})
    ev_ignored = QueryEvidence(SimpleNamespace(), frame, STEM)
    ev_ignored.request(req_top_key_only)
    assert not ev_ignored.requests and await ev_ignored.total() is None

    class MtopEmptyFixture(SearchFixture):
        async def search(self, page, fr, stem, search_box):
            assert page is self and fr is self.frame and search_box is self.box and stem == self.stem
            self.attempts += 1
            req, _ = _mtop_jsonp_pair(fr, stem, 1, [])
            self.handlers['request'](req)
            await self.handlers['requestfinished'](req)

    fixture = MtopEmptyFixture('empty')
    independent = AsyncMock(return_value=True)
    with pytest.raises(MissingPreuploadedError):
        await fixture.pick(recent=False, independent=independent)
    assert fixture.attempts == 2
    independent.assert_awaited_once_with(NAME, KEY)


@pytest.mark.asyncio
async def test_mtop_jsonp_dual_page_and_error_guards():
    from toolbox.drivers.image_search import QueryEvidence

    frame = SimpleNamespace(name='sucai')

    # In-flight page=2 (2 requests, 1 response) -> None
    p1_req, _ = _mtop_jsonp_pair(frame, STEM, 1, [{'id': 1}, {'id': 2}, {'id': 3}])
    p2_req, _ = _mtop_jsonp_pair(frame, STEM, 2, [])
    ev_inflight = QueryEvidence(SimpleNamespace(), frame, STEM)
    ev_inflight.request(p1_req)
    ev_inflight.request(p2_req)
    await ev_inflight.finished(p1_req)
    assert await ev_inflight.total() is None

    # Completed page=1 (3 items) + page=2 (0 items) -> 3
    await ev_inflight.finished(p2_req)
    assert await ev_inflight.total() == 3

    # Completed page=1 (0 items) + page=2 (0 items) -> 0
    e1_req, _ = _mtop_jsonp_pair(frame, STEM, 1, [])
    e2_req, _ = _mtop_jsonp_pair(frame, STEM, 2, [])
    ev_empty = QueryEvidence(SimpleNamespace(), frame, STEM)
    ev_empty.request(e1_req)
    ev_empty.request(e2_req)
    await ev_empty.finished(e1_req)
    await ev_empty.finished(e2_req)
    assert await ev_empty.total() == 0

    # Stray page=2-only (missing page=1) -> None
    ev_page2_only = QueryEvidence(SimpleNamespace(), frame, STEM)
    ev_page2_only.request(e2_req)
    await ev_page2_only.finished(e2_req)
    assert await ev_page2_only.total() is None

    # Baxia / error ret -> None
    bad_ret_req, _ = _mtop_jsonp_pair(frame, STEM, 1, [], ret=('FAIL_SYS_USER_VALIDATE::哎哟喂',))
    ev_bad_ret = QueryEvidence(SimpleNamespace(), frame, STEM)
    ev_bad_ret.request(bad_ret_req)
    await ev_bad_ret.finished(bad_ret_req)
    assert await ev_bad_ret.total() is None

    # Non-list fileModule -> None
    bad_fm_req, _ = _mtop_jsonp_pair(frame, STEM, 1, {})
    ev_bad_fm = QueryEvidence(SimpleNamespace(), frame, STEM)
    ev_bad_fm.request(bad_fm_req)
    await ev_bad_fm.finished(bad_fm_req)
    assert await ev_bad_fm.total() is None
