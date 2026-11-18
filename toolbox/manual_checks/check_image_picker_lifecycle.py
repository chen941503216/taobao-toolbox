"""Opt-in local Chrome regression for cached image picker frames.

No shop connection, login profile, or injected browser exceptions. Only this
isolated fixture shortens waits. Default pytest never starts this browser.
Run: .venv/bin/python -m toolbox.manual_checks.check_image_picker_lifecycle
"""
import asyncio
import json
import sys
import threading
import argparse
from tempfile import TemporaryDirectory
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image
from playwright.async_api import async_playwright,Keyboard
from toolbox.compat import setup_legacy_paths
setup_legacy_paths()
from toolbox.drivers.image_adapter import ImagePublisherAdapter, append_ledger, md5_of
from toolbox.materials.naming import fingerprint_files
from toolbox.models import Precheck
from task_runner.executors import taobao_list_real as listing

MAIN=r'''<style>
body {margin:40px;font-family:sans-serif;}
.drag-item,.upload-text {display:inline-block;width:90px;height:120px;margin-right:18px;vertical-align:top;background:#eee;}
.drag-item img {width:90px;height:120px;}
iframe {position:fixed;left:40px;top:260px;width:1050px;height:400px;border:1px solid #aaa;}
</style>
<div class="sell-component-info-wrapper-wrap"><div class="sell-component-info-wrapper-label">3:4主图</div><div id="images"><div class="upload-text" onclick="openPicker()">上传图片</div></div></div>
<script>
window.fixtureEvents=[];window.active=null;window.generation=0;
window.delay=Number(new URL(location.href).searchParams.get('delay'));
window.closeEach=new URL(location.href).searchParams.get('close_each')==='1';
window.openPicker=()=>{
 if(active && active.isConnected && active.style.opacity!=='0'){
   active.contentWindow.resetQuery();fixtureEvents.push({kind:'reuse',generation});return;
 }
 const old=active;const frame=document.createElement('iframe');
 const id=++generation;frame.src='/sucai-selector-ng?generation='+id;
 frame.dataset.generation=id;frame.style.zIndex=String(100+id);document.body.append(frame);active=frame;
 fixtureEvents.push({kind:'open',generation:id,old:old?old.dataset.generation:null});
 if(old)setTimeout(()=>{fixtureEvents.push({kind:'detach',generation:Number(old.dataset.generation)});old.remove();},id===2?delay:10);
};
window.pending=null;
window.pick=(generation,index)=>{
 if(new URL(location.href).searchParams.get('confirm')==='1'){
  pending=[generation,index];active.contentWindow.showConfirm();return;
 }
 land(generation,index);
};
window.confirmPick=()=>{if(pending)land(...pending);};
window.land=(generation,index)=>{
 if(!active || Number(active.dataset.generation)!==generation){fixtureEvents.push({kind:'stale_pick',generation,index});return;}
 const tile=document.createElement('div');tile.className='drag-item';tile.dataset.index=index;
 const img=document.createElement('img');img.src='/O1CN01test_!!123.jpg#'+index;
 tile.append(img);document.getElementById('images').insertBefore(tile,document.querySelector('.upload-text'));
 fixtureEvents.push({kind:'selected',generation,index});
 if(closeEach){active.style.opacity='0';active.style.pointerEvents='none';}
 if(document.querySelectorAll('.drag-item').length===5)setTimeout(()=>active.remove(),10);
};
</script>'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass

    def do_GET(self):
        parsed=urlsplit(self.path)
        if parsed.path=='/O1CN01test_!!123.jpg':
            self.send_response(200);self.send_header('Content-Type','image/svg+xml');self.end_headers()
            self.wfile.write(b'<svg xmlns="http://www.w3.org/2000/svg"/>');return
        if parsed.path=='/picturecenter.console.file.query':
            word=parse_qs(parsed.query).get('word',[''])[0]
            self.server.queries.append({'kind':'query','word':word})
            total=sum(1 for name in self.server.names if word and word in name)
            body=json.dumps({'ret':['SUCCESS::调用成功'],'data':{'success':True,'data':{'total':total}}}).encode('utf-8')
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body);return
        if parsed.path=='/sucai-selector-ng':
            generation=int(parse_qs(parsed.query)['generation'][0])
            html='''<style>.PicList_PicturesShow_main-show{display:inline-block;width:170px;height:100px;margin:8px;background:#ddd;vertical-align:top}.tip_title{font-size:12px}</style><input placeholder="搜索图片名称"><div id="grid"></div><script>
            const names=JSON_NAMES;const generation=GENERATION;
            const input=document.querySelector('input');
            function render(word){document.getElementById('grid').innerHTML='';if(!word)return;names.forEach((name,index)=>{if(!name.includes(word))return;const card=document.createElement('div');card.className='PicList_PicturesShow_main-show';const title=document.createElement('span');title.className='tip_title';title.textContent=name;const img=document.createElement('img');img.src='/O1CN01test_!!123.jpg';img.style.width='40px';img.style.height='40px';card.append(title,img);card.onclick=()=>parent.pick(generation,index+1);document.getElementById('grid').append(card);});}
            input.addEventListener('keydown',e=>{if(e.key==='Enter')fetch('/picturecenter.console.file.query?word='+encodeURIComponent(input.value)).then(()=>render(input.value));});
            window.showConfirm=()=>{const b=document.createElement('button');b.textContent='确定（1）';b.onclick=()=>parent.confirmPick();document.body.append(b);};
            window.resetQuery=()=>{input.value='';render('');};
            </script>'''.replace('JSON_NAMES',json.dumps(self.server.names)).replace('GENERATION',str(generation))
        else:
            html=MAIN.replace('3:4主图',self.server.card_label)
        payload=html.encode('utf-8')
        self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)


async def run(output_root):
    files=[]
    for n in range(1,6):
        path=output_root/('material-{}.jpg'.format(n))
        Image.new('RGB',(30,40),(n*30,0,0)).save(path,'JPEG')
        files.append(path)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    original_sleep=listing._sleep
    original_type=Keyboard.type
    async def fixture_sleep(seconds):await asyncio.sleep(min(seconds*0.05,0.1))
    async def fixture_type(keyboard,text,**kwargs):return await original_type(keyboard,text,delay=0)
    results=[]
    try:
        listing._sleep=fixture_sleep
        Keyboard.type=fixture_type
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(channel='chrome',headless=True)
            for label,delay,module,count,close_each in [('continuous_normal',10,'images_34',5,False),('stale_frame_overlap',1500,'images_34',5,True),('confirm_long_image',10,'long_image',1,True)]:
                page=await browser.new_page(viewport={'width':1200,'height':900})
                material=Precheck(module,'ready',files=files[:count],fingerprint=fingerprint_files(files[:count]))
                adapter=ImagePublisherAdapter(page,'1234567890',module,material,output_root/label,log=lambda message:None)
                server.card_label='宝贝长图' if module=='long_image' else '3:4主图'
                server.names=list(adapter.names)
                server.queries=[]
                adapter.ledger_path.parent.mkdir(parents=True,exist_ok=True)
                for name,source in zip(adapter.names,adapter.files):
                    append_ledger({'type':'file','status':'ok','name':name,'md5':md5_of(source),'url':'https://fixture.invalid/O1CN01test_!!123.jpg','via':'response'},adapter.ledger_path)
                await page.goto('http://127.0.0.1:{}/main?delay={}&confirm={}&close_each={}'.format(server.server_port,delay,int(module=='long_image'),int(close_each)))
                errors=[]
                code=ImagePublisherAdapter._upload_card_images.__code__
                def trace(frame,event,arg):
                    if frame.f_code is not code:return None
                    if event=='exception' and arg[0] not in (StopIteration,StopAsyncIteration,GeneratorExit):
                        errors.append({'slot':frame.f_locals.get('j'),'type':arg[0].__name__,'message':str(arg[1]).splitlines()[0]})
                    return trace
                previous_trace = sys.gettrace()
                sys.settrace(trace)
                try:
                    got=await adapter.upload()
                finally:sys.settrace(previous_trace)
                events=await page.evaluate('fixtureEvents')
                selected=[e['index'] for e in events if e['kind']=='selected']
                opens=sum(e['kind']=='open' for e in events)
                queries=list(server.queries)
                results.append({'case':label,'count':got,'selected':selected,'opens':opens,'queries':len(queries),'exceptions':errors,'events':events})
                assert got == count and selected == list(range(1,count+1)), results[-1]
                assert not any(e['kind']=='stale_pick' for e in events), results[-1]
                expected_opens = 1 if (not close_each or count == 1) else count
                assert opens == expected_opens, results[-1]
                if not close_each:
                    assert len(queries) == 1, results[-1]
                await page.close()
            await browser.close()
    finally:
        listing._sleep=original_sleep
        Keyboard.type=original_type
        server.shutdown();server.server_close()
    report={'scope':'local HTML with controlled iframe teardown delays; no shop; native browser exceptions only','results':results}
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,help='Optional JSON evidence file')
    args=parser.parse_args()
    with TemporaryDirectory(prefix='image-picker-check-') as temporary:
        report=asyncio.run(run(Path(temporary)))
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'passed':len(report['results']),'results':[
        {'case':case['case'],'count':case['count'],'selected':case['selected']}
        for case in report['results']]},ensure_ascii=False))


if __name__=='__main__':
    main()
