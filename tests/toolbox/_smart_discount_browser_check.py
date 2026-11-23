"""本地控件交互验证：HTML按实际字段形状构造，禁止外网。"""
import asyncio,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from playwright.async_api import async_playwright
from toolbox.drivers.smart_discount import SmartDiscount
from toolbox.engine.driver import DriverError

HTML='''<!doctype html><meta charset="utf-8"><input id="price" value="306.00">
<div id="sell-field-storeCoupons"><span class="sell-component-info-wrapper-label">店铺智能优惠</span>
<span class="radio-item"><label><input type="radio" name="discount"><span class="item-label">抢占流量且同意以上活动协议</span></label></span>
<span class="radio-item"><label><input type="radio" name="discount"><span class="item-label">放弃机会</span></label></span></div>
<script>window.clicks=[];document.addEventListener('click',e=>{
 if(e.target.matches('input[type=radio]'))window.clicks.push(e.target.closest('.radio-item').innerText.trim());
});</script>'''

# 现场短文案版为嵌套 label 和透明但可接收点击的原生 input。
SHORT_HTML = HTML[:HTML.index('<span class="radio-item">')] + '''
<style>.next-radio-wrapper { display: inline-block; width: 16px; height: 16px; position: relative; }
.next-radio-input { opacity: 0; position: absolute; inset: 0; margin: 0; width: 100%; height: 100%; }</style>
<span class="radio-item"><label><label class="next-radio-wrapper"><span class="next-radio"><input
 type="radio" name="discount" class="next-radio-input" checked></span></label><span><span class="item-label">抢占流量</span></span></label></span>
<span class="radio-item"><label><label class="next-radio-wrapper"><span class="next-radio"><input
 type="radio" name="discount" class="next-radio-input"></span></label><span><span class="item-label">放弃机会</span></span></label></span>
</div>''' + HTML[HTML.index('<script>'):]

async def main():
 async with async_playwright() as p:
  browser=await p.chromium.launch(channel='msedge' if sys.platform=='win32' else 'chrome',headless=True)
  try:
   cases = ['normal','already','manual_enable','enable_unaccepted','disabled','other_change',
            'short_decline','short_manual_enable','short_enable_unaccepted']
   for fault in cases:
    context=await browser.new_context();await context.route('**/*',lambda r:r.abort());page=await context.new_page()
    await page.set_content(SHORT_HTML if fault.startswith('short_') else HTML)
    async def guard():pass
    adapter=SmartDiscount(page,guard)
    if fault=='already':await page.locator('input[type=radio]').nth(1).check()
    if fault=='manual_enable':await page.locator('input[type=radio]').nth(0).check()
    if fault=='disabled':await page.locator('input[type=radio]').nth(1).evaluate('e=>e.disabled=true')
    if fault=='other_change':await page.evaluate("document.querySelectorAll('input[type=radio]')[1].addEventListener('change',()=>document.getElementById('price').value='1')")
    if fault=='short_enable_unaccepted':await page.locator('input[type=radio]').nth(0).evaluate('e=>e.checked=false')
    await page.evaluate('window.clicks=[]')
    choice='enable' if fault in ('manual_enable','enable_unaccepted','short_manual_enable','short_enable_unaccepted') else 'decline'
    if fault in ('enable_unaccepted','disabled','other_change','short_enable_unaccepted'):
     try:await adapter.apply(choice)
     except DriverError:pass
     else:raise AssertionError('unsafe choice accepted '+fault)
    else:
     await adapter.check(choice)
     assert not await page.evaluate('window.clicks')
     await adapter.apply(choice);await adapter.verify()
     assert await page.locator('#price').input_value()=='306.00'
    clicks=await page.evaluate('window.clicks')
    assert clicks == (['放弃机会'] if fault in ('normal','other_change','short_decline') else []), (fault, clicks)
    print('PASS',fault,flush=True);await context.close()
  finally:await browser.close()
 print('ALL DISCOUNT DOM CASES PASSED')
if __name__=='__main__':asyncio.run(main())
