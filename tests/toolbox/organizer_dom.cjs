// Standard Node only. Minimal DOM implements real tree/event semantics used by app.js;
// innerHTML intentionally throws so malicious API strings cannot become markup.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
class Element {
  constructor(tag='div') { this.tagName=tag.toUpperCase();this.children=[];this.listeners={};this.dataset={};this.className='';this.value='';this._text='';this.checked=false; }
  set textContent(value) { this._text=String(value);this.children=[]; }
  get textContent() { return this._text+this.children.map(c=>c.textContent).join(''); }
  set innerHTML(value) { throw new Error('Unsafe HTML sink'); }
  appendChild(child) { this.children.push(child);return child; }
  replaceChildren(...children) { this.children=children;this._text=''; }
  addEventListener(name,fn) { this.listeners[name]=fn; }
  setAttribute(name,value) { this[name]=value; }
  get classList() { return {add:(name)=>{this.className+=' '+name;},contains:(name)=>this.className.split(' ').includes(name)}; }
}
function walk(element) { return [element,...element.children.flatMap(walk)]; }
function find(element,predicate) { return walk(element).find(predicate); }
function button(element,text) { const node=find(element,e=>e.tagName==='BUTTON'&&e.textContent===text);assert.ok(node,`Button ${text} exists`);return node; }
const ids={};['space','root','write-state','message','items','workspace','search','filter','refresh','catalog-file','catalog-sync','sync-tasks'].forEach(id=>ids[id]=new Element());ids.filter.value='all';
const attack='<img src=x onerror=alert(1)>';
function info(name) { return {name,relpath:'详情图/'+name,url:'/image?path='+encodeURIComponent(name),width:100,height:150,format:'JPEG',bytes:300,ratio_ok:true}; }
const modules={};['images_34','images_11','long_image','video','detail','sku_images','size_chart'].forEach(name=>modules[name]={status:'no_material',reasons:[],files:[],ordered_files:[],disabled_files:[],untracked_files:[],warnings:[]});
modules.detail={...modules.detail,status:'ready',files:['a.jpg','b.jpg','c.jpg',attack].map(info),ordered_files:['a.jpg','b.jpg','c.jpg'],disabled_files:[attack]};
const row={folder_name:attack,bound:false,item_id:'',note:attack,catalog_match:{title:attack,colors:[attack]},candidates:[],loose_files:[],loose_count:0,png_count:0,untracked_count:0,modules};
const state={space_name:attack,root:'/tmp/materials',scope:'scope-a',csrf_token:'csrf',write_locked:false,items:[row]};
const requests=[];
const context=vm.createContext({document:{getElementById:id=>ids[id],createElement:tag=>new Element(tag)},window:{addEventListener(){}},confirm:()=>true,
  fetch:async(url,options)=>{requests.push([url,options]);return {ok:true,json:async()=>state};},console});
vm.runInContext(fs.readFileSync(process.argv[2],'utf8'),context);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  await tick();
  assert.equal(ids.space.textContent,attack);
  assert.ok(ids.items.textContent.includes(attack));
  const itemButton=find(ids.items,e=>e.tagName==='BUTTON');await itemButton.listeners.click();await tick();
  const detail=find(ids.workspace,e=>e.tagName==='SECTION'&&e.textContent.includes('05　详情图分屏工作台'));
  const grid=find(detail,e=>e.className==='grid');
  const phone=find(detail,e=>e.className==='phone');
  const names=()=>phone.children.map(n=>n.alt);
  assert.deepEqual(names(),['a.jpg','b.jpg','c.jpg']);
  // Shift selects a contiguous range, then drag the whole group ahead of the first slice.
  let cards=grid.children;
  cards[1].listeners.click({target:cards[1]});
  cards=grid.children;cards[2].listeners.click({target:cards[2],shiftKey:true});
  cards=grid.children;
  let dragged='';const dataTransfer={setData:(type,value)=>dragged=value,getData:()=>dragged};
  cards[1].listeners.dragstart({dataTransfer});
  cards[0].listeners.drop({preventDefault(){},stopPropagation(){},dataTransfer});
  assert.deepEqual(names(),['b.jpg','c.jpg','a.jpg']);
  await button(grid.children[1],'设为首图').listeners.click();await tick();
  assert.deepEqual(names(),['c.jpg','b.jpg','a.jpg']);
  await button(grid.children[0],'禁用').listeners.click();await tick();
  assert.deepEqual(names(),['b.jpg','a.jpg']);
  const disabledCard=find(detail,e=>e.classList.contains('disabled')&&e.textContent.includes('c.jpg'));
  await button(disabledCard,'启用并排到末尾').listeners.click();await tick();
  assert.deepEqual(names(),['b.jpg','a.jpg','c.jpg']);
  // Save carries complete enable/disable lists and a scope fence; uses only local URLs.
  await button(detail,'保存顺序（零改名）').listeners.click();await tick();
  const write=requests.find(([url])=>url==='/api/order');assert.ok(write);
  const payload=JSON.parse(write[1].body);
  assert.deepEqual(payload.ordered_files,['b.jpg','a.jpg','c.jpg']);
  assert.deepEqual(payload.disabled_files,[attack]);assert.equal(payload.scope,'scope-a');
  assert.equal(write[1].headers['X-Organizer-Token'],'csrf');
  assert.ok(requests.every(([url])=>url.startsWith('/api/')));
  const css=fs.readFileSync(process.argv[3],'utf8');
  assert.match(css,/\.phone\{width:375px/);assert.match(css,/\.phone img\{display:block;width:100%;height:auto;margin:0;padding:0;border:0/);
  // Filter and search show only intended navigation rows without parsing HTML.
  ids.filter.value='ready';ids.filter.listeners.change();assert.equal(ids.items.children.length,0);
  ids.filter.value='all';ids.filter.listeners.change();ids.search.value='not-found';ids.search.listeners.input();assert.equal(ids.items.children.length,0);
  // Web 只提取截图；三态指引和预览均保留，表格审核归桌面。
  const chart=find(ids.workspace,e=>e.tagName==='SECTION'&&e.textContent.includes('07　提取尺码截图'));
  assert.ok(chart.textContent.includes('审核尺码'));
  assert.ok(!walk(chart).some(e=>e.tagName==='TABLE'));
  assert.ok(!walk(chart).some(e=>e.tagName==='BUTTON'&&/OCR|审核通过/.test(e.textContent)));
  const source=fs.readFileSync(process.argv[2],'utf8');
  assert.ok(!/renderReview|review_save|api\('recognize'/.test(source));
  for (const status of ['无截图','已提取，待回桌面端「审核尺码」识别确认','桌面端已审核通过']) {
    modules.size_chart.review_status=status;
    modules.size_chart.files=[info('尺码表.png')];
    vm.runInContext('renderItem()',context);
    assert.ok(ids.workspace.textContent.includes(status));
    assert.ok(walk(ids.workspace).some(e=>e.tagName==='IMG'&&e.alt==='尺码表.png'));
  }
  console.log('organizer DOM contract passed: text escaping, Shift multiselect, drag group, first image, enable/disable, preview, scoped save, filters');
})().catch(error=>{console.error(error);process.exitCode=1;});
