"""入口数量证据不能被缩略图或样式类替代；默认回归不启动浏览器。"""
import pytest
from toolbox.drivers import sku_adapter as sku
from toolbox.engine.driver import DriverError
from .test_sku_empty import Row, Leaf, Scope
from .test_sku_adapter import ITEM, OLD_BLACK


class Slot(Row):
    def __init__(self, *, uploads=1, entries=1, badges=('1',), image=True, empty=0):
        super().__init__(color='黑色', image='//img.alicdn.com/' + OLD_BLACK if image else None, empty=empty)
        self.uploads, self.entries, self.badges = uploads, entries, badges

    def locator(self, selector):
        if selector == sku.COLOR_UPLOAD:
            return Leaf(count=self.uploads)
        if selector == sku.COLOR_ENTRY:
            return Leaf(count=self.entries)
        if selector == sku.COLOR_BADGE:
            class Badges:
                async def all_text_contents(inner): return list(self.badges)
            return Badges()
        return super().locator(selector)


@pytest.mark.asyncio
@pytest.mark.parametrize('slot', [Slot(), Slot(entries=0, badges=()),
                                Slot(entries=0, badges=(), image=False, empty=1)])
async def test_known_single_image_and_explicit_empty_keep_exact_identity(slot):
    result = await sku.SkuImageAdapter(None, ITEM)._visible_rows(Scope([slot]))
    assert result['黑色']['key'] == (OLD_BLACK if slot.image else None)


@pytest.mark.asyncio
@pytest.mark.parametrize('slot', [Slot(uploads=2), Slot(entries=2), Slot(badges=()),
    Slot(badges=('2',)), Slot(badges=('0',)), Slot(badges=('?',)), Slot(badges=('',)),
    Slot(badges=('1', '1')), Slot(empty=1), Slot(image=False), Slot(image=False, empty=1)])
async def test_ambiguous_or_contradictory_slot_is_rejected_with_evidence(slot):
    with pytest.raises(DriverError) as error:
        await sku.SkuImageAdapter(None, ITEM)._visible_rows(Scope([slot]))
    assert error.value.kind == 'no_entry'
    assert '黑色' in str(error.value) and '图片容器' in str(error.value)


@pytest.mark.asyncio
async def test_non_image_size_row_cannot_become_a_fallback_color():
    class SizeRow:
        def locator(self, selector):
            if selector in (sku.COLOR_INPUT, sku.COLOR_UPLOAD, sku.COLOR_EMPTY): return Leaf(count=0)
            raise AssertionError('非图行不应继续选择通用文本输入')
    result = await sku.SkuImageAdapter(None, ITEM)._visible_rows(Scope([Slot(), SizeRow()]))
    assert list(result) == ['黑色']


@pytest.mark.asyncio
async def test_ignoring_unrecognized_rows_does_not_hide_a_missing_model_color():
    result = await sku.SkuImageAdapter(None, ITEM)._visible_rows(Scope([Slot()]))
    with pytest.raises(DriverError, match='颜色集合不一致'):
        sku.SkuImageAdapter._check_rows(result, {'黑色': {'key': OLD_BLACK}, '白色': {'key': None}})
