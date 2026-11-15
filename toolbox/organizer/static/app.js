'use strict';
// 只用 textContent 构造动态文本。图片 URL 仅由本地 API 生成，不显示远程首图。
const $ = id => document.getElementById(id);
const MODULES = ['images_34','images_11','long_image','video','detail','sku_images','size_chart'];
const LABELS = {images_34:'3:4 主图',images_11:'1:1 主图',long_image:'宝贝长图',video:'主图视频',detail:'详情图',sku_images:'SKU 颜色图',size_chart:'尺码表'};
let state = null, current = null, csrf = '', busy = false, dirty = false, revision = 0;
const drafts = new Map();
function el(tag, text, cls) { const node = document.createElement(tag); if (text !== undefined) node.textContent = text; if (cls) node.className = cls; return node; }
function append(parent, ...children) { children.forEach(child => parent.appendChild(child)); return parent; }
function message(text, error = false) { $('message').textContent = text; $('message').className = error ? 'error' : ''; }
function button(label, action, cls) { const node = el('button', label, cls); node.type = 'button'; node.addEventListener('click', () => run(action)); return node; }
function input(value = '', placeholder = '') { const node = el('input'); node.value = value; node.placeholder = placeholder; return node; }
function img(info) { const node = el('img'); node.src = info.url; node.alt = info.name; node.loading = 'lazy'; return node; }
function panel(title, parent = $('workspace')) { const box = el('section', undefined, 'panel'); append(box, el('h2', title)); parent.appendChild(box); return box; }
function bar(parent, ...children) { return append(parent, append(el('div', undefined, 'bar'), ...children)); }
function status(parent, value) { parent.appendChild(el('p', `${({ready:'● 可用',invalid:'● 需处理',no_material:'○ 无素材'})[value.status] || value.status}　${(value.reasons || []).join('；')}`, `module-status ${value.status}`)); }
async function api(action, data = null) {
  const options = {credentials:'same-origin',headers:{}};
  let url = '/api/' + action;
  if (data !== null) { options.method = 'POST'; options.headers = {'Content-Type':'application/json','X-Organizer-Token':csrf}; options.body = JSON.stringify({...data,scope:state.scope}); }
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '本地请求失败');
  return result;
}
async function run(action) {
  if (busy) return;
  busy = true;
  try { await action(); } catch (error) { message(error.message, true); }
  finally { busy = false; }
}
function reorder(files, selected, before) {
  const moving = files.filter(name => selected.has(name));
  if (selected.has(before)) return files.slice();
  const others = files.filter(name => !selected.has(name));
  const position = before === null ? others.length : others.indexOf(before);
  others.splice(position < 0 ? others.length : position, 0, ...moving);
  return others;
}
function preview(phone, names, infos) {
  phone.replaceChildren();
  names.forEach(name => { if (infos.has(name)) phone.appendChild(img(infos.get(name))); });
}
async function refresh(selectName = current && current.folder_name) {
  const requestRevision = ++revision;
  const result = await api('state');
  if (requestRevision !== revision) return;
  if (!state || state.scope !== result.scope) drafts.clear();
  state = result; csrf = result.csrf_token;
  $('space').textContent = result.space_name; $('root').textContent = result.root;
  $('write-state').textContent = result.write_locked ? '跑批 / 切换中 · 仅可浏览' : '本地工作区 · 可整理';
  dirty = drafts.size > 0; current = null; renderItems();
  const chosen = result.items.find(row => row.folder_name === selectName);
  if (chosen && !chosen.error) { current = chosen; renderItem(); }
  else $('workspace').replaceChildren(el('div', '从左侧选择一款，开始整理。', 'empty'));
  message(`已刷新 ${result.items.length} 款。整理完成后请保存顺序、同步任务并重新预检。`);
}
function renderItems() {
  const nav = $('items'); nav.replaceChildren();
  if (!state) return;
  const query = $('search').value.toLocaleLowerCase(), filter = $('filter').value;
  state.items.forEach(row => {
    const states = Object.values(row.modules).map(value => value.status);
    const invalid = states.includes('invalid') || row.loose_count > 0 || row.png_count > 0 || row.untracked_count > 0;
    if (filter === 'draft' && row.bound || filter === 'invalid' && !invalid || filter === 'ready' && (!row.bound || invalid || !states.includes('ready'))) return;
    if (!`${row.folder_name} ${row.item_id} ${(row.catalog_match || {}).title || ''}`.toLocaleLowerCase().includes(query)) return;
    const node = button('', async () => {
      if (dirty && !confirm('当前顺序尚未保存，放弃这些调序并切换款？')) return;
      if (row.error) { message(row.error, true); return; }
      drafts.clear(); current = row; dirty = false; renderItems(); renderItem();
    }, 'item' + (current && current.folder_name === row.folder_name ? ' active' : ''));
    append(node, el('div', row.folder_name, 'item-name'),el('div', row.bound ? row.item_id : '待绑定宝贝 ID', 'badge'),el('div',(row.catalog_match || {}).title || '', 'item-title'));
    const lights = el('div',undefined,'lights');
    MODULES.forEach(module => {const dot = el('span',undefined,'light ' + row.modules[module].status); dot.title = `${LABELS[module]}：${row.modules[module].status}`; lights.appendChild(dot);});
    append(node,lights); nav.appendChild(node);
  });
}
async function mutate(action, data = {}) {
  if (state.write_locked) throw new Error('跑批或切换空间期间暂时禁止写入，请等待后刷新。');
  if (dirty && action !== 'order') throw new Error('请先保存各模块的调序，再执行其他整理操作。');
  const result = await api(action, {folder_name:current && current.folder_name,...data});
  if (action === 'order') drafts.delete(data.module);
  await refresh(result && result.folder_name || current && current.folder_name);
  return result;
}
function renderItem() {
  $('workspace').replaceChildren();
  const row = current, bind = panel('01　款信息与宝贝 ID');
  append(bind,el('p',row.folder_name),el('p',(row.catalog_match || {}).title || '本店索引中暂无商品标题', 'hint'));
  const id = input(row.item_id,'输入宝贝 ID'), note = input(row.note,'目录备注');
  bar(bind,id,note,button(row.bound ? '修改 ID / 备注' : '绑定宝贝 ID',()=>mutate('bind',{item_id:id.value,note:note.value})));
  if (!row.bound) {
    append(bind,el('p','本店匹配候选（请核对商品后绑定）','hint'));
    row.candidates.forEach(entry => bar(bind,button(`${entry.item_id} · ${entry.title} · ${entry.outer_id}`,()=>mutate('bind',{item_id:entry.item_id}))));
    const query = input(row.note,'搜索 ID、款号或标题'), results = el('div');
    bar(bind,query,button('搜索本店商品索引',async()=>{results.replaceChildren();const entries = await api('catalog_search?query='+encodeURIComponent(query.value));entries.forEach(entry=>results.appendChild(button(`${entry.item_id} · ${entry.title}`,()=>mutate('bind',{item_id:entry.item_id}))));}));
    bind.appendChild(results);
  }
  renderLoose(row); ['images_34','images_11'].forEach(module=>renderOrdered(row,module));
  const long = panel('04　宝贝长图'); status(long,row.modules.long_image);
  const longStrip = el('div',undefined,'strip'); row.modules.long_image.files.forEach(info=>longStrip.appendChild(card(info))); long.appendChild(longStrip);
  renderOrdered(row,'detail'); renderSKU(row); renderChart(row);
  const video = panel('主图视频'); status(video,row.modules.video);
}
function card(info) {
  const node = el('div',undefined,'card');
  append(node,img(info),el('p',info.name),el('p',`${info.width || '?'} × ${info.height || '?'} · ${info.format || '?'} · ${(info.bytes / 1024).toFixed(0)} KB`,'hint'));
  if (!info.ratio_ok || info.error) node.appendChild(el('p',info.error || '比例不合格','warning'));
  if (info.too_tall) node.appendChild(el('p','超长切片：高 / 宽 > 2，预检将跳过','warning'));
  return node;
}
function renderLoose(row) {
  const box = panel('02　PNG 转换与散落图归档');
  append(box,el('p',`待转 PNG ${row.png_count} 张 · 根目录散落图 ${row.loose_count} 张`,'hint'));
  bar(box,button('一键 PNG 转高清真 JPG',()=>mutate('convert')));
  const assignments = [];
  row.loose_files.forEach(info=>{
    const line = el('div',undefined,'loose-row'), select = el('select');
    ['images_11','images_34','long_image','detail'].forEach(module=>{const option = el('option',LABELS[module]);option.value=module;select.appendChild(option);});
    select.value = info.recommended_module || 'detail';
    assignments.push({info,select});
    append(line,img(info),el('span',`${info.name}　${info.width}×${info.height} ${info.format}`,'filename'),select);box.appendChild(line);
  });
  if(assignments.length)bar(box,button('应用以上比例归档方案',()=>mutate('route',{assignments:assignments.map(({info,select})=>({file:info.name,target_module:select.value}))})));
}
function renderOrdered(row,module) {
  const value = row.modules[module], detail = module === 'detail';
  const box = panel(`${detail ? '05　详情图分屏工作台' : '03　' + LABELS[module] + '拖拽调序'}`);
  status(box,value); (value.warnings || []).forEach(text=>box.appendChild(el('p',text,'warning')));
  const infos = new Map(value.files.map(info=>[info.name,info]));
  let ordered = value.ordered_files.filter(name=>infos.has(name));
  let disabled = value.disabled_files.filter(name=>infos.has(name));
  let untracked = value.files.map(info=>info.name).filter(name=>!ordered.includes(name) && !disabled.includes(name));
  if (drafts.has(module)) ({ordered, disabled, untracked} = drafts.get(module));
  let selected = new Set(), anchor = null;
  const controls = el('div',undefined,'bar'); box.appendChild(controls);
  const body = el('div',undefined,detail ? 'detail-split' : '');box.appendChild(body);
  const left = el('div'), enabledArea = el('div',undefined,detail ? 'grid' : 'strip'), reserve = el('div',undefined,'grid');
  append(left,enabledArea,el('h3','备选 / 待归位（禁用保留原图）'),reserve);body.appendChild(left);
  const phone = el('div',undefined,'phone');
  if(detail)append(body,append(el('div',undefined,'phone-frame'),el('p','375px 手机预览 · 启用切片无缝拼接','hint'),phone));
  function changed() { drafts.set(module, {ordered, disabled, untracked}); dirty = true; draw(); message('顺序已调整，点击该模块的“保存顺序（零改名）”生效。'); }
  function draw() {
    enabledArea.replaceChildren();reserve.replaceChildren();
    ordered.forEach((name,index)=>{
      const info = infos.get(name), node = card(info);node.draggable=true;
      if(selected.has(name))node.classList.add('selected');
      node.dataset.filename=name;append(node,el('span',index===0?'1 首图':String(index+1),'number'));
      node.addEventListener('click',event=>{
        if(event.target.tagName==='BUTTON')return;
        if(detail && event.shiftKey && anchor!==null){const a=ordered.indexOf(anchor),b=ordered.indexOf(name);ordered.slice(Math.min(a,b),Math.max(a,b)+1).forEach(n=>selected.add(n));}
        else if(event.ctrlKey || event.metaKey){if(selected.has(name))selected.delete(name);else selected.add(name);}
        else selected=new Set([name]);
        anchor=name;draw();
      });
      node.addEventListener('dragstart',event=>{if(!selected.has(name))selected=new Set([name]);event.dataTransfer.setData('text/plain',name);event.dataTransfer.effectAllowed='move';});
      node.addEventListener('dragover',event=>event.preventDefault());
      node.addEventListener('drop',event=>{event.preventDefault();event.stopPropagation();if(!infos.has(event.dataTransfer.getData('text/plain')))return;ordered=reorder(ordered,selected,name);changed();});
      const actions=el('div',undefined,'bar');
      append(actions,button('设为首图',()=>{ordered=[name,...ordered.filter(n=>n!==name)];changed();}),button('禁用',()=>{ordered=ordered.filter(n=>n!==name);disabled.push(name);selected.delete(name);if(anchor===name)anchor=null;changed();}));
      if(detail)actions.appendChild(button('设为尺码表',()=>mutate('extract',{source_relpath:info.relpath})));
      append(node,actions);enabledArea.appendChild(node);
    });
    [...disabled,...untracked].forEach(name=>{
      const node=card(infos.get(name));node.classList.add(disabled.includes(name)?'disabled':'untracked');
      append(node,el('p',disabled.includes(name)?'已禁用':'新增未确认','warning'),button('启用并排到末尾',()=>{disabled=disabled.filter(n=>n!==name);untracked=untracked.filter(n=>n!==name);ordered.push(name);changed();}));
      if(untracked.includes(name))node.appendChild(button('确认禁用',()=>{untracked=untracked.filter(n=>n!==name);disabled.push(name);changed();}));
      reserve.appendChild(node);
    });
    if(detail)preview(phone,ordered,infos);
  }
  enabledArea.addEventListener('dragover',event=>event.preventDefault());
  enabledArea.addEventListener('drop',event=>{event.preventDefault();if(infos.has(event.dataTransfer.getData('text/plain'))){ordered=reorder(ordered,selected,null);changed();}});
  append(controls,button('保存顺序（零改名）',()=>{if(untracked.length)throw new Error('请先启用或禁用所有新增文件');return mutate('order',{module,ordered_files:ordered,disabled_files:disabled});},'primary'),button('确认全部现有图并按当前顺序启用',()=>{ordered=[...ordered,...disabled,...untracked];disabled=[];untracked=[];changed();}),button('物理重编号（01_...）',async()=>{if(dirty)throw new Error('请先保存当前顺序，再物理重编号');if(confirm('按已保存顺序物理重命名？不需要改名时可直接保存顺序。'))await mutate('renumber',{module});}));
  draw();
}
function renderSKU(row) {
  const box=panel('06　SKU 颜色映射'),value=row.modules.sku_images;status(box,value);
  const colors=(row.catalog_match || {}).colors || [], mappings=[];
  append(box,el('p',colors.length?'使用本店离线索引中的精确颜色名。':'暂无线上颜色索引，可先同步历史留底或手输精确颜色名。','hint'));
  const list=el('datalist');list.id='sku-colors';colors.forEach(color=>{const option=el('option');option.value=color;list.appendChild(option);});box.appendChild(list);
  [...value.files,...row.loose_files].forEach(info=>{
    const node=card(info),field=input(info.color_name || '', '点选或输入精确颜色名');field.setAttribute('list','sku-colors');
    const hint=el('p',undefined,'hint');function mark(){hint.textContent=colors.includes(field.value)?'✓ 命中线上精确颜色':'⚠ 尚未命中线上颜色，请核对';}mark();field.addEventListener('input',mark);
    append(node,field,hint);box.appendChild(node);mappings.push({info,field});
  });
  bar(box,button('应用 SKU 颜色命名',()=>mutate('sku',{mappings:mappings.filter(v=>v.field.value).map(({info,field})=>({source_relpath:info.relpath,color_name:field.value}))})));
}
function renderChart(row) {
  const box=panel('07　尺码表识取与人工核对'),value=row.modules.size_chart;status(box,value);
  append(box,el('p',`审核状态：${value.review_status}`,'hint'));
  value.files.forEach(info=>{const node=img(info);node.className='chart-source';box.appendChild(node);});
  const candidates=el('div'),review=el('div');
  bar(box,button('自动扫描详情图中的尺码表',async()=>{
    candidates.replaceChildren();message('正在离线扫描，请稍候…');const results=await api('candidates',{folder_name:row.folder_name});
    if(!results.length)candidates.appendChild(el('p','未发现高频词候选，可在详情图直接点击“设为尺码表”。'));
    results.forEach(info=>{const node=card(info),crop=input(JSON.stringify(info.suggested_crop_box || []),'[左,上,右,下]');append(node,el('p',(info.hit_words || []).join(' / ')+' '+(info.text_preview || info.error || '')),crop,button('按此裁剪框提取',()=>mutate('extract',{source_relpath:info.relpath,crop_box:JSON.parse(crop.value)})),button('整图提取',()=>mutate('extract',{source_relpath:info.relpath})));candidates.appendChild(node);});message('扫描完成，请核对候选图与裁剪范围。');
  }));
  // 任何图片均可由款内相对路径指定，不能读取工作区外文件。
  const source=input('','指定款内图片相对路径，例如 详情图/03.jpg'),crop=input('','可选裁剪框 [左,上,右,下]');
  bar(box,source,crop,button('提取指定图片为尺码表',()=>mutate('extract',{source_relpath:source.value,crop_box:crop.value?JSON.parse(crop.value):null})));
  const weight=el('input');weight.type='checkbox';const weightLabel=append(el('label'),weight,el('span','体重原图为斤 → kg（÷2）'));
  bar(box,weightLabel,button('OCR 识别并打开核对表',async()=>{
    message('正在离线 OCR 识别…');const result=await api('recognize',{folder_name:row.folder_name,weight_jin_to_kg:weight.checked});renderReview(review,result,row.folder_name);message('请逐格核对红色可疑项与原图，确认后保存。');
  }));
  append(box,candidates,review);
}
function renderReview(parent,result,folder) {
  parent.replaceChildren();const image=el('img');image.src=result.preview_png;image.alt='尺码表识别区域';image.className='review-preview';parent.appendChild(image);
  const wrapper=el('div',undefined,'review-table'),table=el('table'),headers=[],rows=[];
  const header=el('tr');result.headers.forEach(value=>{const field=input(value);headers.push(field);append(header,append(el('th'),field));});table.appendChild(header);
  result.rows.forEach((values,r)=>{const line=el('tr'),fields=[];values.forEach((value,c)=>{const field=input(value);if(result.suspects.some(pair=>pair[0]===r && pair[1]===c))field.classList.add('suspect');fields.push(field);append(line,append(el('td'),field));});rows.push(fields);table.appendChild(line);});
  append(wrapper,table);parent.appendChild(wrapper);
  const confirmed=el('input');confirmed.type='checkbox';bar(parent,append(el('label'),confirmed,el('span','我已对照截图逐格人工核对，确认通过')));
  bar(parent,button('人工确认通过并保存 尺码表.json',async()=>{if(!confirmed.checked)throw new Error('请先逐格核对并勾选人工确认');await mutate('review_save',{folder_name:folder,headers:headers.map(v=>v.value),rows:rows.map(row=>row.map(v=>v.value)),screenshot_sha256:result.screenshot_sha256,review_identity:result.review_identity,processing:result.processing,confirmed:true});},'primary'));
}
$('search').addEventListener('input',renderItems);$('filter').addEventListener('change',renderItems);
$('refresh').addEventListener('click',()=>run(async()=>{if(!dirty || confirm('放弃未保存的排序并刷新？')){drafts.clear();await refresh();}}));
$('catalog-sync').addEventListener('click',()=>run(async()=>{const result=await mutate('catalog_sync');message(`本店历史索引已同步 ${result.imported} 个宝贝。\n${result.warnings.join('\n')}`);}));
$('sync-tasks').addEventListener('click',()=>run(async()=>{if(dirty)throw new Error('请先保存调序结果，再同步任务');const result=await mutate('sync_tasks');message(`已同步 ${result.imported} 个任务，回到桌面点击刷新并重新预检。\n${result.errors.join('\n')}`);}));
$('catalog-file').addEventListener('change',()=>run(async()=>{
  const file=$('catalog-file').files[0];if(!file)return;if(file.size>16*1024*1024)throw new Error('商品表不能超过16MB');
  const bytes=new Uint8Array(await file.arrayBuffer());let binary='';bytes.forEach(byte=>binary+=String.fromCharCode(byte));
  const result=await mutate('catalog_import',{filename:file.name,content_base64:btoa(binary)});message(`导入 ${result.imported} 条。\n${result.warnings.join('\n')}`);$('catalog-file').value='';
}));
window.addEventListener('beforeunload',event=>{if(dirty){event.preventDefault();event.returnValue='';}});
run(()=>refresh());
