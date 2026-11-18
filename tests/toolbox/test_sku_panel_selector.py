"""新主图选择器按流程限定，不让上身图或旧选择器进入新分支。"""
from types import SimpleNamespace
import pytest
from toolbox.drivers import sku_adapter as sku
from toolbox.engine.driver import DriverError
from .test_sku_adapter import Frame, ITEM
from unittest.mock import AsyncMock

PANEL_URL='https://market.m.taobao.com/app/crs-qn/sucai-selector-ng/index?type=pic&max=1&realtime=true&realTimeSelect=false&needClose=false'


@pytest.mark.asyncio
async def test_new_main_selector_is_accepted_only_by_panel_route():
    f=Frame(PANEL_URL,name='salePropsDropdownMain')
    async def check():pass
    async def wait(ms):pass
    adapter=sku.SkuImageAdapter(SimpleNamespace(frames=[f],wait_for_timeout=wait),ITEM,guard=check)
    adapter._check=check
    assert await adapter._new_selector((),panel=True) is f
    with pytest.raises(DriverError):await adapter._new_selector(())
    with pytest.raises(DriverError):await adapter._new_selector((),batch=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('name,url',[
    ('saleProps',PANEL_URL),('salePropsDropdownBody',PANEL_URL),('',PANEL_URL),
    ('salePropsDropdownMain',PANEL_URL.replace('max=1','max=5')),
    ('salePropsDropdownMain',PANEL_URL.replace('realTimeSelect=false','realTimeSelect=true')),
    ('salePropsDropdownMain',PANEL_URL.replace('&needClose=false','')),
    ('salePropsDropdownMain',PANEL_URL.replace('realtime=true','realtime=false')),
])
async def test_panel_selector_rejects_wrong_role_or_confirmation_semantics(name,url):
    async def check():pass
    f=Frame(url,name=name)
    adapter=sku.SkuImageAdapter(SimpleNamespace(frames=[f]),ITEM,guard=check);adapter._check=check
    with pytest.raises(DriverError):await adapter._new_selector((),panel=True)


@pytest.mark.asyncio
async def test_panel_search_waits_for_exact_image_box_and_never_falls_back(monkeypatch):
    from .test_pack_e_sku_generalize import Node
    from task_runner.executors.taobao_list_real import SELECTOR_IMAGE_SEARCH
    page=SimpleNamespace(ticks=0)
    async def wait(ms):page.ticks+=1
    page.wait_for_timeout=wait
    box=Node(count=lambda:int(page.ticks>=3))
    box.is_enabled=AsyncMock(return_value=True)
    box.get_attribute=AsyncMock(return_value='')
    frame=SimpleNamespace(name='salePropsDropdownMain',url=PANEL_URL,locator=lambda selector: box)
    async def search(page_arg,frame_arg,word,**kwargs):
        assert kwargs.get('search_box') is box and page.ticks>=3
        raise RuntimeError('exact search reached')
    monkeypatch.setattr(sku,'selector_search',search)
    adapter=sku.SkuImageAdapter(page,ITEM);adapter._check=AsyncMock()
    with pytest.raises(RuntimeError,match='exact search reached'):
        await adapter._pick_image(frame,{'name':'sample.jpg','key':'O1CN01x_!!123.jpg'})


@pytest.mark.asyncio
async def test_open_main_panel_waits_for_closing_dropdown_and_re_expands(monkeypatch):
    def make_adapter(*, keep_closing=False):
        state = {'now': 0.0, 'events': [], 'closing_ticks': 2, 'expanded': False,
                 'panel_present': True, 'panel_class': 'next-overlay-inner expandOutUp fadeOutUpSmall sell-color-option-image-dropdown'}
        monkeypatch.setattr(sku.time, 'monotonic', lambda: state['now'])

        async def move(x, y):
            state['events'].append(('move', x, y))

        async def wait(ms):
            state['now'] += ms / 1000.0
            if not keep_closing and state['panel_present'] and 'expandOutUp' in state['panel_class']:
                state['closing_ticks'] -= 1
                if state['closing_ticks'] <= 0:
                    state['panel_present'] = False

        async def scroll():
            state['events'].append('scroll')

        async def hover():
            state['events'].append('hover')
            if not keep_closing:
                state['expanded'] = True
                state['panel_present'] = True
                state['panel_class'] = 'next-overlay-inner sell-color-option-image-dropdown'

        class Trigger:
            async def count(self):
                return 1

            async def get_attribute(self, attr):
                assert attr == 'aria-expanded'
                return 'true' if state['expanded'] else 'false'

            async def scroll_into_view_if_needed(self):
                await scroll()

            async def hover(self):
                await hover()

        trigger = Trigger()
        row = SimpleNamespace(locator=lambda selector: trigger)

        class Panel:
            @property
            def first(self):
                return self

            async def count(self):
                return 1 if state['panel_present'] else 0

            async def get_attribute(self, attr):
                assert attr == 'class'
                return state['panel_class']

        panel = Panel()
        page = SimpleNamespace(mouse=SimpleNamespace(move=move), wait_for_timeout=wait,
                               locator=lambda selector: panel)
        adapter = sku.SkuImageAdapter(page, ITEM)
        adapter.scope = page
        adapter._check = AsyncMock()
        adapter._visible_rows = AsyncMock(return_value={
            '卡其': {'key': 'O1CN01x_!!123.jpg', 'image_route': 'panel', 'row': row}
        })
        reads = []

        async def fake_read(color, expected_key):
            assert state['expanded'] is True and 'expandOut' not in state['panel_class']
            reads.append((color, expected_key))
            return 'img', 'src', 'body'

        adapter._read_main_panel = fake_read
        return adapter, state, reads

    adapter, state, reads = make_adapter(keep_closing=False)
    assert await adapter._open_main_panel('卡其', 'O1CN01x_!!123.jpg') == ('img', 'src', 'body')
    assert reads == [('卡其', 'O1CN01x_!!123.jpg')]
    assert state['events'][0] == ('move', 0, 0)
    assert state['events'].index(('move', 0, 0)) < state['events'].index('hover')

    stuck_adapter, _, stuck_reads = make_adapter(keep_closing=True)
    with pytest.raises(DriverError) as exc:
        await stuck_adapter._open_main_panel('卡其', 'O1CN01x_!!123.jpg')
    assert exc.value.kind == 'timeout'
    assert not stuck_reads
