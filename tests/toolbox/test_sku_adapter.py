"""SKU 颜色图保护与适配流程回归；不访问平台。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from PIL import Image

from toolbox.drivers import sku_adapter as sku
from toolbox.engine.driver import DriverError
from toolbox.materials.naming import fingerprint_files
from toolbox.models import Precheck


ITEM = '1101170932942'
OLD_BLACK = 'O1CN01black_!!123.jpg'
OLD_WHITE = 'O1CN01white_!!123.jpg'
NEW_BLACK = 'O1CN01newblack_!!123.jpg'
NEW_WHITE = 'O1CN01newwhite_!!123.jpg'


def rows():
    result = []
    for color, value, key in [('黑色', 1, OLD_BLACK), ('白色', 2, OLD_WHITE)]:
        for size in ('M', 'L'):
            result.append({'skuId': 100 + len(result), 'salePropKey': str(value) + '_' + size,
                           'skuPrice': '241.43', 'skuStock': 1000, 'skuPicture': [],
                           'skuOuterId': '', 'props': [
                               {'name': 'p-1627207', 'value': value, 'text': color,
                                'img': '//img.alicdn.com/' + key, 'pix': '1440x1440'},
                               {'name': 'p-20509', 'value': size, 'text': size}]})
    return result


def changed(source, mapping, drawer=False, pix=None):
    result = deepcopy(source)
    for index, row in enumerate(result):
        prop = row['props'][0]
        if prop['text'] in mapping:
            prop['img'] = '//img.alicdn.com/' + mapping[prop['text']]
            if pix is not None:
                prop['pix'] = pix
        if drawer:
            row.update(_originalIndex=index, skuSpecification=None, skuTitle=None, skuUniqueName=None)
    return result


def material(tmp_path, colors=('白色', '黑色')):
    files = []
    for color in colors:
        file = tmp_path / (color + '.jpg')
        Image.new('RGB', (8, 8)).save(file)
        files.append(file)
    return Precheck('sku_images', 'ready', files=files, fingerprint=fingerprint_files(files),
                    payload={'colors': list(colors)})


def test_color_mapping_ignores_size_row_count_and_material_order(tmp_path):
    before = rows()
    assert list(sku.model_colors(before)) == ['黑色', '白色']
    mapping = sku.expected_mapping(ITEM, material(tmp_path), [NEW_WHITE, NEW_BLACK])
    assert mapping['白色']['key'] == NEW_WHITE
    assert mapping['黑色']['key'] == NEW_BLACK
    assert mapping['白色']['name'].endswith('_sku_01.jpg')
    assert sku.check_model(before, changed(before, {'黑色': NEW_BLACK}), {'黑色': NEW_BLACK})


@pytest.mark.parametrize('keys', [[], [NEW_BLACK], [NEW_BLACK, None], [NEW_BLACK, NEW_BLACK],
                                  ['anything.jpg', NEW_WHITE], {'黑色': NEW_BLACK, '白色': NEW_WHITE}])
def test_preupload_mapping_requires_valid_one_to_one_receipts(tmp_path, keys):
    with pytest.raises(DriverError):
        sku.expected_mapping(ITEM, material(tmp_path), keys)


@pytest.mark.parametrize('mutation', [
    lambda data: data[1].update(skuId=1010),
    lambda data: data[0].update(skuPrice='1.00'),
    lambda data: data[3].update(skuStock=0),
    lambda data: data[0].update(skuPicture=['search-image']),
    lambda data: data[0].update(skuOuterId='changed'),
    lambda data: data[0]['props'][1].update(text='XL'),
    lambda data: data.reverse(),
    lambda data: data[0].pop('skuOuterId'),
    lambda data: data[0].update(unknownNewField=None),
    lambda data: data[2]['props'][0].update(img='//img.alicdn.com/' + NEW_WHITE),
    lambda data: data[1]['props'][0].update(img='//img.alicdn.com/' + OLD_BLACK),
    lambda data: data[0]['props'][0].update(pix='800x800'),
])
def test_target_replacement_rejects_business_side_effects(mutation):
    before = rows()
    after = changed(before, {'黑色': NEW_BLACK})
    mutation(after)
    with pytest.raises(DriverError):
        sku.check_model(before, after, {'黑色': NEW_BLACK})


def test_drawer_accepts_only_observed_added_metadata():
    before = rows()
    mapping = {'黑色': NEW_BLACK, '白色': NEW_WHITE}
    after = changed(before, mapping, drawer=True)
    assert sku.check_model(before, after, mapping, drawer=True)
    with pytest.raises(DriverError):
        sku.check_model(before, after, mapping, drawer=False)
    for field, value in [('_originalIndex', 2), ('_originalIndex', False),
                          ('skuTitle', ''), ('skuUniqueName', 'new')]:
        invalid = deepcopy(after)
        invalid[0][field] = value
        with pytest.raises(DriverError):
            sku.check_model(before, invalid, mapping, drawer=True)


@pytest.mark.parametrize('mutate', [
    lambda data: data[1].update(skuId=data[0]['skuId'], salePropKey=data[0]['salePropKey']),
    lambda data: data[1]['props'][0].update(value=900),
    lambda data: data[1]['props'][0].update(img='//img.alicdn.com/' + NEW_BLACK),
    lambda data: data[0]['props'].append(deepcopy(data[0]['props'][0])),
    lambda data: data[0]['props'][0].pop('img'),
    lambda data: data[0]['props'][0].update(name='unknown-color-id'),
])
def test_unknown_or_conflicting_sku_model_fails_closed(mutate):
    model = rows()
    mutate(model)
    with pytest.raises(DriverError):
        sku.model_colors(model)


class Frame:
    def __init__(self, url, name='saleProps', detached=False):
        self.url, self.name, self.detached = url, name, detached

    def is_detached(self):
        return self.detached


SELECTOR = 'https://sucai.wangpu.taobao.com/sucai-selector-ng/index?type=pic&max=1&realTimeSelect=false'


@pytest.mark.asyncio
async def test_fresh_selector_does_not_reuse_overlapping_old_frame():
    old, new = Frame(SELECTOR), Frame(SELECTOR)
    async def wait(ms):
        pass
    async def check():
        pass
    page = SimpleNamespace(frames=[old, new], wait_for_timeout=wait)
    adapter = sku.SkuImageAdapter(page, ITEM)
    adapter._check = check
    assert await adapter._new_selector((old,)) is new


@pytest.mark.asyncio
@pytest.mark.parametrize('frames', [[Frame(SELECTOR), Frame(SELECTOR)],
                                   [Frame(SELECTOR, name='mainImages')],
                                   [Frame(SELECTOR.replace('false', 'true'))],
                                   [Frame(SELECTOR.replace('max=1', 'max=5'))],
                                   [Frame(SELECTOR, detached=True)]])
async def test_selector_rejects_ambiguity_unknown_route_and_stale_frames(frames):
    async def wait(ms):
        pass
    async def check():
        pass
    adapter = sku.SkuImageAdapter(SimpleNamespace(frames=frames, wait_for_timeout=wait), ITEM)
    adapter._check = check
    with pytest.raises(DriverError):
        await adapter._new_selector(())


@pytest.mark.asyncio
async def test_final_verify_preserves_sku_but_allows_later_other_module_inputs(tmp_path):
    mat = material(tmp_path)
    before = {'route': 'drawer', 'model': rows(), 'inputs': ['old chart'], 'sku_inputs': ['241.43', '1000']}
    current = dict(before, model=changed(rows(), {'黑色': NEW_BLACK, '白色': NEW_WHITE}, drawer=True, pix='8x8'),
                   inputs=['new chart'])
    async def read():
        return current
    adapter = sku.SkuImageAdapter(None, ITEM)
    adapter.read = read
    assert await adapter.verify(mat, [NEW_WHITE, NEW_BLACK], before)
    current['sku_inputs'] = ['0.00', '1000']
    with pytest.raises(DriverError, match='规格表单'):
        await adapter.verify(mat, [NEW_WHITE, NEW_BLACK], before)


OPTIONAL_NULL_FIELDS = ('skuSpecification', 'skuTitle', 'skuUniqueName')


@pytest.mark.parametrize('drawer', [False, True])
@pytest.mark.parametrize('field', OPTIONAL_NULL_FIELDS)
@pytest.mark.parametrize('value', ['', False, 0, [], {}, 'changed'])
def test_optional_metadata_addition_rejects_every_non_null_value(drawer, field, value):
    before = rows()
    after = changed(before, {'黑色': NEW_BLACK})
    after[0][field] = value
    with pytest.raises(DriverError, match='新增字段'):
        sku.check_model(before, after, {'黑色': NEW_BLACK}, drawer=drawer)


@pytest.mark.parametrize('drawer', [False, True])
@pytest.mark.parametrize('field', OPTIONAL_NULL_FIELDS)
@pytest.mark.parametrize('mutation', ['delete', 'modify'])
def test_existing_null_metadata_cannot_be_deleted_or_changed(drawer, field, mutation):
    before = rows()
    before[0][field] = None
    after = changed(before, {'黑色': NEW_BLACK})
    if mutation == 'delete':
        del after[0][field]
    else:
        after[0][field] = False
    with pytest.raises(DriverError, match='原有字段'):
        sku.check_model(before, after, {'黑色': NEW_BLACK}, drawer=drawer)


@pytest.mark.asyncio
async def test_inline_final_verify_accepts_delayed_added_null_metadata(tmp_path):
    mat = material(tmp_path)
    baseline = {'route': 'inline', 'model': rows(), 'inputs': [], 'sku_inputs': ['241.43', '1000']}
    current = dict(baseline, model=changed(rows(), {'黑色': NEW_BLACK, '白色': NEW_WHITE}, pix='8x8'))
    async def read():
        return current
    adapter = sku.SkuImageAdapter(None, ITEM)
    adapter.read = read
    assert await adapter.verify(mat, [NEW_WHITE, NEW_BLACK], baseline)
    for row in current['model']:
        row.update({field: None for field in OPTIONAL_NULL_FIELDS})
    assert await adapter.verify(mat, [NEW_WHITE, NEW_BLACK], baseline)
    # 行索引是抽屉专属许可，不能随空元数据放开 inline。
    current['model'][0]['_originalIndex'] = 0
    with pytest.raises(DriverError, match='新增字段'):
        await adapter.verify(mat, [NEW_WHITE, NEW_BLACK], baseline)
