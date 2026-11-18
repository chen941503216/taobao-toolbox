"""Opt-in offline Chrome check of image deletion menus.

Uses local HTML and an independent headless Chrome. No shop, login profile, or
remote image requests. Default pytest never runs this browser check.

Run: .venv/bin/python -m toolbox.manual_checks.check_image_delete_dom
"""
import asyncio
import json
import argparse
from tempfile import TemporaryDirectory
from pathlib import Path
from toolbox.compat import setup_legacy_paths
setup_legacy_paths()
from task_runner.executors import taobao_list_real as legacy
from toolbox.drivers.image_adapter import ImagePublisherAdapter
from playwright.async_api import async_playwright

HTML=r'''<style>
body { margin:40px; } .sell-component-info-wrapper-wrap {margin:35px 0;}
.drag-item {display:inline-block;width:90px;height:100px;margin-right:18px;}
[aria-haspopup] {width:90px;height:100px;background:#ddd;} img {width:90px;height:100px;}
ul {list-style:none;margin:0;padding:0;width:90px;background:white;z-index:99;}
li {height:36px;} .next-dialog {position:fixed;right:0;top:0;}
</style><script>
(() => {
const labels=['1:1主图','3:4主图','宝贝长图'];
window.deleted=[];window.sticky=false;
window.reset=()=>{
 document.querySelectorAll('ul,.next-dialog,.duplicate').forEach(e=>e.remove());
 document.querySelectorAll('[aria-expanded]').forEach(e=>e.setAttribute('aria-expanded','false'));
};
window.show=(label,index=0,append=false)=>{
 if(!append) reset();
 const card=[...document.querySelectorAll('.sell-component-info-wrapper-wrap')].find(e=>e.dataset.label===label);
 const tile=card.querySelectorAll('.drag-item')[index];
 const trigger=tile.querySelector('[aria-haspopup]'); trigger.setAttribute('aria-expanded','true');
 const r=trigger.getBoundingClientRect();const menu=document.createElement('ul');
 menu.className='sell-component-material-item-media-operator';menu.style.cssText=`position:absolute;left:${r.left}px;top:${r.bottom+6}px`;
 const li=document.createElement('li');li.textContent='删除';menu.append(li);
 li.onclick=()=>{deleted.push(label);tile.remove();reset();}; document.body.append(menu);
};
document.addEventListener('DOMContentLoaded',()=>{
 for(const [group,label] of labels.entries()) {
  const w=document.createElement('div');w.className='sell-component-info-wrapper-wrap';w.dataset.label=label;
  const lab=document.createElement('div');lab.className='sell-component-info-wrapper-label';lab.textContent=' * '+label;w.append(lab);
  for(let i=0;i<(group===2?1:5);i++) {
   const tile=document.createElement('div');tile.className='drag-item';
   const t=document.createElement('div');t.setAttribute('aria-haspopup','true');t.setAttribute('aria-expanded','false');
   const img=document.createElement('img');img.setAttribute('src','data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg"/>#'+group+'-'+i);
   t.append(img);tile.append(t);w.append(tile);t.addEventListener('mouseenter',()=>{if(!sticky)show(label,[...w.querySelectorAll('.drag-item')].indexOf(tile));});
  }document.body.append(w);
 }
});
document.addEventListener('mousemove',e=>{if(e.clientX===0&&e.clientY===0){sticky=false;reset();}});
})();
</script>'''

async def run():
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='chrome',headless=True)
        page=await browser.new_page(viewport={'width':1200,'height':1000})
        await page.set_content(HTML)
        sources=(await page.evaluate(legacy.CARD_IMAGE_SOURCES_JS))['1:1主图']
        cases=[
            ('current-first',"show('1:1主图')",True),
            ('stale-portrait',"show('3:4主图',4)",False),
            ('two-visible',"show('3:4主图',4);show('1:1主图',0,true)",False),
            ('hidden-stale',"show('3:4主图',4);document.querySelector('ul').style.display='none';document.querySelector('[aria-expanded=true]').setAttribute('aria-expanded','false');show('1:1主图',0,true)",True),
            ('wrong-slot',"show('1:1主图',1)",False),
            ('wrong-position',"show('1:1主图');document.querySelector('ul').style.left='900px'",False),
            ('old-dialog',"show('1:1主图');let d=document.createElement('div');d.className='next-dialog';d.textContent='other dialog';document.body.append(d)",False),
            ('hidden-dialog',"show('1:1主图');let d=document.createElement('div');d.className='next-dialog';d.style.display='none';document.body.append(d)",True),
            ('duplicate-delete',"show('1:1主图');document.querySelector('ul').append(document.querySelector('li').cloneNode(true))",False),
            ('duplicate-card',"show('1:1主图');let c=document.querySelector('.sell-component-info-wrapper-wrap').cloneNode(true);c.classList.add('duplicate');document.body.append(c)",False),
        ]
        results=[]
        for name,setup,expected in cases:
            await page.evaluate('() => {'+setup+'}')
            handle=await page.evaluate_handle(legacy.CARD_DELETE_MENU_JS,{'label':'1:1主图','sources':sources})
            actual=handle.as_element() is not None
            await handle.dispose()
            assert actual==expected,(name,actual,expected)
            results.append(name)
        await page.set_content(HTML)
        before=await page.evaluate(legacy.CARD_IMAGE_SOURCES_JS)
        await page.evaluate("show('3:4主图',4);sticky=true")
        async def no_wait(seconds): pass
        original_sleep = legacy._sleep
        try:
            # Only this local HTML fixture uses virtual waits. Real runs keep all pacing.
            legacy._sleep = no_wait
            with TemporaryDirectory(prefix='toolbox-image-dom-') as directory:
                adapter = ImagePublisherAdapter(page, '1099824357325', 'images_11', output_dir=Path(directory))
                assert await adapter._clear_card('1:1主图')
        finally:
            legacy._sleep = original_sleep
        after=await page.evaluate(legacy.CARD_IMAGE_SOURCES_JS)
        assert after['1:1主图']==[]
        assert after['3:4主图']==before['3:4主图']
        assert after['宝贝长图']==before['宝贝长图']
        assert await page.evaluate('deleted')==['1:1主图']*5
        results.append('complete-clear-preserves-other-cards')
        await browser.close()
        report={'passed':len(results),'cases':results,'scope':'local HTML only; no shop connection'}
        return report

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='Optional local JSON evidence file')
    args = parser.parse_args(argv)
    report = asyncio.run(run())
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False), flush=True)

if __name__ == '__main__':
    main()

