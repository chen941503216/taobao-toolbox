"""手动隔离浏览器检查；仅路由本地 HTML，默认 pytest 不启动浏览器。

用 .venv/bin/python tests/toolbox/_sku_adapter_browser_check.py 执行。
"""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.async_api import async_playwright
from PIL import Image
from toolbox.drivers import sku_adapter as sku
from toolbox.materials.naming import fingerprint_files
from toolbox.models import Precheck
from toolbox.engine.driver import DriverError
from task_runner.executors import taobao_list_real as listing

ITEM = '1101170932942'

HTML = r'''<!doctype html><meta charset="utf-8"><style>
body{margin:40px} .sell-color-item-wrap{display:flex;height:90px;gap:10px}
img.image-item{width:64px;height:64px}.next-drawer{position:fixed;right:20px;top:20px;background:#eee;padding:20px;width:450px;z-index:10}
.menu{position:fixed;width:100px;height:80px;background:white;padding:0;margin:0;z-index:20}
iframe{position:fixed;left:0;top:0;width:650px;height:450px;background:white;z-index:30}
.next-overlay-wrapper{position:fixed;left:20px;top:20px;background:white;z-index:40}
</style><div id="sell-field-sku"><div id="table"></div><div id="inline"></div><button id="edit">编辑规格</button></div>
<input name="other" value="unchanged"><div class="sell-component-info-wrapper-wrap"><label class="sell-component-info-wrapper-label">1:1主图</label><div class="drag-item"><img id="mainImage" style="width:30px;height:30px" src="https://img.alicdn.com/O1CN01main_!!123.jpg"></div></div><div id="sell-field-descRepublicOfSell"><img id="detailImage" style="width:30px;height:30px" src="https://img.alicdn.com/O1CN01detail_!!123.jpg"></div><script>
const cfg=CONFIG; const clone=x=>JSON.parse(JSON.stringify(x)); let current=clone(cfg.model),pending=null,target=null;window.firstSkuVerifyDone=false;
const field=document.getElementById('sell-field-sku');
const root={stateNode:{}};const wrapper={memoizedProps:{name:'sku',value:current},return:root};
const host={stateNode:field,memoizedProps:{},return:wrapper};root.child=wrapper;wrapper.child=host;root.stateNode.current=root;field.__reactFiber$fixture=host;
const colors=x=>Object.fromEntries(x.map(row=>[row.props[0].text,row.props[0].img]));
function table(){document.getElementById('table').innerHTML=current.map((r,i)=>`<div><input value="${r.skuPrice}"><input value="${r.skuStock}"><img style="width:30px;height:30px;${i%2?'display:none':''}" src="${r.props[0].img}"></div>`).join('');wrapper.memoizedProps.value=current}
function colorRows(element,model){element.innerHTML=Object.entries(colors(model)).map(([color,url])=>`<div class="sell-color-item-wrap"><input placeholder="主色(必选)" value="${color}"><div class="sell-color-option-image-upload"><div aria-haspopup="true" aria-expanded="false">${url ? `<img class="image-item" src="${url}">` : `<div class="sell-color-option-image-empty">添加图片</div>`}</div></div></div>`).join('')+'<div class="sell-color-item-wrap"><input placeholder="尺码" value="M"></div>';
 element.querySelectorAll('img.image-item').forEach(img=>img.addEventListener('mouseenter',()=>menu(img)));element.querySelectorAll('.sell-color-option-image-empty').forEach(e=>e.onclick=()=>openEmpty(e.closest('.sell-color-item-wrap').querySelector('input').value))}
function menu(img){document.querySelectorAll('ul.menu').forEach(e=>e.remove());document.querySelectorAll('[aria-expanded]').forEach(e=>e.setAttribute('aria-expanded','false'));
 img.parentElement.setAttribute('aria-expanded','true');const box=img.getBoundingClientRect();const ul=document.createElement('ul');ul.className='menu sell-component-material-item-media-operator';ul.style.left=(box.x+box.width/2-50)+'px';ul.style.top=(box.y+box.height)+'px';ul.innerHTML='<button role="menuitem">替换</button>';document.body.appendChild(ul);
 ul.querySelector('button').onclick=()=>{target=img.closest('.sell-color-item-wrap').querySelector('input').value;ul.remove();const iframe=document.createElement('iframe');iframe.name='saleProps';iframe.src='https://fixture.test/sucai-selector-ng/index?type=pic&max=1&realTimeSelect=false&color='+encodeURIComponent(target);const old=[...document.querySelectorAll('iframe')];window.overlapObserved=window.overlapObserved||old.length>0;document.body.appendChild(iframe);old.forEach(f=>setTimeout(()=>f.remove(),300))}}
function openDrawer(){pending=clone(current);const d=document.createElement('div');d.className='next-drawer';d.innerHTML='<div class="rows"></div><button class="apply">确认创建</button><button class="cancel">取消</button>';document.body.appendChild(d);colorRows(d.querySelector('.rows'),pending);
 d.querySelector('.apply').onclick=()=>{current=pending;current.forEach((r,i)=>Object.assign(r,{_originalIndex:i,skuSpecification:null,skuTitle:null,skuUniqueName:null}));pending=null;d.remove();table()};
 d.querySelector('.cancel').onclick=()=>{const p=document.createElement('div');p.className='next-overlay-wrapper opened';p.innerHTML='<p>您本次执行的操作未提交生效，确认退出？</p><button>确定</button><button>取消</button>';document.body.appendChild(p);p.querySelector('button').onclick=()=>{p.remove();d.remove();pending=null}}}
let batchValue=null;
function renderBatch(d){d.querySelector('.sku-list').innerHTML=Object.entries(colors(batchValue)).map(([c,u])=>'<li class="sku-item'+(c===target?' focused':'')+'"><div class="sku-text">'+c+'</div><div class="sku-images-area"><div class="sku-image-container">'+(u?'<img style="width:36px;height:36px" src="'+u+'">':'<div class="image-placeholder">空</div>')+'</div></div></li>').join('');d.querySelectorAll('.sku-item').forEach(row=>row.onclick=()=>{target=row.querySelector('.sku-text').textContent;d.querySelectorAll('.sku-item').forEach(e=>e.classList.toggle('focused',e===row))})}
function openEmpty(color){target=color;batchValue=clone(pending||current);const d=document.createElement('div');d.className='next-dialog batch-fill-sku-image-dialog';d.style.cssText='position:fixed;left:10px;top:10px;width:900px;height:600px;background:white;z-index:50';d.innerHTML='<div class="sku-list" style="position:absolute;left:680px;top:20px"></div><button class="apply" style="position:absolute;left:700px;top:500px">确定</button><button class="cancel" style="position:absolute;left:780px;top:500px">取消</button>';const iframe=document.createElement('iframe');iframe.style.cssText='position:absolute;left:0;top:0;width:650px;height:450px';iframe.src='https://fixture.test/sucai-selector-ng/index?type=pic&max=1&realTimeSelect=true&needClose=false&realtime=true&color='+encodeURIComponent(color);d.appendChild(iframe);document.body.appendChild(d);renderBatch(d);d.querySelector('.apply').disabled=!!cfg.disabledBatch;
 d.querySelector('.apply').onclick=()=>{if(pending){pending=clone(batchValue);colorRows(document.querySelector('.next-drawer .rows'),pending)}else{current=clone(batchValue);table();colorRows(document.getElementById('inline'),current)}batchValue=null;d.remove()};d.querySelector('.cancel').onclick=()=>{batchValue=null;d.remove()}}
window.addEventListener('message',e=>{if(e.data.type!=='choose')return;if(batchValue){if(cfg.missingBatch)return;const color=cfg.wrongColor?Object.keys(colors(batchValue)).find(c=>c!==target):target;batchValue.filter(r=>r.props[0].text===color).forEach(r=>{r.props[0].img='//img.alicdn.com/'+cfg.mapping[target].key;if(cfg.writePix)r.props[0].pix=cfg.mapping[target].pix});renderBatch(document.querySelector('.batch-fill-sku-image-dialog'));if(cfg.otherMedia)document.getElementById(cfg.otherMedia).src='https://img.alicdn.com/O1CN01cross_!!123.jpg';return}const map=pending||current;const chosen=cfg.mapping[target];if(cfg.wrongColor){map.filter(r=>r.props[0].text!==target).forEach(r=>{r.props[0].img='//img.alicdn.com/'+chosen.key;if(cfg.writePix)r.props[0].pix=chosen.pix})}else{map.filter(r=>r.props[0].text===target).forEach(r=>{r.props[0].img='//img.alicdn.com/'+chosen.key;if(cfg.writePix)r.props[0].pix=chosen.pix})}
 if(pending)colorRows(document.querySelector('.next-drawer .rows'),pending);else{table();colorRows(document.getElementById('inline'),current)}
 if(cfg.delayedNulls && cfg.route==='inline' && Object.entries(cfg.mapping).every(([color,item])=>current.filter(r=>r.props[0].text===color).every(r=>r.props[0].img.endsWith(item.key)))){const later=()=>{if(!window.firstSkuVerifyDone){setTimeout(later,25);return}current.forEach(r=>Object.assign(r,{skuSpecification:null,skuTitle:null,skuUniqueName:null}));table();window.delayedNullsApplied=true};setTimeout(later,100)}
 if(cfg.otherMedia)document.getElementById(cfg.otherMedia).src='https://img.alicdn.com/O1CN01cross_!!123.jpg';if(cfg.keepOldFrame){document.querySelectorAll('iframe').forEach(f=>{f.style.display='none'})}else document.querySelectorAll('iframe').forEach(f=>f.remove());
});
table();if(cfg.route==='inline'){document.getElementById('edit').remove();colorRows(document.getElementById('inline'),current)}else document.getElementById('edit').onclick=openDrawer;
</script>'''
SELECTOR = r'''<!doctype html><meta charset="utf-8"><input placeholder="搜索图片名称"><div class="PicList_PicturesShow_main-show"><span class="tip_title">NAME</span><img style="width:60px;height:60px" src="https://img.alicdn.com/KEY"></div><button id="confirm" style="display:none">确定（1）</button><script>document.querySelector('input').onkeydown=e=>{if(e.key==='Enter')e.preventDefault()};document.querySelector('div').onclick=()=>document.querySelector('button').style.display='block';document.querySelector('button').onclick=()=>parent.postMessage({type:'choose'},'*');</script>'''


