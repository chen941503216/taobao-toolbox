"""已探查的店铺智能优惠字段；自动放弃，活动协议由使用者本人选择。"""
import re

from toolbox.engine.driver import DriverError

FIELD = '#sell-field-storeCoupons'
LABELS = {'decline': '放弃机会', 'enable': '抢占流量且同意以上活动协议'}
CHOICE_BY_LABEL = {**{label: choice for choice, label in LABELS.items()}, '抢占流量': 'enable'}
READ = r'''() => { // toolbox-smart-discount-read
 const fields=[...document.querySelectorAll('#sell-field-storeCoupons')].filter(e=>e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden');
 return fields.map(e=>({title:e.querySelector('.sell-component-info-wrapper-label')?.textContent.trim(),
 options:[...e.querySelectorAll('.radio-item')].map(r=>({
 label:r.querySelector('.item-label')?.textContent.trim(),
 inputs:[...r.querySelectorAll('input[type="radio"]')].map(i=>({checked:i.checked,disabled:i.matches(':disabled')}))
 }))})); }'''
OUTSIDE = r'''() => [...document.querySelectorAll('input,textarea,select')]
 .filter(e=>!e.closest('#sell-field-storeCoupons')&&!e.closest('.next-select-search')&&e.type!=='hidden'&&e.type!=='file')
 .map(e=>({name:e.name,type:e.type,value:e.value,checked:e.checked,disabled:e.disabled}))'''


class SmartDiscount:
    def __init__(self, page, guard):
        self.page, self.guard = page, guard
        self.expected = None

    async def read(self):
        await self.guard()
        fields = await self.page.evaluate(READ)
        if fields == []:
            return None
        if not isinstance(fields, list) or len(fields) != 1:
            raise DriverError('mandatory_fields', '店铺智能优惠字段无法唯一识别')
        field = fields[0]
        options = field.get('options', [])
        if (field.get('title') != '店铺智能优惠' or len(options) != 2
                or {CHOICE_BY_LABEL.get(r.get('label')) for r in options} != set(LABELS)
                or any(len(r.get('inputs', [])) != 1 for r in options)):
            raise DriverError('mandatory_fields', '店铺智能优惠选项结构已变化，请人工核对')
        selected = [r['label'] for r in options if r['inputs'][0]['checked']]
        if len(selected) > 1:
            raise DriverError('mandatory_fields', '店铺智能优惠选中状态冲突')
        return {'selected': selected[0] if selected else '', 'options': options}

    async def _change_required(self, choice):
        if choice not in LABELS:
            raise DriverError('invalid_material', '店铺智能优惠方案值不合法')
        state = await self.read()
        if state is None:
            if choice == 'enable':
                raise DriverError('mandatory_fields', '本商品未找到店铺智能优惠，无法核验开启')
            return None, None
        if CHOICE_BY_LABEL.get(state['selected']) == choice:
            return state, None
        if choice == 'enable':
            raise DriverError('mandatory_fields', '开启店铺智能优惠需本人在千牛查看并同意活动协议；软件不会代为同意，请完成后重新预检')
        option = next(r for r in state['options'] if r['label'] == LABELS['decline'])
        if option['inputs'][0]['disabled']:
            raise DriverError('mandatory_fields', '店铺智能优惠的放弃机会选项不可用')
        field = self.page.locator(FIELD + ':visible')
        exact_label = re.compile(r'^\s*' + re.escape(LABELS['decline']) + r'\s*$')
        label = self.page.locator('.item-label', has_text=exact_label)
        radio = field.locator('.radio-item').filter(has=label).locator('input[type="radio"]')
        if await radio.count() != 1:
            raise DriverError('mandatory_fields', '店铺智能优惠的放弃机会入口不唯一')
        return state, radio

    async def check(self, choice):
        state, _ = await self._change_required(choice)
        if state is None:
            return '本商品没有店铺智能优惠字段'
        return '店铺智能优惠预检通过：' + LABELS[choice]

    async def apply(self, choice):
        state, radio = await self._change_required(choice)
        if state is None:
            self.expected = {'present': False, 'choice': choice}
            return '本商品没有店铺智能优惠字段'
        if radio is not None:
            outside = await self.page.evaluate(OUTSIDE)
            await self.guard()
            await radio.click()
            for _ in range(25):
                state = await self.read()
                if state and CHOICE_BY_LABEL.get(state['selected']) == choice:
                    break
                await self.page.wait_for_timeout(200)
            else:
                raise DriverError('mandatory_fields', '店铺智能优惠选择未生效，请人工核对')
            if await self.page.evaluate(OUTSIDE) != outside:
                raise DriverError('mismatch', '选择店铺智能优惠时其他表单字段发生变化，停止提交')
        self.expected = {'present': True, 'choice': choice}
        return '店铺智能优惠：' + LABELS[choice]

    async def verify(self):
        if self.expected is None:
            return
        state = await self.read()
        if self.expected['present']:
            valid = state is not None and CHOICE_BY_LABEL.get(state['selected']) == self.expected['choice']
        else:
            valid = state is None
        if not valid:
            raise DriverError('mandatory_fields', '店铺智能优惠在运行过程中发生变化，请重新核对')
