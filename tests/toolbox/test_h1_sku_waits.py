"""SKU DOM 多拍就绪、有界超时和调用方关页中止；不连接浏览器。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from toolbox.drivers import sku_adapter as sku
from toolbox.engine.driver import DriverError
from tests.toolbox.test_sku_adapter import Frame, SELECTOR, ITEM, NEW_WHITE, rows
from tests.toolbox.test_pack_e_sku_generalize import MemoryPage, Node


class ClockPage(MemoryPage):
    def __init__(self):
        super().__init__(rows(), True)
        self.ticks, self.waits, self.jobs = 0, [], []
        self.field.children['编辑规格'] = Node(lambda: self.later(lambda: setattr(self, 'drawer_open', True)))
        self.drawer.children['取消'] = Node(lambda: self.later(lambda: setattr(self, 'prompt_open', True)))
        self.prompt.children['确定'] = Node(lambda: self.later(self.cancel))

    def later(self, action):
        self.jobs.append((self.ticks + 3, action))

    async def wait_for_timeout(self, ms):
        assert 0 < ms <= 200
        self.waits.append(ms)
        self.ticks += 1
        for due, action in list(self.jobs):
            if due <= self.ticks:
                self.jobs.remove((due, action))
                action()


@pytest.mark.asyncio
async def test_drawer_open_and_cancel_wait_for_multiple_dom_beats():
    page = ClockPage()
    adapter = sku.SkuImageAdapter(page, ITEM)
    adapter._check = AsyncMock()
    await adapter._open_drawer()
    assert page.drawer_open and page.ticks == 3
    await adapter._cancel_drawer()
    assert adapter.drawer is None and not page.drawer_open and not page.prompt_open
    assert page.ticks == 9
    assert adapter._check.await_count >= 12


@pytest.mark.asyncio
async def test_new_selector_checks_immediately_then_polls_until_matching_fresh_frame():
    old, fresh = Frame(SELECTOR), Frame(SELECTOR)
    page = SimpleNamespace(frames=[old], waits=[])
    async def wait(ms):
        page.waits.append(ms)
        if len(page.waits) == 4:
            page.frames.append(fresh)
    page.wait_for_timeout = wait
    adapter = sku.SkuImageAdapter(page, ITEM)
    adapter._check = AsyncMock()
    assert await adapter._new_selector((old,)) is fresh
    assert page.waits == [200] * 4
    page.waits.clear()
    assert await adapter._new_selector((old,)) is fresh
    assert page.waits == []


@pytest.mark.parametrize('batch', [False, True])
@pytest.mark.asyncio
async def test_pick_image_waits_until_single_confirm_or_focused_batch_row_ready(monkeypatch, batch):
    page = SimpleNamespace(ticks=0, waits=[])
    async def wait(ms):
        page.ticks += 1
        page.waits.append(ms)
    page.wait_for_timeout = wait
    key = NEW_WHITE
    title = Node(value='expected.jpg')
    title.inner_text = AsyncMock(return_value='expected.jpg')
    image = Node(value='//img.alicdn.com/' + key)
    card = Node()
    card.children = {'[class*="tip_title"]': title, 'img': image}
    cards = Node()
    cards.nth = lambda index: card
    box = Node()
    box.input_value = AsyncMock(return_value='expected')
    empty = Node(count=lambda: 0)
    frame = SimpleNamespace(url=SELECTOR.replace('false', 'true') if batch else SELECTOR,
                            locator=lambda selector: (box if selector.startswith('input') else
                                                      empty if '[aria-busy=' in selector else cards))
    confirm = Node(count=lambda: int(page.ticks >= 3))
    frame.get_by_role = lambda *args, **kwargs: confirm
    dialog = Node()
    dialog.children['.sku-item.focused .sku-text'] = Node(value='白色')
    page.locator = lambda selector: dialog
    adapter = sku.SkuImageAdapter(page, ITEM)
    adapter._check = AsyncMock()
    async def batch_rows(dialog):
        return {'白色': {'key': key if page.ticks >= 3 else None}}
    adapter._batch_rows = batch_rows
    monkeypatch.setattr(sku, 'selector_search', AsyncMock())
    await adapter._pick_image(frame, {'name': 'expected.jpg', 'key': key})
    assert page.waits == [200] * 3
    assert adapter._check.await_count >= 4


@pytest.mark.asyncio
async def test_wait_until_supports_sync_predicate_and_guard_interrupts_without_retry():
    page = SimpleNamespace(wait_for_timeout=AsyncMock())
    adapter = sku.SkuImageAdapter(page, ITEM)
    adapter._check = AsyncMock()
    assert await adapter._wait_until(lambda: 'ready') == 'ready'
    page.wait_for_timeout.assert_not_awaited()
    adapter._check.side_effect = DriverError('captcha', '人工介入')
    with pytest.raises(DriverError) as caught:
        await adapter._wait_until(lambda: True)
    assert caught.value.kind == 'captcha'
    page.wait_for_timeout.assert_not_awaited()


@pytest.mark.asyncio
async def test_drawer_timeout_fails_within_budget_without_confirming():
    page = ClockPage()
    page.field.children['编辑规格'] = Node()  # 点击后永不出现抽屉
    adapter = sku.SkuImageAdapter(page, ITEM)
    adapter._check = AsyncMock()
    with pytest.raises(DriverError) as caught:
        await adapter._open_drawer()
    assert caught.value.kind == 'timeout'
    assert 9900 <= sum(page.waits) <= 10000
    assert not page.drawer_open and not page.prompt_open


@pytest.mark.asyncio
async def test_cancel_timeout_preserves_drawer_for_caller_abort_without_unscoped_confirm():
    page = ClockPage()
    page.drawer_open = True
    page.drawer.children['取消'] = Node()  # 永不出现退出提示
    adapter = sku.SkuImageAdapter(page, ITEM)
    adapter.drawer = page.drawer
    adapter._check = AsyncMock()
    with pytest.raises(DriverError) as caught:
        await adapter._cancel_drawer()
    assert caught.value.kind == 'timeout'
    assert adapter.drawer is page.drawer and page.drawer_open
    assert not page.prompt_open


@pytest.mark.parametrize('empty', [False, True])
@pytest.mark.asyncio
async def test_replace_waits_for_delayed_inner_batch_and_outer_drawer_application(tmp_path, monkeypatch, empty):
    from copy import deepcopy
    from tests.toolbox.test_pack_e_sku_generalize import model
    from tests.toolbox.test_sku_adapter import material, NEW_BLACK
    page = ClockPage()
    source = model('p-1627208', empty)
    page.model = deepcopy(source)
    page.keys = {c: row['key'] for c, row in sku.model_colors(source, visible_names={'黑色', '白色'}).items()}
    page.pending = dict(page.keys)
    page.frame.children['确定（1）'] = Node(lambda: page.later(page.confirm_selection))
    page.dialog.children['确定'] = Node(lambda: page.later(page.confirm_batch))
    page.drawer.children['确认创建'] = Node(lambda: page.later(page.confirm_drawer))
    page.ready_after = 0
    async def ready():
        return page.ticks >= page.ready_after
    page.frame.children['确定（1）'].is_enabled = ready
    page.dialog.children['确定'].is_enabled = ready
    adapter = sku.SkuImageAdapter(page, ITEM)
    adapter._check = AsyncMock()
    adapter._inputs = AsyncMock(return_value=['protected-input'])
    adapter._other_media = AsyncMock(return_value={'protected': True})
    async def current(page, field):
        return deepcopy(page.model)
    monkeypatch.setattr(sku, 'read_current_field', current)
    async def visible(scope):
        if scope is page:
            return {}
        def open_empty():
            page.dialog_open = True
            page.pending = dict(page.keys)
        return {color: dict(key=key, url='//img.alicdn.com/' + key if key else None,
                            image=Node(), empty=Node(open_empty)) for color, key in page.keys.items()}
    adapter._visible_rows = visible
    adapter._new_selector = AsyncMock(return_value=page.frame)
    async def pick(frame, expected):
        color = next(c for c, v in adapter._mapping.items() if v == expected)
        page.selection = (color, expected['key'])
        page.ready_after = page.ticks + 3
        if page.dialog_open:
            page.pending[color] = expected['key']
    adapter._pick_image = pick
    async def batch(dialog):
        def focus(color):
            page.dialog.children['.sku-item.focused .sku-text'].value = color
        return {c: dict(key=k, row=Node(lambda c=c: focus(c))) for c, k in page.pending.items()}
    adapter._batch_rows = batch
    menu = Node()
    menu.children['替换'] = Node()
    monkeypatch.setattr(sku, 'require_anchored_menu', AsyncMock(return_value=menu))
    monkeypatch.setattr(sku, 'validate_anchored_menu', AsyncMock(return_value=menu))
    assert await adapter.replace(material(tmp_path), [NEW_WHITE, NEW_BLACK])
    assert page.ticks >= 18
    assert not page.drawer_open and not page.dialog_open
    assert page.keys == {'黑色': NEW_BLACK, '白色': NEW_WHITE}
    assert [row['skuStock'] for row in page.model] == [1000] * 4
