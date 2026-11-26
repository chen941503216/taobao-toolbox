// Standard Node only. Tree/event fixture with an intentional unsafe-sink trap.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const scriptPath = process.argv[2] || path.resolve(__dirname, '../../toolbox/organizer/static/app.js');
const cssPath = process.argv[3] || path.join(path.dirname(scriptPath), 'app.css');
class Element {
  constructor(tag = 'div') { this.tagName = tag.toUpperCase(); this.children = []; this.listeners = {}; this.dataset = {}; this.style = {}; this.className = ''; this.value = ''; this._text = ''; this.checked = false; this.scrollTop = 0; this.hidden = false; this.open = false; this.files = []; this.rect = {left:0,top:0,width:200,height:300}; }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  set innerHTML(value) { throw new Error('Unsafe HTML sink'); }
  appendChild(child) { this.children.push(child); child.parentNode = this; return child; }
  replaceChildren(...children) { this.children = []; this._text = ''; children.forEach(child => this.appendChild(child)); }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  removeEventListener(name, fn) { this.listeners[name] = (this.listeners[name] || []).filter(listener => listener !== fn); }
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
  get classList() { const self = this; return {add:(...names) => { self.className = [...new Set([...self.className.split(' ').filter(Boolean), ...names])].join(' '); },remove:(...names) => { self.className = self.className.split(' ').filter(n => !names.includes(n)).join(' '); },contains:name => self.className.split(' ').includes(name)}; }
  querySelectorAll(selector) { return walk(this).slice(1).filter(n => matches(n, selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  getBoundingClientRect() { return this.rect; }
  scrollIntoView() { this.scrolled = true; }
  showModal() { this.open = true; }
  close() { this.open = false; return this.fire('close'); }
  click() { this.clicked = true; if (!this.disabled) return this.fire('click'); }
  fire(type, args = {}) { const event = {target:this,preventDefault(){this.prevented = true;},stopPropagation(){},...args}; return Promise.all((this.listeners[type] || []).map(fn => fn(event))); }
}
function matches(n, selector) {
  if (selector === 'dialog[open]') return n.tagName === 'DIALOG' && n.open;
  if (selector.startsWith('[data-')) { const name = selector.slice(6,-1).replace(/-([a-z])/g,(_, c) => c.toUpperCase()); return n.dataset[name] !== undefined; }
  if (selector.startsWith('.')) return n.classList.contains(selector.slice(1));
  return n.tagName === selector.toUpperCase();
}
function walk(n) { return [n,...n.children.flatMap(walk)]; }
function find(n, predicate) { return walk(n).find(predicate); }
function byClass(n, name) { const result = find(n, e => e.classList.contains(name)); assert.ok(result, 'class ' + name); return result; }
function btn(n, text) { const result = find(n, e => e.tagName === 'BUTTON' && e.textContent === text); assert.ok(result, 'button ' + text); return result; }
const tick = () => new Promise(resolve => setImmediate(resolve));
const clone = value => JSON.parse(JSON.stringify(value));
const attack = '<img src=x onerror=alert(1)>';
function info(name, module = 'detail', extra = {}) { return {name,relpath:(module === 'detail' ? '详情图/' : '主图1x1/') + name,url:'/image?path=' + encodeURIComponent(name) + '&v=1',width:100,height:150,format:'JPEG',bytes:300,ratio_ok:true,...extra}; }
function item(name, revision) {
  const modules = {};
  ['images_34','images_11','long_image','video','detail','sku_images','size_chart'].forEach(module => { modules[module] = {status:'no_material',reasons:[],warnings:[],files:[],ordered_files:[],disabled_files:[],untracked_files:[],accepted_files:[],over_99_limit:false}; });
  modules.images_11 = {...modules.images_11,status:'ready',files:[info('main.jpg','images_11')],ordered_files:['main.jpg'],accepted_files:['main.jpg']};
  modules.detail = {...modules.detail,status:'ready',files:[info('a.jpg'),info('tall.jpg','detail',{too_tall:true}),info('b.jpg'),info('c.jpg'),info(attack)],ordered_files:['a.jpg','tall.jpg','b.jpg','c.jpg'],disabled_files:[attack],accepted_files:['a.jpg','b.jpg','c.jpg']};
  modules.size_chart.review_status = '无截图';
  modules.size_chart.chart_summary = null;
  return {folder_name:name,revision,bound:true,item_id:name,note:attack,catalog_match:{title:attack,colors:['黑/白','黑色','RED','red','CON','点.']},candidates:[],loose_files:[],loose_count:0,png_count:0,untracked_count:0,modules};
}
const ids = {};
const html = fs.readFileSync(path.join(path.dirname(scriptPath), 'index.html'),'utf8');
for (const [,tag,id] of html.matchAll(/<([a-z]+)[^>]*\bid="([^"]+)"/g)) ids[id] = new Element(tag);
for (const value of ['all','draft','invalid','ready']) { const option = new Element('option'); option.value = value; ids.filter.appendChild(option); }
ids.filter.value = 'all'; ids['crop-confirm'].disabled = true; ids['chart-review-approve'].disabled = true;
const backend = {space_name:attack,root:'/tmp/materials',scope:'scope-a',csrf_token:'csrf',write_locked:false,catalog_count:12,rollback_conflicts:[],active_uploads:[],items:[item('款A','rev-1'),item('款B','rev-b1')]};
const requests = [], confirms = [], sessions = new Map(); let orderGate = null, failOrder = false, failBatch = null, failUploadStatus = 400, rev = 1;
let bindGate = null, failBind = false, approveGate = null, failChartConflict = false, onBatchBind = null, onBatchConvert = null, failNextRefresh = false, convertReusedOverride = 0;
function currentBackend(body) { const row = backend.items.find(r => r.folder_name === body.folder_name); assert.ok(row, 'frozen folder exists'); return row; }
let stateError = 0, imageError = '';
function response(result, status = 200, studio = false) {
  return {ok:status === 200,status,headers:{get: name => studio && name === 'X-Studio-Console' ? '/console' : null},
    json:async () => clone(result)};
}
const scopeFromImage = src => new URL(src, 'http://local').searchParams.get('scope');
const windows = new Element('window');
const context = vm.createContext({document:{getElementById:id => ids[id] || find(ids.workspace,e => e.id === id), createElement:tag => new Element(tag),querySelector:selector => Object.values(ids).find(n => matches(n,selector)) || null},window:windows,confirm:text => { confirms.push(text); return true; },console,Uint8Array,btoa:raw => Buffer.from(raw,'binary').toString('base64'),
  fetch:async (url,options = {}) => {
    const body = options.body && JSON.parse(options.body); requests.push({url,options,body});
    if (url === '/api/state' || url === '/api/state?fast=1') {
      if (failNextRefresh) { failNextRefresh = false; return Promise.reject(new Error('刷新同步失败')); }
      if (stateError) return response({error:'请先选择素材根目录'}, stateError, true);
      return response(backend, 200, Boolean(backend.console_url));
    }
    if (url.startsWith('/image?')) {
      if (imageError) return response({error:imageError}, 400);
      return response({}, scopeFromImage(url) === backend.scope ? 200 : 409);
    }
    if (url.startsWith('/api/item?')) { const name = new URL('http://local' + url).searchParams.get('folder_name'); return response(backend.items.find(r => r.folder_name === name)); }
    if (url.includes('catalog_search')) return response([]);
    if (url === '/api/size-chart/candidates') return response([info('b.jpg','detail',{hit_words:['尺码']})]);
    if (url === '/api/clear_conflict') { backend.rollback_conflicts = []; return response({cleared:['款A']}); }
    if (!body) throw new Error('Unexpected GET ' + url);
    assert.equal(body.scope,'scope-a'); assert.equal(options.headers['X-Organizer-Token'],'csrf');
    if (url === '/api/batch_auto_organize') return response({organized_count:1,total_count:2,organized_folders:['款B']});
    if (url === '/api/batch_bind') { const res = {bound_count:1,skipped_count:0,bound:[{from:'草稿',to:'1234_草稿',item_id:'1234'}]}; if (onBatchBind) { const fn = onBatchBind; onBatchBind = null; fn(); } return response(res); }
    if (url === '/api/batch_convert_pngs') {
      const reused = convertReusedOverride; convertReusedOverride = 0;
      if (onBatchConvert) { const fn = onBatchConvert; onBatchConvert = null; fn(); }
      backend.items.forEach(it => { it.png_count = 0; });
      return response({converted_count:1,total_pngs:reused ? 0 : 3,reused_pngs:reused,converted_folders:['款B'],skipped_folders:[],errors:[]});
    }
    if (url === '/api/sync_tasks') return response({imported:backend.items.filter(r=>r.bound).length,unreviewed_chart_ids:['123456789001'],errors:[]});
    if (url === '/api/sync_live_skus') {
      if (body.folder_name) {
        const liveRow = currentBackend(body);
        liveRow.catalog_match.colors = ['香槟金','星空灰'];
        liveRow.modules.sku_images.colors = ['香槟金','星空灰'];
        liveRow.modules.sku_images.catalog_colors = ['香槟金','星空灰'];
        liveRow.modules.sku_images.has_custom_targets = false;
        return response({mode:'single',shop_name:'测试店',synced_count:1,skipped_count:0,total_bound:1,synced:[{folder_name:liveRow.folder_name,item_id:liveRow.item_id,title:'live',colors:['香槟金','星空灰']}],warnings:[],stopped_error:'',already_complete:false});
      }
      return response({mode:'batch',shop_name:'测试店',synced_count:1,skipped_count:1,total_bound:2,synced:[{folder_name:'款B',item_id:'款B',title:'live',colors:['香槟金','星空灰']}],warnings:[],stopped_error:'',already_complete:false});
    }
    if (url === '/api/detail/split-preview') {
      assert.equal(body.target_file, 'tall.jpg');
      return response({filename:'tall.jpg', url:'/image?path=tall.jpg', width:100, height:300,
        too_tall:true, can_auto_split:false, mode:'uniform_fallback', cuts:[150], segment_heights:[150,150]});
    }
    if (url === '/api/size-chart/ocr') {
      const r = currentBackend(body);
      const fromSaved = !!r._savedProcessing && !body.force_ocr;
      const proc = fromSaved ? clone(r._savedProcessing) : {version: 1, crop_box: null, weight_jin_to_kg: !!body.weight_jin_to_kg};
      return response({
        folder_name: r.folder_name, screenshot_name: '尺码表.png', screenshot_url: '/image?path=chart.png&v=1',
        screenshot_sha256: 'sha-chart-1',
        review_identity: {sha256: r._reviewSha || null},
        headers: ['尺寸', '体重'],
        rows: proc.weight_jin_to_kg ? [['S', '45-50'], ['M', '50-55']] : [['S', '90-100'], ['M', attack]],
        suspicious_cells: [[1, 1]], approved: r.modules.size_chart.status === 'ready', from_saved: fromSaved,
        processing: proc,
      });
    }
    const row = currentBackend(body);
    if (url === '/api/upload_abort') { sessions.delete(body.batch_id); return response({aborted:true}); }
    assert.equal(typeof body.expected_revision,'string'); assert.ok(body.op_id);
    if (url === '/api/order' && orderGate) { const gate = orderGate; orderGate = null; await gate; }
    if (url === '/api/order' && failOrder) { failOrder = false; row.revision = 'external-revision'; return response({error:'素材版本已改变'},409); }
    if (url === '/api/bind' && bindGate) { const gate = bindGate; bindGate = null; await gate; }
    if (url === '/api/bind' && failBind) { failBind = false; return response({error:'宝贝 ID 已绑定其他目录'},400); }
    assert.equal(body.expected_revision,row.revision, 'predecessor revision inherited');
    if (url === '/api/order') {
      const m = row.modules[body.module]; assert.equal(new Set([...body.ordered_files,...body.disabled_files]).size,m.files.length); m.ordered_files = [...body.ordered_files]; m.disabled_files = [...body.disabled_files]; m.untracked_files = []; m.accepted_files = m.ordered_files.filter(name => !m.files.find(f => f.name === name).too_tall); m.status = 'ready'; m.warnings = []; m.reasons = [];
    } else if (url === '/api/clear') { const m = row.modules[body.module]; m.files = []; m.ordered_files = []; m.disabled_files = []; m.accepted_files = []; m.status = 'no_material'; }
    else if (url === '/api/upload') {
      if (body.batch_index === failBatch) { failBatch = null; return response({error:'图片校验或写锁失败'},failUploadStatus); }
      if (body.batch_total > 1) { const files = sessions.get(body.batch_id) || []; files.push(...body.files); sessions.set(body.batch_id,files); if (body.batch_index < body.batch_total - 1) return response({staged:true,revision:row.revision}); body.files = files; sessions.delete(body.batch_id); }
      const m = row.modules[body.module];
      if (body.color_name) { m.files = [info(body.color_name + '.jpg','sku_images',{color_name:body.color_name})]; }
      else if (body.mode === 'replace') { const old = m.files.find(n => n.name === body.target_file); old.url += '_new'; }
      else { const names = body.files.map(f => f.filename); m.files.push(...names.map(n => info(n))); const at = body.mode === 'insert' ? m.ordered_files.indexOf(body.before_file) : m.ordered_files.length; m.ordered_files.splice(at,0,...names); m.accepted_files = m.ordered_files.filter(n => !m.files.find(f => f.name === n).too_tall); }
    } else if (url === '/api/sku') {
      const m = row.modules.sku_images;
      body.mappings.forEach(mp => { m.files = m.files.filter(f => f.color_name !== mp.color_name); m.files.push(info(mp.color_name + '.jpg', 'sku_images', {color_name: mp.color_name})); });
      m.status = 'ready';
    } else if (url === '/api/sku_targets') {
      const m = row.modules.sku_images;
      if (body.reset_to_catalog) { m.has_custom_targets = false; m.colors = [...((row.catalog_match || {}).colors || [])]; }
      else { m.catalog_colors = m.catalog_colors || [...((row.catalog_match || {}).colors || [])]; m.colors = [...body.colors]; m.has_custom_targets = true; }
    } else if (url === '/api/place') {
      body.assignments.forEach(a => {
        const name = a.relpath.split('/').pop(), m = row.modules[a.target_module];
        if (a.target_module === 'long_image') {
          if (a.replace && m.files.length) { row.candidate_pool.long_image = [...(row.candidate_pool.long_image || []), info(m.files[0].name, 'long_image', {relpath:'备选/' + m.files[0].name, source_folder:'备选'})]; }
          m.files = [info('长图.jpg', 'long_image')]; m.status = 'ready';
        } else if (a.replace_file) {
          const idx = m.ordered_files.indexOf(a.replace_file); assert.ok(idx >= 0);
          m.files = m.files.filter(f => f.name !== a.replace_file);
          m.files.push(info(name, a.target_module));
          m.ordered_files[idx] = name;
          m.accepted_files = [...m.ordered_files];
          row.candidate_pool[a.target_module] = [...(row.candidate_pool[a.target_module] || []), info(a.replace_file, a.target_module, {relpath:'备选/' + a.replace_file, source_folder:'备选'})];
          m.status = 'ready';
        } else { m.files.push(info(name, a.target_module)); m.ordered_files.push(name); m.accepted_files.push(name); m.status = 'ready'; }
        if (row.candidate_pool && Array.isArray(row.candidate_pool[a.target_module])) row.candidate_pool[a.target_module] = row.candidate_pool[a.target_module].filter(c => c.relpath !== a.relpath);
      });
    } else if (url === '/api/bind') { row.item_id = body.item_id; row.note = body.note; row.bound = true; }
    else if (url === '/api/convert') { row.png_count = 0; }
    else if (url === '/api/auto_organize') { /* mock keeps row */ }
    else if (url === '/api/detail/split-tall') {
      if (!body.allow_fallback) return response({...row, split_summary:{split_count:0, generated_count:0,
        split_files:[], unsplit_files:[{name:'tall.jpg', reason:'未检出可用通栏白边'}]}});
      assert.deepEqual(body.files, ['tall.jpg']);
      assert.deepEqual(body.custom_cuts, [150]);
      row.modules.detail = {...row.modules.detail, undoable_splits:[{split_id:'split-1'}]};
      return response({...row, split_summary:{split_count:1, generated_count:2,
        split_files:['tall.jpg'], unsplit_files:[]}});
    }
    else if (url === '/api/detail/undo-split') {
      assert.equal(body.split_id, 'split-1');
      row.modules.detail.undoable_splits = [];
    }
    else if (url === '/api/size-chart/extract') { row.modules.size_chart.files = [info('尺码表.png')]; row.modules.size_chart.status = 'invalid'; row.modules.size_chart.review_status = '待审核尺码表'; row.modules.size_chart.chart_summary = null; }
    else if (url === '/api/size-chart/approve') {
      if (approveGate) { const gate = approveGate; approveGate = null; await gate; }
      if (failChartConflict) { failChartConflict = false; row._reviewSha = 'external-chart-sha'; row.revision = 'external-chart-rev'; return response({error:'磁盘审核身份已变化'}, 409); }
      assert.equal(body.screenshot_sha256, 'sha-chart-1');
      assert.deepEqual(body.review_identity, {sha256: row._reviewSha || null});
      row._reviewSha = 'chart-sha-' + (++rev);
      row._savedProcessing = body.processing ? clone(body.processing) : null;
      row.modules.size_chart.status = 'ready'; row.modules.size_chart.review_status = '已审核通过'; row.modules.size_chart.reasons = [];
      row.modules.size_chart.chart_summary = {headers: body.headers, row_count: body.rows.length, sizes: body.rows.map(r => r[0])};
    }
    else if (url === '/api/renumber') { /* fixture keeps names */ }
    else throw new Error('Unexpected write ' + url);
    row.revision = 'rev-' + (++rev); return response(row);
  }});
const source = fs.readFileSync(scriptPath,'utf8'); vm.runInContext(source,context);
const evaluate = code => vm.runInContext(code,context);
async function idle() { for (let i = 0; i < 40; i++) { await tick(); if (!evaluate('queue.length || pumping')) return; } throw new Error('queue did not settle'); }
async function assertCompositionEnterIgnored(field, endpoint) {
  const value = field.value;
  for (const composition of [{isComposing:true,keyCode:13}, {isComposing:false,keyCode:229}]) {
    const before = requests.length;
    let prevented = false;
    await field.fire('keydown',{key:'Enter',...composition,preventDefault(){prevented = true;}});
    await idle();
    assert.ok(!requests.slice(before).some(({url}) => url.split('?')[0] === endpoint),
      `${endpoint} ignores Enter during composition (${JSON.stringify(composition)})`);
    assert.equal(field.value,value);
    assert.equal(prevented,false,'allow the input method to commit its composition');
  }
}
function sidebarRow(folder) {
  const row = ids.items.children.find(node => node.dataset.folder === folder);
  assert.ok(row, 'sidebar row ' + folder);
  return row;
}
function selectSidebar(row) { return byClass(row, 'item-select').click(); }
function moduleBox(module) { const n = find(ids.workspace,e => e.dataset.module === module); assert.ok(n,'module ' + module); return n; }
function card(name, module = 'detail') { const n = find(moduleBox(module),e => e.classList.contains('card') && e.dataset.filename === name); assert.ok(n, 'card ' + name); return n; }
function phoneNames() { return byClass(moduleBox('detail'),'phone').children.filter(n => n.tagName === 'IMG').map(n => n.alt); }
function transfer(files) { return {types:['Files'],files,items:[],getData(){return '';}}; }
function file(name, size = 300) { return {name,size,type:'image/jpeg',_base64:'YWJj'}; }
async function drop(node, dataTransfer, extras = {}) { await node.fire('drop',{dataTransfer,clientX:0,...extras}); await idle(); }
(async () => {
  await tick(); assert.equal(requests[0].url,'/api/state?fast=1');
  assert.equal(ids.space.textContent,attack); assert.equal(ids['catalog-count'].textContent,'商品索引 12 条'); assert.ok(ids.items.textContent.includes(attack));
  assert.equal(evaluate('current.folder_name'),'款A');
  const cleanRow = clone(backend.items[0]);
  await btn(moduleBox('detail'), '一键白边智能切段').click(); await idle();
  assert.match(ids.message.textContent, /未检出安全通栏白边/);
  assert.match(byClass(moduleBox('detail'), 'detail-split-notice').textContent, /tall.jpg/);
  await btn(moduleBox('detail'), '预览切线并确认切段').click(); await idle();
  assert.equal(ids['split-preview-dialog'].open, true);
  assert.equal(ids['split-preview-status'].classList.contains('warn'), true);
  assert.equal(ids['split-preview-lines'].children[0].style.top, '50%');
  await ids['split-cancel'].click();
  assert.equal(ids['split-preview-dialog'].open, false);
  assert.equal(ids['split-preview-image'].src, undefined);
  await btn(card('tall.jpg'), '切段').click(); await idle();
  assert.equal(ids['split-confirm'].disabled, true);
  ids['split-preview-image'].onload();
  await ids['split-confirm'].click(); await idle();
  assert.match(ids.message.textContent, /已智能切段 1 张/);
  assert.equal(ids['split-preview-dialog'].open, false);
  await btn(moduleBox('detail'), '撤销切段').click(); await idle();
  assert.match(ids.message.textContent, /已撤销切段/);

  assert.equal(btn(card('a.jpg'), '放大').parentNode.classList.contains('detail-hover-bar'), true);
  const drag = {types:['application/x-organizer-cards'],setData(type,value){this.payload = value;},getData(){return this.payload;}};
  await card('a.jpg').querySelector('img').click();
  await card('b.jpg').querySelector('img').fire('click', {ctrlKey:true});
  let chartBox = moduleBox('size_chart');
  const countExtract = () => requests.filter(r => r.url === '/api/size-chart/extract').length;
  let extracts = countExtract();
  await card('a.jpg').fire('dragstart', {dataTransfer:drag});
  await drop(byClass(chartBox,'single-thumb'),drag);
  assert.equal(countExtract(), extracts);
  assert.match(ids.message.textContent,/一次只能拖入单张/);
  ids['lightbox-dialog'].showModal();
  await windows.fire('keydown',{key:'Escape'});
  assert.equal(byClass(moduleBox('detail'),'batch-bar').hidden, false);
  await ids['lightbox-dialog'].close();
  const beforeEscape = card('a.jpg');
  await windows.fire('keydown',{key:'Escape'});
  assert.equal(byClass(moduleBox('detail'),'batch-bar').hidden, true);
  assert.equal(card('a.jpg'), beforeEscape);
  assert.equal(moduleBox('size_chart'), chartBox);
  await card('a.jpg').fire('dragstart', {dataTransfer:drag});
  await drop(byClass(chartBox,'single-thumb'),drag);
  assert.equal(countExtract(), ++extracts);
  assert.equal(requests.filter(r => r.url === '/api/size-chart/extract').at(-1).body.source_relpath, '详情图/a.jpg');

  await btn(moduleBox('size_chart'),'扫描候选').click(); await idle();
  await btn(moduleBox('size_chart'),'采用并去 OCR 核对').click(); await idle();
  assert.equal(countExtract(), ++extracts);
  assert.equal(ids['chart-review-dialog'].open, true);
  await ids['chart-review-dialog'].close();
  await btn(moduleBox('size_chart'),'框选提取').click();
  assert.equal(ids['crop-full'].disabled, true);
  Object.assign(ids['crop-image'], {naturalWidth:100, naturalHeight:150});
  ids['crop-image'].onload();
  assert.equal(ids['crop-full'].disabled, false);
  await ids['crop-full'].click(); await idle();
  assert.equal(countExtract(), ++extracts);
  assert.equal(requests.filter(r => r.url === '/api/size-chart/extract').at(-1).body.crop_box, undefined);
  assert.equal(ids['crop-dialog'].open, false);
  assert.equal(ids['chart-review-dialog'].open, true);
  await ids['chart-review-dialog'].close();
  backend.items[0] = cleanRow;
  rev = 1;
  requests.splice(1);
  await ids.refresh.click();

  const side0 = sidebarRow('款A'), side1 = sidebarRow('款B');
  await selectSidebar(side1); assert.equal(ids.items.children[1],side1,'sidebar node preserved across switch'); assert.ok(side1.classList.contains('active')); assert.ok(!side0.classList.contains('active'));
  await selectSidebar(side0); assert.equal(ids.items.children[0],side0,'sidebar node preserved on switch back');
  assert.equal(byClass(ids.workspace,'setup').open,false);
  // Bound items retain local catalog search when the setup tools are expanded.
  assert.equal(evaluate('current.bound'),true);
  const setup = byClass(ids.workspace,'setup'); setup.open = true; await setup.fire('toggle');
  const searchQuery = find(setup,n => n.placeholder === '搜索本店 ID / 款号 / 标题'); assert.ok(searchQuery); searchQuery.value = '黑色';
  await btn(setup,'搜索本店索引').click(); assert.ok(requests.some(r => r.url === '/api/catalog_search?query=' + encodeURIComponent('黑色') + '&scope=scope-a'));
  searchQuery.value = '另一款';
  await assertCompositionEnterIgnored(searchQuery, '/api/catalog_search');
  await searchQuery.fire('keydown',{key:'Enter',isComposing:false,keyCode:13}); await tick();
  assert.ok(requests.some(r => r.url === '/api/catalog_search?query=' + encodeURIComponent('另一款') + '&scope=scope-a'));
  assert.ok(byClass(setup,'search-results').textContent.includes('未找到匹配商品'));
  setup.open = false; await setup.fire('toggle');
  assert.equal(byClass(ids.workspace,'summary').children.length,7);
  const detailPill = btn(ids.workspace, '详情 · 3传/1跳');
  assert.ok(detailPill.classList.contains('warn'));
  assert.ok(byClass(moduleBox('detail'), 'badge').classList.contains('warn'));
  assert.ok(byClass(moduleBox('sku_images'), 'badge').classList.contains('warn'));
  await detailPill.click();
  assert.ok(moduleBox('detail').scrolled);
  assert.ok(card('tall.jpg').classList.contains('skip-highlight'));
  await card('tall.jpg').fire('animationend');
  assert.ok(!card('tall.jpg').classList.contains('skip-highlight'));
  assert.equal(side0.querySelectorAll('.light').length, 7);
  assert.ok(side0.querySelectorAll('.light')[4].classList.contains('warn'));
  await btn(ids.workspace, '收起上方看板').click();
  let dotStopped = false;
  await side0.querySelectorAll('.light')[4].fire('click', {stopPropagation() { dotStopped = true; }});
  assert.ok(dotStopped);
  assert.equal(find(ids.workspace, n => n.id === 'panorama').hidden, false);
  await side1.querySelectorAll('.light')[0].click();
  assert.equal(evaluate('current.folder_name'), '款B');
  assert.ok(moduleBox('images_34').scrolled);
  await selectSidebar(side0);
  assert.ok(!find(card('main.jpg', 'images_11'), n => n.tagName === 'BUTTON' && n.textContent === '放大'));

  assert.equal(byClass(moduleBox('images_11'),'slots').children.length,5);
  assert.ok(!find(moduleBox('images_11'),e => e.classList.contains('dropzone')));
  assert.ok(byClass(moduleBox('long_image'),'single-body'));
  assert.ok(byClass(moduleBox('size_chart'),'single-body'));
  const panoramaNode = find(ids.workspace, n => n.id === 'panorama');
  assert.deepEqual(byClass(panoramaNode, 'panorama-main').children.map(n => n.dataset.module), ['images_11', 'images_34']);
  const sideNode = byClass(panoramaNode, 'panorama-side');
  assert.deepEqual(byClass(sideNode, 'panorama-side-pair').children.map(n => n.dataset.module), ['long_image', 'video']);
  assert.deepEqual(sideNode.children.slice(1).map(n => n.dataset.module), ['sku_images', 'size_chart']);
  const mainThumb = card('main.jpg','images_11').querySelector('img').src;
  assert.ok(mainThumb.endsWith('&w=320'));
  assert.equal(scopeFromImage(mainThumb), 'scope-a');
  assert.equal(card('main.jpg','images_11').querySelector('img').decoding,'async');
  assert.equal(card('main.jpg','images_11').querySelector('img').loading,'eager');
  const detailThumb = byClass(moduleBox('detail'),'phone').children[0].src;
  assert.ok(detailThumb.endsWith('&w=750'));
  assert.equal(scopeFromImage(detailThumb), 'scope-a');
  assert.deepEqual(phoneNames(),['a.jpg','b.jpg','c.jpg']);
  assert.ok(moduleBox('detail').textContent.includes('启用 4 张 · 素材检查通过 3 张 · 跳过超长 1 张'));
  const mode = find(moduleBox('detail'),e => e.tagName === 'SELECT'); mode.value = 'skipped'; await mode.fire('change'); assert.ok(byClass(moduleBox('detail'),'phone').textContent.includes('超长不上传')); mode.value = 'accepted'; await mode.fire('change');
  for (const flag of ['globalBusy', 'syncingTasks']) {
    evaluate(flag + ' = true; updateUnloadGuard()');
    let blocked = false;
    await windows.fire('beforeunload', {preventDefault(){blocked = true;}});
    assert.ok(blocked);
    evaluate(flag + ' = false; updateUnloadGuard()');
    assert.equal(windows.listeners.beforeunload.length, 0);
  }
  // Delay first write: range drag then first-image enqueue, switch to B in flight.
  await card('b.jpg').fire('click'); await card('c.jpg').fire('click',{shiftKey:true});
  assert.ok(card('b.jpg').classList.contains('selected')); assert.ok(card('c.jpg').classList.contains('selected'));
  let release; orderGate = new Promise(resolve => { release = resolve; });
  let payload = ''; const internal = {types:['application/x-organizer-cards'],setData(type,value){payload = value;},getData(){return payload;}};
  await card('b.jpg').fire('dragstart',{dataTransfer:internal});
  const before = card('a.jpg'); await before.fire('dragover',{dataTransfer:internal,clientX:0}); assert.ok(before.classList.contains('drop-before')); await before.fire('drop',{dataTransfer:internal,clientX:0});
  btn(card('c.jpg'),'首图').click(); // Intentionally do not await a queued request behind the gate.
  await tick(); await selectSidebar(sidebarRow('款B')); assert.ok(ids.workspace.textContent.includes('款B'));
  const bMarkup = ids.workspace.children.slice(); release(); await idle();
  const orders = requests.filter(r => r.url === '/api/order'); assert.equal(orders.length,2);
  assert.equal(orders[0].body.folder_name,'款A'); assert.equal(orders[1].body.folder_name,'款A'); assert.equal(orders[0].body.expected_revision,'rev-1'); assert.equal(orders[1].body.expected_revision,'rev-2'); assert.notEqual(orders[0].body.op_id,orders[1].body.op_id);
  assert.equal(evaluate('state.items[0].revision'),'rev-3'); assert.equal(evaluate('current.folder_name'),'款B'); assert.deepEqual(ids.workspace.children,bMarkup,'other item view is not replaced');
  await selectSidebar(sidebarRow('款A')); ids.workspace.scrollTop = 234; byClass(moduleBox('detail'),'phone').scrollTop = 86;
  await btn(moduleBox('detail'),'撤销').click(); await idle(); assert.deepEqual(backend.items[0].modules.detail.ordered_files,['b.jpg','c.jpg','a.jpg','tall.jpg']); assert.equal(ids.workspace.scrollTop,234); assert.equal(byClass(moduleBox('detail'),'phone').scrollTop,86);
  // Auto enable/disable and selection bulk actions; no explicit save.
  await btn(card('c.jpg'),'禁用').click(); await idle(); assert.ok(backend.items[0].modules.detail.disabled_files.includes('c.jpg'));
  const reserve = byClass(moduleBox('detail'),'reserve'); await btn(find(reserve,n => n.dataset.filename === 'c.jpg'),'启用并排到末尾').click(); await idle();
  const panel34 = moduleBox('images_34'), reusedImgA = card('a.jpg').querySelector('img');
  await card('a.jpg').fire('click'); await card('c.jpg').fire('click',{ctrlKey:true}); await btn(moduleBox('detail'),'移到最前').click(); await idle();
  assert.ok(backend.items[0].modules.detail.ordered_files[0] === 'a.jpg');
  assert.equal(moduleBox('images_34'),panel34,'reorder updates in-place without rebuilding other panels');
  assert.equal(card('a.jpg').querySelector('img'),reusedImgA,'shown card img reused across reorder');
  // System drag hover must not read protected drag files until drop.
  const hover = {types:['Files'],get files(){throw new Error('protected drag data accessed');}};
  await card('a.jpg').fire('dragover',{dataTransfer:hover}); assert.ok(card('a.jpg').classList.contains('drop-replace'));
  // Window fallback blocks navigation only for external files outside valid zones.
  let prevented = 0; await windows.fire('dragover',{dataTransfer:hover,preventDefault(){prevented++;}});
  assert.equal(prevented,1); assert.equal(hover.dropEffect,'none');
  const fallbackRequests = requests.length;
  await windows.fire('drop',{dataTransfer:transfer([file('outside.png')]),preventDefault(){prevented++;}});
  assert.equal(prevented,2); assert.equal(requests.length,fallbackRequests); assert.ok(ids.message.classList.contains('error'));
  assert.equal(ids.message.textContent,'请将图片拖入具体模块槽位、卡片或追加区（主图视频与只读色槽不支持拖入）。');
  await windows.fire('dragover',{dataTransfer:internal,preventDefault(){prevented++;}});
  await windows.fire('drop',{dataTransfer:internal,preventDefault(){prevented++;}}); assert.equal(prevented,2);
  let stopped = false; await card('a.jpg').fire('dragover',{dataTransfer:hover,stopPropagation(){stopped = true;}}); assert.ok(stopped); assert.equal(hover.dropEffect,'copy');
  await ids['dismiss-message'].click();
  await drop(card('a.jpg'),transfer([file('replacement.webp')])); let uploads = requests.filter(r => r.url === '/api/upload'); assert.equal(uploads.at(-1).body.mode,'replace'); assert.equal(uploads.at(-1).body.target_file,'a.jpg');
  assert.equal(btn(moduleBox('detail'),'撤销').disabled,true,'replacement invalidates history');
  let gap = find(moduleBox('detail'),n => n.dataset.beforeFile === 'a.jpg'); await drop(gap,transfer([file('insert.jpg')])); assert.equal(requests.filter(r => r.url === '/api/upload').at(-1).body.before_file,'a.jpg');
  const start = requests.length;
  await drop(byClass(moduleBox('detail'),'dropzone'),transfer([file('large1.jpg',8*1024*1024),file('large2.jpg',8*1024*1024)]));
  const batches = requests.slice(start).filter(r => r.url === '/api/upload'); assert.equal(batches.length,2); assert.equal(batches[0].body.batch_total,2); assert.equal(batches[0].body.batch_id,batches[1].body.batch_id); assert.deepEqual(batches.map(r => r.body.batch_index),[0,1]); assert.equal(batches[0].body.expected_revision,batches[1].body.expected_revision);
  const split = evaluate('splitFiles(Array.from({length:51},(_,i)=>({name:i+".png",size:1}))).map(b=>b.length)'); assert.deepEqual(Array.from(split),[50,1]);
  const count = requests.length; await drop(byClass(moduleBox('detail'),'dropzone'),transfer([file('folder',0)])); assert.equal(requests.length,count); assert.ok(ids.message.classList.contains('error'));
  // Single-request validation and write-lock failures never request staging abort.
  for (const status of [400,409]) {
    const singleStart = requests.length; failBatch = 0; failUploadStatus = status;
    await drop(byClass(moduleBox('detail'),'dropzone'),transfer([file('invalid.png')]));
    assert.equal(requests.slice(singleStart).filter(r => r.url === '/api/upload').length,1);
    assert.equal(requests.slice(singleStart).filter(r => r.url === '/api/upload_abort').length,0);
  }
  failUploadStatus = 400;
  // Failure after hidden staging always requests abort, leaving formal files unchanged.
  const filesBefore = clone(backend.items[0].modules.detail.files); failBatch = 1;
  await drop(byClass(moduleBox('detail'),'dropzone'),transfer([file('bad1.jpg',8*1024*1024),file('bad2.jpg',8*1024*1024)])); assert.ok(requests.some(r => r.url === '/api/upload_abort')); assert.deepEqual(backend.items[0].modules.detail.files,filesBefore); assert.equal(sessions.size,0);
  // Invalid and case-colliding cache slots have no picker/drop handlers.
  for (const name of ['黑/白','RED','red','CON','点.']) { const slot = find(moduleBox('sku_images'),n => n.dataset.color === name); assert.ok(slot.classList.contains('readonly')); assert.ok(!slot.listeners.drop); assert.ok(!find(slot,n => n.type === 'file')); }
  const black = find(moduleBox('sku_images'),n => n.dataset.color === '黑色'); await drop(black,transfer([file('black.png')])); const skuUpload = requests.filter(r => r.url === '/api/upload').at(-1); assert.equal(skuUpload.body.module,'sku_images'); assert.equal(skuUpload.body.color_name,'黑色');
  evaluate("current.modules.sku_images.files.push({name:'米白.jpg',relpath:'SKU/米白.jpg',url:'/image?path=x&v=1',width:80,height:80,format:'JPEG',bytes:120,ratio_ok:true,color_name:'米白'}); renderItem(true)");
  assert.ok(find(byClass(moduleBox('sku_images'),'sku-scroll'),n => n.dataset.localSku === '米白.jpg'));
  // 409 cancels queued successors for A, refreshes A, and preserves sticky errors.
  let releaseConflict; orderGate = new Promise(resolve => { releaseConflict = resolve; }); failOrder = true;
  const initial = requests.filter(r => r.url === '/api/order').length;
  btn(card('b.jpg'),'首图').click(); btn(card('c.jpg'),'首图').click(); await tick(); await selectSidebar(sidebarRow('款B')); const conflictBView = ids.workspace.children.slice(); releaseConflict(); await idle();
  assert.equal(evaluate('current.folder_name'),'款B'); assert.deepEqual(ids.workspace.children,conflictBView,'conflict recovery leaves other item view intact');
  assert.equal(requests.filter(r => r.url === '/api/order').length,initial+1); assert.equal(evaluate('state.items[0].revision'),'external-revision'); assert.ok(requests.some(r => r.url.startsWith('/api/item?'))); assert.ok(ids.message.classList.contains('error')); const sticky = ids.message.textContent;
  evaluate('message("正在加载…")'); assert.equal(ids.message.textContent,sticky); await ids['dismiss-message'].click(); assert.equal(ids.message.textContent,'');
  await selectSidebar(sidebarRow('款A'));
  // Thumbnail modifier clicks use the same range and multiselect semantics.
  await card('a.jpg').querySelector('img').fire('click'); await card('b.jpg').querySelector('img').fire('click',{metaKey:true}); assert.ok(card('a.jpg').classList.contains('selected')); assert.ok(card('b.jpg').classList.contains('selected'));
  // Clear supplies identity/version/op ID, with exact backup/online-skip disclosure.
  await btn(moduleBox('images_11'),'清空本模块素材').click(); await idle(); const clear = requests.filter(r => r.url === '/api/clear').at(-1); assert.equal(clear.body.module,'images_11'); assert.ok(clear.body.expected_revision && clear.body.op_id); assert.match(confirms.at(-1),/1 个文件.*备份.*跑批跳过.*不删线上内容/);
  // Preview and left card locate each other.
  const phone = byClass(moduleBox('detail'),'phone'); await phone.children[0].click(); assert.ok(card(phone.children[0].alt).scrolled); const located = phone.children[0].alt; await card(located).querySelector('img').click(); assert.ok(find(byClass(moduleBox('detail'),'phone'),n => n.alt === located).scrolled);
  // Three chart states and in-page OCR review dialog; visual crop waits for load.
  for (const text of ['无截图','待审核尺码表','已审核通过']) { evaluate(`current.modules.size_chart.review_status = ${JSON.stringify(text)}; renderItem(true)`); assert.ok(moduleBox('size_chart').textContent.includes(text)); }
  await btn(moduleBox('size_chart'),'框选提取').click(); assert.equal(ids['crop-dialog'].open,true); assert.equal(ids['crop-confirm'].disabled,true);
  ids['crop-image'].naturalWidth = 1000; ids['crop-image'].naturalHeight = 1500; ids['crop-image'].onload();
  await ids['crop-image'].fire('mousedown',{clientX:10,clientY:20}); await windows.fire('mousemove',{clientX:11,clientY:21}); assert.equal(ids['crop-confirm'].disabled,true);
  await windows.fire('mouseup',{clientX:110,clientY:120}); assert.equal(ids['crop-confirm'].disabled,false);
  await ids['crop-confirm'].click(); await idle(); const extract = requests.filter(r => r.url === '/api/size-chart/extract').at(-1); assert.deepEqual(extract.body.crop_box,[50,100,550,600]); assert.equal(extract.body.module,'size_chart');
  assert.equal(ids['crop-image'].src,undefined); assert.equal(ids['crop-image'].onload,null);
  await btn(moduleBox('size_chart'),'框选提取').click(); assert.ok(ids['crop-image'].src && !ids['crop-image'].src.includes('&w='));
  assert.equal(scopeFromImage(ids['crop-image'].src), 'scope-a');
  await ids['crop-dialog'].fire('click',{clientX:250,clientY:50});
  assert.equal(ids['crop-dialog'].open,true,'clicking outside keeps the crop dialog open');
  await ids['crop-cancel'].click();
  assert.equal(ids['crop-dialog'].open,false);
  assert.equal(ids['crop-image'].src,undefined);
  // In-page size chart OCR review: todo chip opens dialog, XSS payload stays in input.value, edits/jin->kg/validation/approve work end-to-end.
  assert.ok(ids.workspace.textContent.includes('尺码表未审核 · 立即识别核对'));
  await btn(moduleBox('size_chart'), '识别并审核尺码表').click(); await tick();
  assert.equal(ids['chart-review-dialog'].open, true);
  assert.ok(requests.some(r => r.url === '/api/size-chart/ocr'));
  const suspectCell = find(ids['chart-review-table-wrap'], n => n.tagName === 'INPUT' && n.dataset.row === '1' && n.dataset.col === '1');
  assert.equal(suspectCell.value, attack); assert.ok(suspectCell.classList.contains('suspect'));
  const sizeCell = find(ids['chart-review-table-wrap'], n => n.tagName === 'INPUT' && n.dataset.row === '0' && n.dataset.col === '0');
  await sizeCell.click();
  await ids['chart-del-col'].click();
  assert.match(ids['chart-review-error'].textContent, /尺寸.*不可删除/);
  await ids['chart-add-row'].click();
  assert.equal(ids['chart-undo-del'].disabled, true);
  const newSizeCell = find(ids['chart-review-table-wrap'], n => n.tagName === 'INPUT' && n.dataset.row === '2' && n.dataset.col === '0');
  await newSizeCell.click();
  await ids['chart-del-row'].click();
  assert.equal(ids['chart-undo-del'].disabled, false);
  await ids['chart-undo-del'].click();
  assert.equal(ids['chart-undo-del'].disabled, true);
  // 斤->kg 切换未重识别时禁用保存，重识别后允许保存
  ids['chart-review-jin'].checked = true;
  await ids['chart-review-jin'].fire('change');
  assert.equal(ids['chart-review-approve'].disabled, true);
  assert.match(ids['chart-review-error'].textContent, /重新识别/);
  await ids['chart-review-reocr'].click(); await tick();
  const reocrReq = requests.filter(r => r.url === '/api/size-chart/ocr').at(-1);
  assert.equal(reocrReq.body.force_ocr, true); assert.equal(reocrReq.body.weight_jin_to_kg, true);
  assert.equal(ids['chart-review-approve'].disabled, false);
  assert.equal(find(ids['chart-review-table-wrap'], n => n.tagName === 'INPUT' && n.dataset.row === '0' && n.dataset.col === '1').value, '45-50');
  // 列头规则拦阻本地校验，不发请求
  const h0 = find(ids['chart-review-table-wrap'], n => n.tagName === 'INPUT' && n.dataset.row === '-1' && n.dataset.col === '0');
  h0.value = '尺码'; await h0.fire('input');
  const approveCountBefore = requests.filter(r => r.url === '/api/size-chart/approve').length;
  await ids['chart-review-approve'].click();
  assert.match(ids['chart-review-error'].textContent, /尺寸/);
  assert.equal(requests.filter(r => r.url === '/api/size-chart/approve').length, approveCountBefore);
  h0.value = '尺寸'; await h0.fire('input');
  await ids['chart-review-approve'].click(); await idle();
  const approveReq = requests.filter(r => r.url === '/api/size-chart/approve').at(-1);
  assert.equal(approveReq.body.screenshot_sha256, 'sha-chart-1');
  assert.deepEqual(approveReq.body.review_identity, {sha256: null});
  assert.ok(approveReq.body.expected_revision && approveReq.body.op_id);
  assert.equal(ids['chart-review-dialog'].open, false);
  assert.equal(ids['chart-review-image'].src, undefined);
  assert.equal(evaluate('current.modules.size_chart.status'), 'ready');
  assert.ok(moduleBox('size_chart').textContent.includes('查看 / 修改尺码表'));
  assert.ok(ids.workspace.textContent.includes('✓ 本款检查全部通过'));

  // 切换到另一款时「斤转 kg」必须复位，不会把 kg 当斤减半；重开第一款从元数据恢复
  backend.items[1].modules.size_chart.files = [info('尺码表.png')];
  backend.items[1].modules.size_chart.status = 'invalid';
  backend.items[1].modules.size_chart.review_status = '待审核尺码表';
  await ids.refresh.click();
  await selectSidebar(sidebarRow('款B'));
  await btn(moduleBox('size_chart'), '识别并审核尺码表').click(); await tick();
  const itemBOcr = requests.filter(r => r.url === '/api/size-chart/ocr').at(-1);
  assert.equal(itemBOcr.body.weight_jin_to_kg, false);
  assert.equal(ids['chart-review-jin'].checked, false);

  // 保存等待期间锁定输入并冻结载荷，拦截 Esc/取消；遇 409 冲突必须禁止重复提交并引导重载
  let releaseApprove;
  approveGate = new Promise(resolve => { releaseApprove = resolve; });
  failChartConflict = true;
  const bCell = find(ids['chart-review-table-wrap'], n => n.tagName === 'INPUT' && n.dataset.row === '0' && n.dataset.col === '1');
  bCell.value = '92'; await bCell.fire('input');
  const pendingApprove = ids['chart-review-approve'].click();
  await tick();
  assert.equal(bCell.disabled, true);
  assert.equal(ids['chart-review-jin'].disabled, true);
  assert.equal(ids['chart-review-cancel'].disabled, true);
  let cancelPrevented = false;
  await ids['chart-review-dialog'].fire('cancel', {preventDefault(){ cancelPrevented = true; }});
  assert.equal(cancelPrevented, true);
  bCell.value = '999';
  releaseApprove(); await pendingApprove; await idle(); await tick();
  assert.equal(requests.filter(r => r.url === '/api/size-chart/approve').at(-1).body.rows[0][1], '92');
  assert.equal(ids['chart-review-dialog'].open, true);
  assert.equal(ids['chart-review-approve'].disabled, true, 'stale review cannot re-submit to overwrite');
  assert.equal(ids['chart-review-reload'].hidden, false);
  const approveAfter409 = requests.filter(r => r.url === '/api/size-chart/approve').length;
  await ids['chart-review-approve'].click();
  assert.equal(requests.filter(r => r.url === '/api/size-chart/approve').length, approveAfter409);
  await ids['chart-review-reload'].click(); await tick();
  assert.equal(ids['chart-review-reload'].hidden, true);
  await ids['chart-review-approve'].click(); await idle();
  assert.equal(ids['chart-review-dialog'].open, false);

  // 重开第一款恢复已保存的 jin_to_kg=true，之后关窗恢复默认状态
  await selectSidebar(sidebarRow('款A'));
  await btn(moduleBox('size_chart'), '查看 / 修改尺码表').click(); await tick();
  assert.equal(ids['chart-review-jin'].checked, true);
  await ids['chart-review-cancel'].click();
  assert.equal(ids['chart-review-dialog'].open, false);
  // Closing the preview releases its image URL too, including repeated opens.
  for (let i = 0; i < 2; i++) { await btn(card('a.jpg'),'放大').click(); assert.ok(ids['lightbox-image'].src && !ids['lightbox-image'].src.includes('&w=')); await ids['lightbox-close'].click(); assert.equal(ids['lightbox-image'].src,undefined); }
  await btn(card('a.jpg'),'放大').click();
  const lightbox = ids['lightbox-dialog'], lightboxImage = ids['lightbox-image'];
  assert.equal(lightbox.open,true);
  assert.ok(lightboxImage.src);
  assert.equal(scopeFromImage(lightboxImage.src), 'scope-a');
  await lightbox.fire('click',{clientX:50,clientY:50});
  assert.equal(lightbox.open,true,'clicking inside the preview keeps it open');
  await lightbox.fire('click',{target:lightboxImage,clientX:250,clientY:50});
  assert.equal(lightbox.open,true,'a click on preview content is not a backdrop click');
  await lightbox.fire('click',{clientX:250,clientY:50});
  assert.equal(lightbox.open,false);
  assert.equal(lightboxImage.src,undefined);
  // Focus, keyboard exclusions, counted filters, and conflict unlock are wired.
  await btn(ids.workspace,'收起上方看板').click(); assert.equal(find(ids.workspace,n => n.id === 'panorama').hidden,true); await btn(ids.workspace,'展开上方看板').click();
  const nextArrow = ids.items.children[0].dataset.folder === '款A' ? 'ArrowDown' : 'ArrowUp';
  await windows.fire('keydown',{key:nextArrow,target:ids.search}); assert.equal(evaluate('current.folder_name'),'款A'); ids['lightbox-dialog'].showModal(); await windows.fire('keydown',{key:nextArrow}); assert.equal(evaluate('current.folder_name'),'款A'); ids['lightbox-dialog'].close(); await windows.fire('keydown',{key:nextArrow}); assert.equal(evaluate('current.folder_name'),'款B');
  ids.search.value = 'not-found'; await ids.search.fire('input'); assert.equal(ids.items.children.length,0); ids.search.value = ''; ids.filter.value = 'draft'; await ids.filter.fire('change'); assert.equal(ids.items.children.length,0); ids.filter.value = 'all'; await ids.filter.fire('change'); assert.match(ids.filter.children[0].textContent,/全部 \(2\)/);
  backend.rollback_conflicts = [{folder_name:'款A',message:'incomplete',conflicts:['a.jpg']}]; await ids.refresh.click(); assert.equal(ids['clear-conflict'].hidden,false); await ids['clear-conflict'].click(); assert.equal(ids['clear-conflict'].hidden,true); assert.ok(requests.some(r => r.url === '/api/clear_conflict'));
  // Module-wide invalid notice and explicit confirmation of newly discovered files.
  await selectSidebar(sidebarRow('款A')); const detail = backend.items[0].modules.detail; detail.files.push(info('new.jpg')); detail.untracked_files = ['new.jpg']; detail.status = 'invalid'; detail.reasons = ['新增图片未确认']; detail.warnings = ['请确认新图']; detail.accepted_files = []; await ids.refresh.click(); assert.ok(byClass(moduleBox('detail'),'blocker').textContent.includes('新增图片未确认')); assert.ok(sidebarRow('款A').querySelectorAll('.light')[4].classList.contains('invalid')); assert.ok(byClass(ids.workspace, 'summary').children[4].classList.contains('invalid')); assert.deepEqual(phoneNames(),[]); await btn(moduleBox('detail'),'确认全部新图并启用').click(); await idle(); assert.ok(backend.items[0].modules.detail.ordered_files.includes('new.jpg'));
  // Confirming multiple untracked images one by one is normal progress.
  detail.files.push(info('next-1.jpg'),info('next-2.jpg')); detail.untracked_files = ['next-1.jpg','next-2.jpg']; detail.status = 'invalid'; detail.accepted_files = []; await ids.refresh.click(); await ids['dismiss-message'].click();
  const beforeConfirm = requests.filter(r => r.url === '/api/order').length;
  await btn(card('next-1.jpg'),'启用并排到末尾').click(); await idle(); assert.equal(requests.filter(r => r.url === '/api/order').length,beforeConfirm);
  assert.ok(!ids.message.classList.contains('error')); assert.equal(evaluate('errorVisible'),false); assert.match(ids.message.textContent,/请继续逐张确认/);
  await btn(card('next-2.jpg'),'确认禁用').click(); await idle(); assert.equal(requests.filter(r => r.url === '/api/order').length,beforeConfirm+1);
  assert.ok(backend.items[0].modules.detail.ordered_files.includes('next-1.jpg')); assert.ok(backend.items[0].modules.detail.disabled_files.includes('next-2.jpg')); assert.ok(!ids.message.classList.contains('error')); assert.match(ids.message.textContent,/已自动保存/);
  // Resuming an already versioned task retains its captured revision after a read.
  const capturedRevision = evaluate('current.revision'); evaluate('pumping = true');
  const resumed = evaluate("mutate(frozenTarget(current,'detail'),'renumber')");
  evaluate("queue[0].expectedRevision = current.revision; current.revision += '_newer_read'; pumping = false; pump()");
  await resumed; await idle(); assert.equal(requests.filter(r => r.url === '/api/renumber').at(-1).body.expected_revision,capturedRevision);
  // Designer workflow: loose/png counts do not mark item invalid; candidate placement, human-entered SKU targets, pick-from-above, one-click chart & batch actions.
  backend.items[1].loose_count = 5; backend.items[1].png_count = 3;
  backend.items[0].candidate_pool = {images_34:[], images_11:[info('pool1.jpg','images_11',{relpath:'商品图/pool1.jpg',source_folder:'商品图'})], long_image:[], detail_groups:[], other:[]};
  await ids.refresh.click();
  ids.filter.value = 'invalid'; await ids.filter.fire('change'); assert.equal(ids.items.children.length,0);
  ids.filter.value = 'ready'; await ids.filter.fire('change'); assert.equal(ids.items.children.length,2);
  ids.filter.value = 'all'; await ids.filter.fire('change');
  await selectSidebar(sidebarRow('款A'));
  const mainDrawer = byClass(moduleBox('images_11'), 'candidate-drawer');
  assert.equal(mainDrawer.open, false);
  assert.ok(!find(mainDrawer, n => n.tagName === 'BUTTON' && n.textContent === '放大'));
  await btn(mainDrawer,'入主图').click(); await idle();
  const placeReq = requests.filter(r => r.url === '/api/place').at(-1);
  assert.deepEqual(placeReq.body.assignments,[{relpath:'商品图/pool1.jpg',target_module:'images_11'}]);
  const skuBar = byClass(moduleBox('sku_images'),'sku-add-bar'), skuInput = find(skuBar, n => n.tagName === 'INPUT');
  skuInput.value = '金色、银色'; await btn(skuBar,'添加 SKU 名称').click(); await idle();
  const targetsReq = requests.filter(r => r.url === '/api/sku_targets').at(-1);
  assert.ok(targetsReq.body.colors.includes('金色') && targetsReq.body.colors.includes('银色'));
  assert.ok(find(moduleBox('sku_images'),n => n.dataset.color === '金色').classList.contains('picking'));
  const detailBoxSku = moduleBox('detail'), img11BoxSku = moduleBox('images_11');
  await btn(moduleBox('sku_images'),'结束选图').click();
  assert.equal(moduleBox('detail'),detailBoxSku,'toggling sku pick keeps detail DOM intact');
  assert.equal(moduleBox('images_11'),img11BoxSku,'toggling sku pick keeps images_11 DOM intact');
  await btn(moduleBox('sku_images'),'从上方图配 SKU').click();
  assert.equal(moduleBox('detail'),detailBoxSku);
  await btn(card('pool1.jpg','images_11'),'配【金色】').click(); await idle();
  assert.equal(moduleBox('detail'),detailBoxSku,'assigning SKU keeps detail module DOM intact');
  const skuCopyReq = requests.filter(r => r.url === '/api/sku').at(-1);
  assert.equal(skuCopyReq.body.copy_sources,true);
  assert.deepEqual(skuCopyReq.body.mappings,[{color_name:'金色',source_relpath:'主图1x1/pool1.jpg'}]);
  assert.ok(find(moduleBox('sku_images'),n => n.dataset.color === '银色').classList.contains('picking'));
  await btn(card('a.jpg'),'设尺码').click(); await idle();
  const quickChartReq = requests.filter(r => r.url === '/api/size-chart/extract').at(-1);
  assert.equal(quickChartReq.body.source_relpath,'详情图/a.jpg');
  assert.equal(quickChartReq.body.crop_box,undefined);
  await ids['batch-organize'].click(); await tick(); assert.ok(requests.some(r => r.url === '/api/batch_auto_organize'));
  await ids['batch-bind'].click(); await tick(); assert.ok(requests.some(r => r.url === '/api/batch_bind'));
  // Smart organize + todo PNG conversion + untracked notice + scope pinning
  backend.items[1].png_count = 2; backend.items[0].bound = false; await ids.refresh.click();
  await selectSidebar(sidebarRow('款A'));
  assert.ok(ids.workspace.textContent.includes('未绑宝贝 ID'));
  await selectSidebar(sidebarRow('款B'));
  await btn(ids.workspace, '含 2 张 PNG · 一键转白底 JPG').click(); await idle();
  assert.ok(requests.some(r => r.url === '/api/convert'));
  backend.items[1].png_count = 3; backend.items[0].bound = false; await ids.refresh.click();
  await ids['smart-organize'].click(); await tick(); await tick();
  assert.ok(requests.some(r => r.url === '/api/batch_convert_pngs'));
  assert.match(ids.message.textContent, /一键智能整理完成.*新转白底 JPG/);

  // 首步 batch_bind 期间或完成后切换店铺空间，一键智能整理必须立即停止且不得向新空间发写请求
  backend.items[0].bound = false; backend.items[1].png_count = 2; await ids.refresh.click();
  const orgBeforeSwitch = requests.filter(r => r.url === '/api/batch_auto_organize').length;
  const convBeforeSwitch = requests.filter(r => r.url === '/api/batch_convert_pngs').length;
  onBatchBind = () => { backend.scope = 'scope-b'; backend.csrf_token = 'csrf-b'; };
  await ids['smart-organize'].click(); await tick(); await tick();
  assert.equal(requests.filter(r => r.url === '/api/batch_auto_organize').length, orgBeforeSwitch);
  assert.equal(requests.filter(r => r.url === '/api/batch_convert_pngs').length, convBeforeSwitch);
  assert.match(ids.message.textContent, /已立即停止后续步骤.*已完成：绑定 ID/);
  await ids['dismiss-message'].click();
  backend.scope = 'scope-a'; backend.csrf_token = 'csrf'; backend.items[1].png_count = 0;

  // 最后一步转换在 refresh 时切换空间，也必须立即报警并列出全部已完成步骤
  backend.items[0].bound = true; backend.items[1].png_count = 2; await ids.refresh.click();
  onBatchConvert = () => { backend.scope = 'scope-b'; backend.csrf_token = 'csrf-b'; };
  await ids['smart-organize'].click(); await tick(); await tick(); await tick();
  assert.match(ids.message.textContent, /已立即停止后续步骤.*已完成：归位 1\/2 款.*新转白底 JPG/);
  await ids['dismiss-message'].click();
  backend.scope = 'scope-a'; backend.csrf_token = 'csrf';

  // POST 已提交但随后的 refresh 失败时，异常提示仍保留已提交步骤
  backend.items[0].bound = false; backend.items[1].png_count = 0; await ids.refresh.click();
  failNextRefresh = true;
  await ids['smart-organize'].click(); await tick(); await tick();
  assert.match(ids.message.textContent, /刷新同步失败.*已完成：绑定 ID/);
  await ids['dismiss-message'].click();

  // 批转区分“新转”与“复用已有 JPG”
  convertReusedOverride = 1;
  await ids['batch-convert'].click(); await tick();
  assert.match(ids.message.textContent, /新转白底 JPG 0 张（复用已有 JPG 1 张/);

  // 仅存在未确认新图（untracked_count > 0）时，待办条不能显示“全部通过”
  backend.items[0].bound = true;
  backend.items[0].untracked_count = 1;
  backend.items[0].modules.detail.untracked_files = ['x.jpg'];
  await ids.refresh.click(); await selectSidebar(sidebarRow('款A'));
  assert.ok(find(ids.workspace, n => n.id === 'item-todo').textContent.includes('新图未确认'));
  assert.ok(!find(ids.workspace, n => n.id === 'item-todo').textContent.includes('✓ 本款检查全部通过'));
  backend.items[0].untracked_count = 0;
  backend.items[0].modules.detail.untracked_files = [];

  backend.items[0].bound = true; await ids.refresh.click(); await selectSidebar(sidebarRow('款A'));
  await ids['sync-live-skus'].click(); await tick(); await tick(); assert.ok(requests.some(r => r.url === '/api/sync_live_skus')); assert.match(ids.message.textContent,/后台只读同步完成/);
  await btn(moduleBox('sku_images'),'恢复索引/后台颜色').click(); await idle(); assert.equal(requests.filter(r => r.url === '/api/sku_targets').at(-1).body.reset_to_catalog,true);
  const skuNameInput = find(byClass(moduleBox('sku_images'),'sku-add-bar'), n => n.tagName === 'INPUT');
  skuNameInput.value = '香槟金';
  await assertCompositionEnterIgnored(skuNameInput, '/api/sku_targets');
  const beforeSkuEnter = requests.length;
  await skuNameInput.fire('keydown',{key:'Enter',isComposing:false,keyCode:13});
  await idle();
  const skuEnterRequests = requests.slice(beforeSkuEnter).filter(r => r.url === '/api/sku_targets');
  assert.equal(skuEnterRequests.length,1);
  assert.ok(skuEnterRequests[0].body.colors.includes('香槟金'));
  assert.equal(skuNameInput.value,'');
  await selectSidebar(sidebarRow('款B')); await btn(moduleBox('sku_images'),'从后台读 SKU').click(); await tick(); await tick();
  assert.equal(requests.filter(r => r.url === '/api/sync_live_skus').at(-1).body.folder_name,'款B');
  assert.ok(find(moduleBox('sku_images'),n => n.dataset.color === '香槟金').classList.contains('picking'));
  // Mixed-ratio loose_files never pollute setup/SKU, reference drawer stays collapsed, and 5/5 slot replacement & long swap work in one step.
  backend.items[1].loose_files = [info('raw_9x16.jpg','other',{format:'JPEG',ratio_ok:false})];
  backend.items[1].modules.images_11 = {
    status:'ready',reasons:[],warnings:[],untracked_files:[],disabled_files:[],over_99_limit:false,
    files:[info('m1.jpg','images_11'),info('m2.jpg','images_11'),info('m3.jpg','images_11'),info('m4.jpg','images_11'),info('m5.jpg','images_11')],
    ordered_files:['m1.jpg','m2.jpg','m3.jpg','m4.jpg','m5.jpg'],accepted_files:['m1.jpg','m2.jpg','m3.jpg','m4.jpg','m5.jpg'],
  };
  backend.items[1].modules.long_image = {status:'ready',reasons:[],warnings:[],files:[info('长图.jpg','long_image')],ordered_files:[],disabled_files:[],untracked_files:[],accepted_files:['长图.jpg'],over_99_limit:false};
  backend.items[1].candidate_pool = {
    images_34:[],
    images_11:[info('cand6.jpg','images_11',{relpath:'原片/cand6.jpg',source_folder:'原片'}),info('cand7.jpg','images_11',{relpath:'原片/cand7.jpg',source_folder:'原片'})],
    long_image:[info('long_alt.jpg','long_image',{relpath:'高清/long_alt.jpg',source_folder:'高清'})],
    detail_groups:[],
    other:[info('raw_9x16.jpg','other',{relpath:'高清/raw_9x16.jpg',source_folder:'高清',ratio_ok:false})],
  };
  await ids.refresh.click();
  assert.ok(!find(byClass(ids.workspace,'setup'),n => n.classList.contains('loose-row')));
  assert.ok(!find(moduleBox('sku_images'),n => n.classList.contains('sku-map-grid')));
  const refDrawer = walk(ids.workspace).find(n => n.tagName === 'DETAILS' && /参考原片/.test(n.textContent));
  assert.ok(refDrawer && refDrawer.open === false);
  assert.equal(refDrawer.querySelectorAll('img').length,0,'collapsed reference drawer lazy-mounts zero imgs');
  refDrawer.open = true; await refDrawer.fire('toggle');
  assert.equal(refDrawer.querySelectorAll('img').length,1,'expanding reference drawer mounts its imgs');
  refDrawer.open = false; await refDrawer.fire('toggle');
  const detailSwapKeep = moduleBox('detail'), skuSwapKeep = moduleBox('sku_images');
  const cand6 = find(moduleBox('images_11'), n => n.dataset.relpath === '原片/cand6.jpg');
  assert.ok(cand6);
  let poolPayload = '';
  const poolDt = {...transfer([file('thumbnail.jpg')]),types:['application/x-organizer-cards','Files'],setData(t,v){poolPayload=v;},getData(){return poolPayload;}};
  const firstPoolRequest = requests.length;
  await cand6.fire('dragstart',{dataTransfer:poolDt});
  await card('m2.jpg','images_11').fire('dragover',{dataTransfer:poolDt,clientX:0});
  assert.ok(card('m2.jpg','images_11').classList.contains('drop-replace'));
  await drop(card('m2.jpg','images_11'),poolDt);
  assert.ok(!requests.slice(firstPoolRequest).some(r => r.url === '/api/upload'),'an internal card must never import thumbnail bytes');
  assert.equal(cand6.querySelector('img').draggable,false,'image preview cannot start a native file drag');
  assert.equal(moduleBox('detail'),detailSwapKeep,'replacing 5/5 main card keeps detail DOM intact');
  assert.equal(moduleBox('sku_images'),skuSwapKeep,'replacing 5/5 main card keeps sku DOM intact');
  assert.deepEqual(requests.filter(r => r.url === '/api/place').at(-1).body.assignments,[{relpath:'原片/cand6.jpg',target_module:'images_11',replace_file:'m2.jpg'}]);
  const cand7 = find(moduleBox('images_11'), n => n.dataset.relpath === '原片/cand7.jpg');
  const repSelect = find(cand7, n => n.tagName === 'SELECT');
  assert.ok(repSelect);
  repSelect.value = '0'; await repSelect.fire('change'); await idle();
  assert.equal(moduleBox('detail'),detailSwapKeep,'select replace keeps detail DOM intact');
  assert.deepEqual(requests.filter(r => r.url === '/api/place').at(-1).body.assignments,[{relpath:'原片/cand7.jpg',target_module:'images_11',replace_file:'m1.jpg'}]);
  const longDrawer = byClass(moduleBox('long_image'), 'candidate-drawer');
  assert.equal(longDrawer.open, false);
  longDrawer.open = true; await longDrawer.fire('toggle');
  assert.equal(evaluate("view(current).poolOpen.long_image"), true);
  longDrawer.open = false; await longDrawer.fire('toggle');
  assert.equal(evaluate("view(current).poolOpen.long_image"), false);
  longDrawer.open = true; await longDrawer.fire('toggle');
  assert.ok(!find(longDrawer, n => n.tagName === 'BUTTON' && n.textContent === '放大'));
  await btn(longDrawer,'替换长图').click(); await idle();
  assert.equal(moduleBox('detail'),detailSwapKeep,'replacing long image keeps detail DOM intact');
  assert.equal(requests.filter(r => r.url === '/api/place').at(-1).body.fast,true);
  assert.deepEqual(requests.filter(r => r.url === '/api/place').at(-1).body.assignments,[{relpath:'高清/long_alt.jpg',target_module:'long_image',replace:true}]);
  // The ID field saves complete pasted values, or manual input when committed.
  const bindRequests = () => requests.filter(r => r.url === '/api/bind');
  const idField = () => find(byClass(ids.workspace,'setup'),n => n.placeholder === '宝贝 ID');
  const noteField = () => find(byClass(ids.workspace,'setup'),n => n.placeholder === '目录备注');
  let id = idField();
  id.value = '123456789'; await id.fire('input'); await idle();
  assert.equal(bindRequests().length,0,'typing a valid-length prefix must not bind it');
  id.value = '9000000000001'; await id.fire('input');
  await id.fire('blur',{relatedTarget:noteField()}); await idle();
  assert.equal(bindRequests().length,0,'tabbing to the accompanying note does not bind before it is entered');
  const note = noteField(); note.value = '自动保存备注'; await note.fire('input');
  await note.fire('blur'); await idle();
  assert.equal(bindRequests().at(-1).body.item_id,'9000000000001');
  assert.equal(bindRequests().at(-1).body.note,'自动保存备注');
  assert.equal(bindRequests().at(-1).body.folder_name,'款B');
  id = idField();
  await id.fire('paste',{clipboardData:{getData:()=>' 9000000000002\n'}});
  await id.fire('blur'); await idle();
  assert.deepEqual(bindRequests().map(r=>r.body.item_id),['9000000000001','9000000000002']);
  id = idField(); id.value = '123'; await id.fire('input'); await id.fire('blur'); await idle();
  assert.equal(bindRequests().length,2,'an incomplete ID never reaches the server');
  id.value = '9000000000003'; await id.fire('input');
  await assertCompositionEnterIgnored(id, '/api/bind');
  await id.fire('keydown',{key:'Enter',isComposing:false,keyCode:13}); await idle();
  assert.deepEqual(bindRequests().map(r=>r.body.item_id),['9000000000001','9000000000002','9000000000003']);
  // The sync button waits for saves and stops on a rejected save.
  const syncButton = ids['sync-tasks'];
  const syncRequests = () => requests.filter(r => r.url === '/api/sync_tasks');
  let releaseBind;
  bindGate = new Promise(resolve => { releaseBind = resolve; });
  await idField().fire('paste',{clipboardData:{getData:()=>'9000000000004'}});
  await tick();
  const syncDone = syncButton.click();
  await tick();
  assert.equal(syncRequests().length,0);
  assert.equal(syncButton.disabled,true,'wait visibly with the button disabled');
  await syncButton.click();
  await idField().fire('paste',{clipboardData:{getData:()=>'9000000000006'}});
  releaseBind(); await syncDone; await idle();
  assert.equal(syncRequests().length,1);
  assert.equal(backend.items[1].item_id,'9000000000006','drain saves added while syncing waits');
  assert.ok(requests.indexOf(syncRequests()[0]) > requests.indexOf(bindRequests().at(-1)));
  assert.equal(syncButton.disabled,false);
  bindGate = new Promise(resolve => { releaseBind = resolve; }); failBind = true;
  await idField().fire('paste',{clipboardData:{getData:()=>'9000000000007'}});
  await tick();
  const failedSave = evaluate('queue[0].promise').catch(error => error);
  let syncError;
  const assertSyncRejected = assert.rejects(evaluate('syncTasks()'),error => {
    assert.match(error.message,/^同步已取消，自动保存失败。/);
    assert.equal(error.cause?.message,'宝贝 ID 已绑定其他目录');
    syncError = error;
    return true;
  });
  assert.equal(syncButton.disabled,true);
  releaseBind(); await assertSyncRejected; await idle();
  assert.equal(syncError.cause,await failedSave,'sync preserves the original save error');
  assert.equal(syncRequests().length,1);
  assert.equal(syncButton.disabled,false);
  bindGate = new Promise(resolve => { releaseBind = resolve; }); failBind = true;
  await idField().fire('paste',{clipboardData:{getData:()=>'9000000000005'}});
  await tick();
  const rejectedSync = syncButton.click();
  releaseBind(); await rejectedSync; await idle();
  assert.equal(syncRequests().length,1,'rejected saves must cancel the pending sync');
  assert.match(ids.message.textContent,/同步.*保存失败/);
  await syncButton.click();
  assert.equal(syncRequests().length,1,'a remaining binding draft must not sync the old ID');
  await idField().fire('paste',{clipboardData:{getData:()=>'9000000000006'}});
  await syncButton.click();
  assert.equal(syncRequests().length,2,'corrected draft allows sync again');
  assert.match(ids.message.textContent,/已同步/);
  // The only unfinished item in the filter is never selected as its own successor.
  backend.items[0].bound = false; backend.items[1].bound = false;
  await ids.refresh.click();
  ids.filter.value = 'draft'; await ids.filter.fire('change');
  await selectSidebar(sidebarRow('款A'));
  await ids['next-pending'].click(); assert.equal(evaluate('current.folder_name'),'款B');
  await ids['next-pending'].click(); assert.equal(evaluate('current.folder_name'),'款A');
  ids.search.value = '款A'; await ids.search.fire('input');
  evaluate("message('其他款的错误提示',true)");
  const beforeNext = byClass(ids.workspace,'setup');
  await ids['next-pending'].click();
  assert.equal(byClass(ids.workspace,'setup'),beforeNext,'do not render the same current item again');
  assert.match(ids['next-pending-status'].textContent,/没有下一待处理款/);
  assert.equal(ids.message.textContent,'其他款的错误提示');
  ids.search.value = '款B'; await ids.search.fire('input');
  await ids['next-pending'].click(); assert.equal(evaluate('current.folder_name'),'款B','if current is filtered out, pick first visible pending item');
  assert.equal(ids['next-pending-status'].hidden,true);
  ids.search.value = ''; ids.filter.value = 'all'; await ids.search.fire('input');
  assert.ok(find(sidebarRow('款A'), n => n.textContent === '待绑 ID' && n.classList.contains('invalid')));
  await selectSidebar(sidebarRow('款A'));
  const oldFolder = '款A', newFolder = '1234567890000_款A';
  const indexBeforeRename = ids.items.children.indexOf(sidebarRow(oldFolder));
  evaluate(`const beforeRename = getRow('${oldFolder}');
    updateItem(frozenTarget(beforeRename), {...beforeRename, folder_name:'${newFolder}', bound:true});
    renderItems();`);
  assert.equal(ids.items.children.indexOf(sidebarRow(newFolder)), indexBeforeRename);
  assert.equal(evaluate('current.folder_name'), newFolder);
  assert.ok(sidebarRow(newFolder).classList.contains('active'));
  backend.items[0].folder_name = newFolder; backend.items[0].bound = true;
  await ids.refresh.click();
  assert.equal(ids.items.children[0].dataset.folder, '款B', 'refresh recalculates urgency');
  assert.equal(evaluate('current.folder_name'), newFolder);

  // Desktop-to-organizer deep links (hashchange + one-shot initial_focus on state reload).
  windows.location = {hash: '#folder=' + encodeURIComponent(newFolder) + '&module=sku_images', pathname: '/', search: ''};
  let replacedUrl = null;
  windows.history = {replaceState(_s, _t, url) { replacedUrl = url; windows.location.hash = ''; }};
  await windows.fire('hashchange');
  assert.equal(evaluate('current.folder_name'), newFolder);
  assert.ok(moduleBox('sku_images').scrolled);
  assert.equal(replacedUrl, '/');
  assert.equal(windows.location.hash, '');
  backend.initial_focus = {item_id: '款A', module: 'detail'};
  await ids.refresh.click();
  delete backend.initial_focus;
  assert.equal(evaluate('current.folder_name'), newFolder);
  assert.ok(moduleBox('detail').scrolled);
  assert.ok(card('tall.jpg').classList.contains('skip-highlight'));

  windows.location.hash = '#folder=不存在&item_id=123456789999&module=detail';
  await ids.refresh.click();
  assert.equal(evaluate('current'), null);
  assert.match(ids.message.textContent, /未在当前素材根目录找到目标款/);
  assert.ok(ids.message.className.includes('error'));
  assert.equal(find(ids.workspace, n => n.id === 'module-detail'), undefined);

  const originalItems = backend.items;
  backend.items = [
    {...item('供应商款', 'conflict-b'), item_id: 'B'},
    {...item('A_旧图', 'old-a'), item_id: 'A'},
  ];
  const conflictFocus = {folder:'供应商款', item_id:'A', module:'detail'};
  backend.initial_focus = conflictFocus;
  await ids.refresh.click();
  delete backend.initial_focus;
  function assertBindingConflict() {
    assert.equal(evaluate('current'), null);
    assert.ok(ids.message.classList.contains('error'));
    assert.match(ids.message.textContent, /素材绑定冲突.*供应商款.*ID B.*任务预期商品 ID A/);
    assert.ok(ids.items.children.every(node => !node.classList.contains('active')));
    assert.equal(find(ids.workspace, n => n.id === 'module-detail'), undefined);
  }
  assertBindingConflict();
  windows.location.hash = '#folder=不存在&item_id=A&module=detail';
  await ids.refresh.click();
  assert.equal(evaluate('current'), null);
  assert.match(ids.message.textContent, /未在当前素材根目录找到目标款.*不存在/);
  backend.initial_focus = {item_id:'A', module:'detail'};
  await ids.refresh.click();
  delete backend.initial_focus;
  assert.equal(evaluate('current.folder_name'), 'A_旧图');
  windows.location.hash = '#' + new URLSearchParams(conflictFocus);
  await windows.fire('hashchange');
  assertBindingConflict();
  backend.items[0].bound = false;
  backend.items[0].item_id = '';
  backend.initial_focus = conflictFocus;
  await ids.refresh.click();
  delete backend.initial_focus;
  assert.equal(evaluate('current.folder_name'), '供应商款');
  backend.items = originalItems;

  // Even an error response with no organizer state exposes navigation.
  for (const code of [400, 409]) {
    evaluate("state = null; studioConsole = '';");
    ids['studio-nav'].hidden = true;
    stateError = code;
    let destination = '';
    windows.location.assign = url => { destination = url; };
    await ids.refresh.click();
    assert.equal(ids['studio-nav'].hidden, false);
    await ids['nav-console'].click();
    assert.equal(destination, '/console');
  }
  stateError = 0;
  backend.console_url = '/console';
  await ids.refresh.click();
  assert.equal(ids['sync-tasks'].textContent, '完成整理，去检查方案');
  assert.ok(ids['sync-ready'].disabled);
  backend.items[0].modules.size_chart.status = 'ready';
  backend.items[0].is_ready = true;
  await ids.refresh.click();
  let syncDestination = '';
  windows.location.assign = url => { syncDestination = url; };
  await ids['sync-ready'].click();
  assert.equal(syncRequests().at(-1).body.only_ready, true);
  assert.match(syncDestination, /^\/console#synced=\d+&pending=1$/);
  const originalFetch = context.fetch;
  syncDestination = '';
  for (const errors of [[], ['示例款：完整检查未通过，未同步（主图损坏）']]) {
    let refreshed = false;
    context.fetch = (url, opts) => {
      if (url === '/api/sync_tasks') return response({imported:0, errors});
      if (url === '/api/state?fast=1') refreshed = true;
      return originalFetch(url, opts);
    };
    await ids['sync-ready'].click();
    assert.equal(syncDestination, '');
    assert.ok(refreshed && ids.message.classList.contains('error'));
    assert.ok(ids.message.textContent.includes(errors[0] || '当前没有通过完整检查的就绪款可同步'));
  }
  context.fetch = (url, opts) => url === '/api/sync_tasks' ? response({imported:0,errors:['重复宝贝ID']}) : originalFetch(url, opts);
  await ids['sync-tasks'].click();
  assert.equal(syncDestination, '');
  assert.match(ids.message.textContent, /重复宝贝ID/);
  assert.ok(ids.message.classList.contains('error'));
  context.fetch = originalFetch;
  const workspaceImage = () => find(ids.workspace, n => n.tagName === 'IMG' && n.src?.startsWith('/image?'));
  await ids['dismiss-message'].click();
  imageError = '素材文件不存在';
  await workspaceImage().fire('error');
  assert.equal(ids.message.textContent, '');
  for (const [nextScope, error, warning, preview] of [
    ['scope-b', '', /店铺空间或素材目录已切换，请刷新页面/, false],
    ['scope-c', '请先在主控台选择有效的素材根目录', /素材目录已切换或失效，请刷新后返回主控台核对/, true],
  ]) {
    if (preview) {
      evaluate("openLightbox({url:'/image?path=main.jpg&v=1', name:'main.jpg'})");
      assert.ok(ids['lightbox-dialog'].open);
    }
    const oldImage = preview ? ids['lightbox-image'] : workspaceImage();
    const previousScope = backend.scope;
    assert.equal(scopeFromImage(oldImage.src), previousScope);
    backend.scope = nextScope;
    imageError = error;
    ids['studio-nav'].hidden = true;
    await oldImage.fire('error');
    assert.match(ids.message.textContent, warning);
    assert.ok(ids.message.classList.contains('error'));
    assert.ok(!ids['lightbox-dialog'].open);
    assert.equal(ids['studio-nav'].hidden, false);
    assert.equal(scopeFromImage(requests.at(-1).url), previousScope);
    assert.equal(requests.at(-1).options.cache, 'no-store');
    await ids.refresh.click();
    assert.equal(scopeFromImage(workspaceImage().src), nextScope);
    await ids['dismiss-message'].click();
  }

  const openingTag = id => html.match(new RegExp(`<[^>]+\\sid="${id}"[^>]*>`))[0];
  assert.match(openingTag('lightbox-dialog'),/\sclosedby="any"(?:\s|>)/);
  assert.doesNotMatch(openingTag('crop-dialog'),/\sclosedby(?:\s|=|>)/);
  assert.doesNotMatch(openingTag('chart-review-dialog'),/\sclosedby(?:\s|=|>)/);
  assert.equal([...html.matchAll(/\sclosedby(?:\s|=|>)/gi)].length,1);
  for (const id of ['crop-full','split-confirm','split-cancel','crop-confirm','crop-cancel','chart-review-approve','chart-review-cancel','chart-review-reload','lightbox-close']) {
    assert.match(openingTag(id),/\stype="button"(?:\s|>)/);
  }
  for (const [id,dialog] of [['split-cancel','split-preview-dialog'],['crop-cancel','crop-dialog'],['chart-review-cancel','chart-review-dialog'],['lightbox-close','lightbox-dialog']]) {
    assert.match(openingTag(id),new RegExp(`\\scommandfor="${dialog}"(?:\\s|>)`));
    assert.match(openingTag(id),/\scommand="close"(?:\s|>)/);
  }
  // Unsafe text is always text; static contracts are checked independently of event fixture.
  for (const sink of ['innerHTML','outerHTML','insertAdjacentHTML','document.write','eval(']) assert.ok(!source.includes(sink),sink);
  assert.ok(!/renderReview|review_save|api\('recognize'/.test(source)); assert.ok(!/https:\/\/|\son\w+\s*=/i.test(html));
  const css = fs.readFileSync(cssPath,'utf8'); assert.match(css,/\.phone\{width:375px/); assert.match(css,/\.phone img\{display:block;width:100%;height:auto;margin:0;padding:0;border:0/);
  assert.match(css, /@container panorama \(inline-size >= 780px\)/);
  assert.match(css, /@container panorama-side \(inline-size >= 400px\)/);
  assert.match(css, /\.panorama-side>#module-sku_images\{flex:\s*1\.1 1 0/);
  for (const legacyHex of ['#edf4f0', '#e5f2eb', '#1f483b', '#359477']) assert.ok(!css.includes(legacyHex), 'legacy green hex removed: ' + legacyHex);
  console.log('DOM contract passed: revision chain, item isolation, undo, clear, upload splitting/abort, 409 cancellation, slots, preview, SKU safety, crop, XSS');
})().catch(error => { console.error(error); process.exitCode = 1; });
