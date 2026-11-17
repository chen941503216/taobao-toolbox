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
