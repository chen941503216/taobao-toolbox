"""SKU 空槽模型和入口识别；全用本地对象，不连接店铺。"""
from types import SimpleNamespace

import pytest

from toolbox.drivers import sku_adapter as sku
from toolbox.engine.driver import DriverError
from tests.toolbox.test_sku_adapter import rows, changed, Frame, ITEM, NEW_WHITE


@pytest.mark.parametrize('empty', [None, '', 'missing'])
def test_empty_color_can_be_added_without_changing_other_skus(empty):
    before = rows()
    for row in before:
        if row['props'][0]['text'] == '白色':
            if empty == 'missing':
                row['props'][0].pop('img')
            else:
                row['props'][0]['img'] = empty
    assert sku.model_colors(before)['白色']['key'] is None
    assert sku.check_model(before, changed(before, {'白色': NEW_WHITE}), {'白色': NEW_WHITE})
    with pytest.raises(DriverError):
        sku.check_model(before, before, {'白色': NEW_WHITE})


@pytest.mark.parametrize('invalid', [False, 0, [], {}, 'ordinary.jpg', '//cdn.example/unknown.jpg'])
def test_unrecognized_old_image_is_not_an_empty_slot(invalid):
    before = rows()
    for row in before:
        if row['props'][0]['text'] == '白色':
            row['props'][0]['img'] = invalid
    with pytest.raises(DriverError):
        sku.model_colors(before)


class Leaf:
    def __init__(self, count=1, value=None, visible=True):
        self.n, self.value, self.visible = count, value, visible

    async def count(self):
        return self.n

    async def is_visible(self):
        return self.visible

    async def input_value(self):
        return self.value

    async def get_attribute(self, name):
        return self.value

    async def all_text_contents(self):
        return [str(self.value)] * self.n


class Row:
    def __init__(self, color='白色', image=None, empty=1):
        self.color, self.image, self.empty = color, image, empty

    def locator(self, selector):
        if selector == sku.COLOR_INPUT:
            return Leaf(value=self.color)
        if selector == sku.COLOR_IMAGE:
            return Leaf(count=int(self.image is not None), value=self.image)
        if selector == sku.COLOR_EMPTY:
            return Leaf(count=self.empty)
        if selector == sku.COLOR_UPLOAD:
            return Leaf(count=1)
        if selector in (sku.COLOR_ENTRY, sku.COLOR_BADGE):
            return Leaf(count=0)
        raise AssertionError(selector)


class Scope:
    def __init__(self, entries):
        self.entries = entries

    def locator(self, selector):
        assert selector == sku.COLOR_ROW
        return self

    async def count(self):
        return len(self.entries)

    def nth(self, index):
        return self.entries[index]


@pytest.mark.asyncio
async def test_empty_entry_has_no_fake_old_image_identity():
    adapter = sku.SkuImageAdapter(None, ITEM)
    result = await adapter._visible_rows(Scope([Row()]))
    assert result['白色']['key'] is None and result['白色']['url'] is None


@pytest.mark.parametrize('row', [Row(empty=0), Row(empty=2),
                               Row(image='ordinary.jpg', empty=0),
                               Row(image='//img.alicdn.com/' + NEW_WHITE, empty=1)])
@pytest.mark.asyncio
async def test_missing_or_ambiguous_entry_is_not_accepted_as_empty(row):
    adapter = sku.SkuImageAdapter(None, ITEM)
    with pytest.raises(DriverError):
        await adapter._visible_rows(Scope([row]))


BATCH_URL = ('https://market.m.taobao.com/app/crs-qn/sucai-selector-ng/index'
             '?type=pic&realtime=true&max=1&realTimeSelect=true&needClose=false')


@pytest.mark.parametrize('query,valid', [('', True), ('&max=5', False),
                                       ('&realTimeSelect=false', False), ('&needClose=true', False)])
@pytest.mark.asyncio
async def test_empty_slot_selector_uses_its_own_confirmed_mode(query, valid):
    frame = Frame(BATCH_URL + query, name='')
    async def noop(*args):
        pass
    adapter = sku.SkuImageAdapter(SimpleNamespace(frames=[frame], wait_for_timeout=noop), ITEM)
    adapter._check = noop
    if valid:
        assert await adapter._new_selector((), batch=True) is frame
    else:
        with pytest.raises(DriverError):
            await adapter._new_selector((), batch=True)


@pytest.mark.parametrize('key,count', [(None, 0), (NEW_WHITE, 1)])
@pytest.mark.asyncio
async def test_selfcheck_counts_populated_colors_without_discarding_empty_baseline(tmp_path, monkeypatch, key, count):
    from toolbox.drivers.real import RealDriver
    model = rows()[2:]
    for row in model:
        row['props'][0]['img'] = None if key is None else '//img.alicdn.com/' + key
    snapshot = {'entry': True, 'route': 'inline', 'colors': ['白色'],
                'images': list(sku.model_colors(model).values()),
                'model': model, 'inputs': [], 'sku_inputs': []}
    async def read():
        return snapshot
    driver = RealDriver(session=object(), output_dir=tmp_path)
    monkeypatch.setattr(driver, '_sku_adapter', lambda: SimpleNamespace(read=read))
    result = await driver.read_current('sku_images')
    assert result['count'] == count
    assert driver._sku_baseline == snapshot