def model():
    return [{'skuId': 100+i, 'salePropKey': color+'_'+str(i%2), 'skuPrice': '241.43',
             'skuStock':1000, 'skuPicture':[], 'props':[
                 {'name':'p-1627207','value':i//2,'text':color,'img':'//img.alicdn.com/O1CN01old'+str(i//2)+'_!!123.jpg'},
                 {'name':'p-20509','value':i%2,'text':str(i%2)}]}
            for i,color in enumerate(('黑色','黑色','白色','白色'))]


async def case(browser, root, route, *, cancel=False, wrong=False, keep_old=False, stale=False, other_media=None, delayed_nulls=False, empty=(), missing_batch=False, disabled_batch=False, write_pix=False, html_template=None, panel_fault=None):
    files=[]
    for color in ('白色','黑色'):
        path=root/(color+'.jpg');Image.new('RGB',(8,8)).save(path);files.append(path)
    mat=Precheck('sku_images','ready',files=files,fingerprint=fingerprint_files(files),payload={'colors':['白色','黑色']})
    keys=['O1CN01newwhite_!!123.jpg','O1CN01newblack_!!123.jpg']
    mapping=sku.expected_mapping(ITEM,mat,keys)
    cfg=dict(model=model(),route=route,mapping=mapping,wrongColor=wrong,keepOldFrame=keep_old,otherMedia=other_media,delayedNulls=delayed_nulls)
    cfg['writePix']=write_pix
    cfg['panelFault']=panel_fault
    for row in cfg['model']:
        if write_pix:
            row['props'][0]['pix']='1440x1440'
        if row['props'][0]['text'] in empty:
            row['props'][0]['img']=None
    cfg.update(missingBatch=missing_batch,disabledBatch=disabled_batch)
    context=await browser.new_context(viewport={'width':1440,'height':900})
    async def serve(request):
        from urllib.parse import parse_qs,urlsplit
        url=request.request.url
        if 'sucai-selector-ng' in url:
            color=parse_qs(urlsplit(url).query)['color'][0];entry=mapping[color]
            await request.fulfill(content_type='text/html',body=SELECTOR.replace('NAME',entry['name']).replace('KEY',entry['key']).replace("document.querySelector('div').onclick=()=>document.querySelector('button').style.display='block'", "document.querySelector('div').onclick=()=>parent.postMessage({type:'choose'},'*')" if parse_qs(urlsplit(url).query).get('realTimeSelect')==['true'] else "document.querySelector('div').onclick=()=>document.querySelector('button').style.display='block'"))
        elif 'edit.htm' in url:
            await request.fulfill(content_type='text/html',body=(html_template or HTML).replace('CONFIG',json.dumps(cfg,ensure_ascii=False)))
        else:
            await request.fulfill(status=204,body='')
    await context.route('**/*',serve)
    page=await context.new_page()
    await page.goto('https://item.upload.taobao.com/sell/v2/edit.htm?itemId='+ITEM)
    original_wait=page.wait_for_timeout
    async def local_wait(ms):
        await original_wait(min(ms,30))
    page.wait_for_timeout=local_wait
    async def check():
        if stale:
            await page.evaluate("() => {if(document.querySelector('ul.menu'))document.querySelector('[aria-expanded=\"true\"] img').src='https://img.alicdn.com/O1CN01stale_!!123.jpg'}")
    adapter=sku.SkuImageAdapter(page,ITEM,guard=check)
    baseline=await adapter.read()
    assert baseline['route']==route and len(baseline['colors'])==2 and len(baseline['model'])==4
    assert await page.locator('.next-drawer').count()==0
    if cancel:
        await adapter.prepare(mat,keys)
        await adapter._replace_color('黑色',mapping['黑色'])
        assert await sku.read_current_field(page,'sku')==baseline['model']
        await adapter.cancel()
        assert (await adapter.read())['model']==baseline['model']
    elif panel_fault:
        failures = {'offset':'锚点','wrongMain':'模型图片不一致','duplicateMain':'分区未知或重复',
                    'duplicatePanel':'多个目标浮层','wrongFrame':'选择器参数','bodyMutation':'上身图发生变化',
                    'lateBody':'面板内容发生变化'}
        try:
            await adapter.replace(mat,keys)
        except DriverError as exc:
            assert failures[panel_fault] in str(exc), str(exc)
        else:
            raise AssertionError('unsafe panel accepted: '+panel_fault)
        if panel_fault in ('offset','wrongMain','duplicateMain','duplicatePanel','lateBody'):
            assert await page.evaluate('window.replacementClicks || 0') == 0
        if panel_fault != 'bodyMutation' or route == 'drawer':
            assert await sku.read_current_field(page,'sku') == baseline['model']
    elif wrong or stale or other_media or missing_batch or disabled_batch or keep_old:
        try:
            await adapter.replace(mat,keys)
        except DriverError:
            pass
        else:
            raise AssertionError('unsafe mutation incorrectly accepted')
        assert await page.locator('.next-drawer' if route=='drawer' else '.batch-fill-sku-image-dialog').count()==1
        assert await sku.read_current_field(page,'sku')==baseline['model']
        if stale:
            assert await page.locator('iframe').count()==0
    else:
        assert await adapter.replace(mat,keys)
        result=await adapter.read()
        if delayed_nulls:
            assert all('skuTitle' not in row for row in result['model'])
            await page.evaluate('window.firstSkuVerifyDone=true')
            await page.wait_for_function('window.delayedNullsApplied === true')
            assert await adapter.verify(mat,keys,baseline)
            result=await adapter.read()
            assert all(row.get(field, 'missing') is None for row in result['model']
                       for field in ('skuSpecification','skuTitle','skuUniqueName'))
        assert sku.check_model(baseline['model'],result['model'],{c:v['key'] for c,v in mapping.items()},drawer=route=='drawer',expected_pix={c:v['pix'] for c,v in mapping.items()})
        assert all(not row['skuPicture'] and row['skuStock']==1000 and row['skuPrice']=='241.43' for row in result['model'])
    if keep_old:
        # H1 已要求选择器脱离；仅隐藏但仍挂载的旧 frame 必须阻止继续下一颜色。
        assert await page.locator('iframe').count() == 1
        assert not await page.evaluate('Boolean(window.overlapObserved)')
    await context.close()
    print('PASS',route,'missing-fill-stop' if missing_batch else 'disabled-confirm-stop' if disabled_batch else 'cancel' if cancel else 'wrong-color-stop' if wrong else 'stale-menu-stop' if stale else 'other-media-stop' if other_media else 'delayed-null-final-verify' if delayed_nulls else 'replace', 'retained-frame-stop' if keep_old else '',flush=True)


async def main():
    async def no_external_search_sleep(seconds):
        await asyncio.sleep(0)
    listing._sleep=no_external_search_sleep
    async with async_playwright() as p:
        browser=await p.chromium.launch(channel='msedge' if sys.platform=='win32' else 'chrome',headless=True)
        try:
            with tempfile.TemporaryDirectory(prefix='toolbox-sku-dom-') as temp:
                root=Path(temp)
                await case(browser,root,'inline',write_pix=True)
                await case(browser,root,'drawer',write_pix=True)
                await case(browser,root,'inline',empty=('白色',),write_pix=True)
                await case(browser,root,'inline',empty=('白色',))
                await case(browser,root,'inline',empty=('白色','黑色'))
                await case(browser,root,'drawer',empty=('白色',))
                await case(browser,root,'inline',empty=('白色',),wrong=True)
                await case(browser,root,'inline',empty=('白色',),missing_batch=True)
                await case(browser,root,'inline',empty=('白色',),disabled_batch=True)
                await case(browser,root,'inline',empty=('白色',),other_media='mainImage')
                await case(browser,root,'inline')
                await case(browser,root,'inline',delayed_nulls=True)
                await case(browser,root,'drawer',keep_old=True)
                await case(browser,root,'drawer',cancel=True)
                await case(browser,root,'drawer',wrong=True)
                await case(browser,root,'drawer',stale=True)
                await case(browser,root,'drawer',other_media='mainImage')
                await case(browser,root,'drawer',other_media='detailImage')
        finally:
            await browser.close()

if __name__=='__main__':
    asyncio.run(main())
