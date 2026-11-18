"""新旧控件混合本地DOM演练；全请求路由本地，不连接店铺。"""
import asyncio
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from _sku_adapter_browser_check import HTML, case, async_playwright, listing

PANEL_JS = r'''
const directRows = colorRows;
colorRows = function(element, values) {
 directRows(element, values);
 // 仅白色用新面板，黑色保留原路径，证明逐颜色识别而非按店铺固定。
 const row=[...element.querySelectorAll('.sell-color-item-wrap')].find(r=>r.querySelector('input').value==='白色');
 const container=row.querySelector('.sell-color-option-image-upload');
 const src=colors(values)['白色'];
 container.innerHTML='<div class="sell-color-option-image-entry" aria-haspopup="true" aria-expanded="false"><img style="width:32px;height:32px" src="'+src+'"><span class="image-count-badge">1</span></div>';
 container.querySelector('.sell-color-option-image-entry').onmouseenter=e=>openPanel(e.currentTarget);
};
let panelBody='//img.alicdn.com/O1CN01body_!!123.jpg';
function openPanel(entry){
 document.querySelectorAll('.sell-color-option-image-dropdown').forEach(e=>e.remove());
 entry.setAttribute('aria-expanded','true');
 const box=entry.getBoundingClientRect(), d=document.createElement('div');
 d.className='sell-color-option-image-dropdown';d.style.cssText='position:fixed;background:white;z-index:15;width:456px;height:250px';
 d.style.left=(box.left+(cfg.panelFault==='offset'?160:0))+'px';d.style.top=box.bottom+'px';
 const img=cfg.panelFault==='wrongMain'?'//img.alicdn.com/O1CN01wrong_!!123.jpg':entry.querySelector('img').getAttribute('src');
 const main='<div class="dropdown-section"><div class="dropdown-section-title">主图 1/1</div><div class="dropdown-section-images"><div class="dropdown-image-item has-image"><div aria-haspopup="true" aria-expanded="false"><img class="image-item" src="'+img+'"></div></div></div></div>';
 const body='<div class="dropdown-section"><div class="dropdown-section-title">上身图 1/5</div><div class="dropdown-section-images"><div class="dropdown-image-item"><img style="width:30px;height:30px" src="'+panelBody+'"></div>'+Array(4).fill('<div class="dropdown-image-item"><div class="dropdown-image-item-empty">添加</div></div>').join('')+'</div></div>';
 d.innerHTML=body+main+(cfg.panelFault==='duplicateMain'?main:'');document.body.appendChild(d);
 const mainImage=d.querySelector('.has-image img');
 mainImage.onmouseenter=()=>{
   mainImage.parentElement.setAttribute('aria-expanded','true');
   document.querySelectorAll('ul.menu').forEach(e=>e.remove());
   const b=mainImage.getBoundingClientRect(),m=document.createElement('ul');m.className='menu sell-component-material-item-media-operator';m.style.left=(b.x+b.width/2-50)+'px';m.style.top=(b.y+b.height)+'px';m.innerHTML='<button role="menuitem">替换</button>';document.body.appendChild(m);
   if(cfg.panelFault==='lateBody')d.querySelector('.dropdown-section img').src='//img.alicdn.com/O1CN01bodyLate_!!123.jpg';
   m.querySelector('button').onclick=()=>{
     window.replacementClicks=(window.replacementClicks||0)+1;window.panelColor='白色';
     const f=document.createElement('iframe');f.name=cfg.panelFault==='wrongFrame'?'salePropsDropdownBody':'salePropsDropdownMain';
     f.src='https://fixture.test/sucai-selector-ng/index?type=pic&max=1&realtime=true&realTimeSelect=false&needClose=false&color='+encodeURIComponent('白色');document.body.appendChild(f);m.remove();
   };
 };
 if(cfg.panelFault==='duplicatePanel')document.body.appendChild(d.cloneNode(true));
}
window.addEventListener('message',e=>{
 if(e.data.type==='choose'&&window.panelColor){
   if(cfg.panelFault==='bodyMutation')panelBody='//img.alicdn.com/O1CN01bodyChanged_!!123.jpg';
   document.querySelectorAll('.sell-color-option-image-dropdown').forEach(e=>e.remove());window.panelColor=null;
 }
});
'''
# 在原监听器前设置其闭包 target，复用旧夹具的精确回填/字段保护。
PANEL_JS=PANEL_JS.replace("window.panelColor='白色';", "window.panelColor='白色';target='白色';")
NEW_HTML=HTML.replace("table();if(cfg.route==='inline')",PANEL_JS+"\ntable();if(cfg.route==='inline')")
CLOSING_HTML=(NEW_HTML
    .replace("function openPanel(entry){",
             "function openPanel(entry){if(document.querySelector('.sell-color-option-image-dropdown.expandOutUp'))return;")
    .replace("document.querySelectorAll('.sell-color-option-image-dropdown').forEach(e=>e.remove());window.panelColor=null;",
             "document.querySelectorAll('.sell-color-option-image-dropdown').forEach(d=>{d.className+=' expandOutUp fadeOutUpSmall';setTimeout(()=>d.remove(),250);});document.querySelectorAll('.sell-color-option-image-entry').forEach(en=>en.setAttribute('aria-expanded','false'));window.panelColor=null;"))

async def main():
 async def sleep(seconds):await asyncio.sleep(0)
 listing._sleep=sleep
 async with async_playwright() as p:
  browser=await p.chromium.launch(channel='msedge' if sys.platform=='win32' else 'chrome',headless=True)
  try:
   with tempfile.TemporaryDirectory(prefix='sku-panel-local-') as temp:
    for route in ('inline','drawer'):
     await case(browser,Path(temp),route,write_pix=True,html_template=NEW_HTML)
     await case(browser,Path(temp),route,write_pix=True,html_template=CLOSING_HTML)
     print('PASS panel closingAnimation',route,flush=True)
     for fault in ('offset','wrongMain','duplicateMain','duplicatePanel','wrongFrame','bodyMutation','lateBody'):
      await case(browser,Path(temp),route,write_pix=True,html_template=NEW_HTML,panel_fault=fault)
      print('PASS panel protection',route,fault,flush=True)
  finally:await browser.close()
 print('PANEL CASES PASSED')

if __name__=='__main__':asyncio.run(main())
