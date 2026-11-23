from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from toolbox.drivers.smart_discount import SmartDiscount, READ, LABELS
from toolbox.engine.driver import DriverError

class Page:
    def __init__(self, selected='', missing=False, enable_label=LABELS['enable']):
        self.fields=[] if missing else [{'title':'店铺智能优惠','options':[
            {'label':v,'inputs':[{'checked':v==selected,'disabled':False}]}
            for v in (LABELS['decline'], enable_label)]}]
        self.clicks=[];self.outside=['price 306','stock 994'];self.change_other=False
    async def evaluate(self, script):return deepcopy(self.fields if script==READ else self.outside)
    def locator(self, selector, **options):
        if selector == '.item-label':
            self.target = options['has_text']
        self.selector = selector
        return self
    def filter(self, *, has):return self
    async def count(self):return 1
    async def click(self):
        assert self.selector == 'input[type="radio"]'
        for option in self.fields[0]['options']:
            option['inputs'][0]['checked'] = bool(self.target.fullmatch(option['label']))
            if option['inputs'][0]['checked']:
                self.clicks.append(option['label'])
        if self.change_other:self.outside=['changed price']
    async def wait_for_timeout(self, ms):pass

@pytest.mark.asyncio
async def test_default_decline_fills_missing_choice_and_checks_again():
    p=Page();a=SmartDiscount(p,AsyncMock());await a.apply('decline');await a.verify()
    assert p.clicks==['放弃机会']
    p.fields[0]['options'][1]['inputs'][0]['checked']=True
    with pytest.raises(DriverError):await a.verify()

@pytest.mark.asyncio
@pytest.mark.parametrize('enable_label', [LABELS['enable'], '抢占流量'])
async def test_enable_requires_user_agreement_and_never_clicks_it(enable_label):
    p=Page(enable_label=enable_label);a=SmartDiscount(p,AsyncMock())
    with pytest.raises(DriverError,match='本人'):await a.apply('enable')
    assert not p.clicks
    p.fields[0]['options'][0]['inputs'][0]['checked']=False
    p.fields[0]['options'][1]['inputs'][0]['checked']=True
    await a.apply('enable');await a.verify();assert not p.clicks

@pytest.mark.asyncio
async def test_default_decline_handles_preselected_short_enable_label():
    page = Page(selected='抢占流量', enable_label='抢占流量')
    adapter = SmartDiscount(page, AsyncMock())
    assert (await adapter.read())['selected'] == '抢占流量'
    assert '放弃机会' in await adapter.check('decline')
    assert not page.clicks
    await adapter.apply('decline')
    await adapter.verify()
    assert page.clicks == ['放弃机会']

@pytest.mark.asyncio
async def test_missing_field_decline_ok_but_enable_not_silently_skipped():
    p=Page(missing=True);a=SmartDiscount(p,AsyncMock());await a.apply('decline');await a.verify()
    with pytest.raises(DriverError):await a.apply('enable')

@pytest.mark.asyncio
@pytest.mark.parametrize('fault',['duplicate','unknown','missing_decline','disabled','other'])
async def test_ambiguous_or_unsafe_choice_is_rejected(fault):
    p=Page();a=SmartDiscount(p,AsyncMock())
    if fault=='duplicate':p.fields*=2
    elif fault=='unknown':p.fields[0]['options'][0]['label']='未知活动'
    elif fault=='missing_decline':p.fields[0]['options'][0]['label']='抢占流量'
    elif fault=='disabled':p.fields[0]['options'][0]['inputs'][0]['disabled']=True
    else:p.change_other=True
    with pytest.raises(DriverError):await a.apply('decline')
    if fault!='other':assert not p.clicks

@pytest.mark.asyncio
@pytest.mark.parametrize('text',['请避免填写错误','请勿填写错误','请注意：填写错误','请注意\n填写错误'])
async def test_advisory_error_word_is_not_a_platform_rejection(text):
    from toolbox.drivers.real import RealDriver
    assert await RealDriver._mandatory_messages(None,text)==set()
