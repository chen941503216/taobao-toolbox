"""目标 SKU 图片尺寸元数据与源文件绑定，不能放宽业务字段检查。"""
from copy import deepcopy

import pytest
from PIL import Image

from toolbox.drivers import sku_adapter as sku
from toolbox.engine.driver import DriverError
from toolbox.materials.naming import fingerprint_files
from tests.toolbox.test_sku_adapter import rows, changed, material, ITEM, NEW_BLACK, NEW_WHITE


def with_pix(model, color, value):
    result = deepcopy(model)
    for row in result:
        if row['props'][0]['text'] == color:
            row['props'][0]['pix'] = value
    return result


@pytest.mark.parametrize('drawer', [False, True])
def test_target_picture_pix_can_follow_verified_source_dimensions(drawer):
    before = rows()
    after = with_pix(changed(before, {'黑色': NEW_BLACK}), '黑色', '1440x1920')
    assert sku.check_model(before, after, {'黑色': NEW_BLACK}, drawer=drawer,
                           expected_pix={'黑色': '1440x1920'})


@pytest.mark.parametrize('pix', ['1440x1440', '1x1', None, False, 0, {}, '1440×1920'])
def test_target_pix_must_equal_source_when_present(pix):
    before = rows()
    after = with_pix(changed(before, {'黑色': NEW_BLACK}), '黑色', pix)
    with pytest.raises(DriverError):
        sku.check_model(before, after, {'黑色': NEW_BLACK}, expected_pix={'黑色': '1440x1920'})


@pytest.mark.parametrize('mutation', ['other_color', 'price', 'stock', 'remove_pix', 'other_property'])
def test_verified_pix_does_not_allow_other_business_or_picture_changes(mutation):
    before = rows()
    after = with_pix(changed(before, {'黑色': NEW_BLACK}), '黑色', '1440x1920')
    if mutation == 'other_color':
        after[2]['props'][0]['pix'] = '1440x1920'
    elif mutation == 'price':
        after[0]['skuPrice'] = '1.00'
    elif mutation == 'stock':
        after[0]['skuStock'] = 1
    elif mutation == 'remove_pix':
        after[0]['props'][0].pop('pix')
    else:
        after[0]['props'][0]['unknown'] = None
    with pytest.raises(DriverError):
        sku.check_model(before, after, {'黑色': NEW_BLACK}, expected_pix={'黑色': '1440x1920'})


def test_pix_change_without_source_evidence_is_still_rejected():
    before = rows()
    after = with_pix(changed(before, {'黑色': NEW_BLACK}), '黑色', '1440x1920')
    with pytest.raises(DriverError):
        sku.check_model(before, after, {'黑色': NEW_BLACK})


@pytest.mark.parametrize('proof', [None, False, '0x1920', '1440×1920', '1440x1920 '])
def test_invalid_dimension_evidence_cannot_authorize_matching_bad_metadata(proof):
    before = rows()
    after = with_pix(changed(before, {'黑色': NEW_BLACK}), '黑色', proof)
    with pytest.raises(DriverError):
        sku.check_model(before, after, {'黑色': NEW_BLACK}, expected_pix={'黑色': proof})


def test_absent_optional_pix_does_not_create_a_required_business_field():
    before = rows()
    for row in before:
        row['props'][0].pop('pix')
    assert sku.check_model(before, changed(before, {'黑色': NEW_BLACK}), {'黑色': NEW_BLACK},
                           expected_pix={'黑色': '1440x1920'})


def test_mapping_reads_each_source_picture_dimensions(tmp_path):
    mat = material(tmp_path)
    Image.new('RGB', (32, 48)).save(mat.files[0], 'JPEG')
    Image.new('RGB', (80, 80)).save(mat.files[1], 'JPEG')
    mat.fingerprint = fingerprint_files(mat.files)
    mapping = sku.expected_mapping(ITEM, mat, [NEW_WHITE, NEW_BLACK])
    assert mapping['白色']['pix'] == '32x48'
    assert mapping['黑色']['pix'] == '80x80'


@pytest.mark.asyncio
async def test_final_readback_uses_source_pix_instead_of_old_pix(tmp_path):
    mat = material(tmp_path)
    before = {'route': 'inline', 'model': rows(), 'inputs': [], 'sku_inputs': []}
    after = changed(rows(), {'白色': NEW_WHITE, '黑色': NEW_BLACK})
    after = with_pix(with_pix(after, '白色', '8x8'), '黑色', '8x8')
    adapter = sku.SkuImageAdapter(None, ITEM)
    async def read():
        return dict(before, model=after)
    adapter.read = read
    assert await adapter.verify(mat, [NEW_WHITE, NEW_BLACK], before)


def test_empty_slot_may_gain_only_verified_picture_pix():
    before = rows()
    for row in before:
        if row['props'][0]['text'] == '黑色':
            row['props'][0].pop('img')
            row['props'][0].pop('pix')
    after = with_pix(changed(before, {'黑色': NEW_BLACK}), '黑色', '1440x1920')
    assert sku.check_model(before, after, {'黑色': NEW_BLACK}, expected_pix={'黑色': '1440x1920'})
