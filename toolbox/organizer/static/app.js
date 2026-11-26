'use strict';
// 动态内容统一创建节点；只使用本机受控图片地址。
const $ = id => document.getElementById(id);
const MODULES = ['images_34','images_11','long_image','video','detail','sku_images','size_chart'];
const LABELS = {images_34:'3:4 主图',images_11:'1:1 主图',long_image:'宝贝长图',video:'主图视频',detail:'详情图',sku_images:'SKU 颜色图',size_chart:'尺码表'};
const SHORT = ['3:4','1:1','长图','视频','详情','SKU','尺码表'];
const INTERNAL = 'application/x-organizer-cards';
const BATCH_BYTES = 15 * 1024 * 1024;
let state = null, current = null, csrf = '', refreshSerial = 0, opSerial = 0;
let pumping = false, refreshing = false, globalBusy = false, syncingTasks = false, errorVisible = false, cropSession = null, chartSession = null, chartReqSeq = 0, draggingModule = '';
let displayOrder = [];
let studioConsole = '', imageScopeProbe = null, expiredImageScope = '';
let lastSyncError = '';
const dialogFocus = new Map();
const queue = [], drafts = new Map(), histories = new Map(), selections = new Map(), views = new Map(), recovering = new Set();
function el(tag, text, cls) { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; }
function append(parent, ...children) { children.forEach(n => parent.appendChild(n)); return parent; }
function input(value = '', placeholder = '') { const n = el('input'); n.value = value || ''; n.placeholder = placeholder; return n; }
function organizerMessage(text) {
  const message = studioConsole ? String(text ?? '').replaceAll('桌面工具箱', '主控台').replaceAll('桌面端', '主控台') : String(text ?? '');
  return message.replaceAll('.originals/', '原图备份').replaceAll('.order.json', '图片排序清单')
    .replaceAll('review_identity', '审核稿版本').replaceAll('预检', '素材检查').replaceAll('回读', '保存后复查');
}
function message(text, error = false) { if (errorVisible && !error) return; errorVisible = error; $('message').textContent = organizerMessage(text); $('message').className = error ? 'error' : ''; }
async function run(action) { try { return await action(); } catch (error) { message(error.message, true); } }
function button(text, action, cls) { const n = el('button', text, cls); n.type = 'button'; n.addEventListener('click', () => run(action)); return n; }
function busyButton(text, action, cls) {
  const n = el('button', text, cls); n.type = 'button';
  n.addEventListener('click', () => run(async () => { n.disabled = true; try { return await action(); } finally { n.disabled = false; } }));
  return n;
}
function bar(parent, ...children) { return append(parent, append(el('div', undefined, 'bar'), ...children)); }
function panel(title, parent, module) {
  const box = el('section', undefined, 'panel'); if (module) { box.id = 'module-' + module; box.dataset.module = module; }
  const head = el('div', undefined, 'module-head'), titleGroup = append(el('div', undefined, 'title-group'), el('h2', title)), actions = el('div', undefined, 'bar head-actions');
  box._head = head; box._titleGroup = titleGroup; box._actions = actions; append(box, append(head, titleGroup, actions)); parent.appendChild(box); return box;
}
function swapNode(oldNode, newNode) {
  if (!oldNode || !oldNode.parentNode || !newNode) return;
  if (typeof oldNode.replaceWith === 'function') { oldNode.replaceWith(newNode); return; }
  const parent = oldNode.parentNode, children = Array.from(parent.children), idx = children.indexOf(oldNode);
  if (idx < 0) return;
  children[idx] = newNode; parent.replaceChildren(...children);
}
function reportImageScope(img) {
  const {imageScope: scope, imageUrl: url} = img.dataset;
  if (!studioConsole || !img.src || !scope || state?.scope !== scope || expiredImageScope === scope || imageScopeProbe) return;
  imageScopeProbe = fetch(url, {credentials:'same-origin', cache:'no-store'}).then(async response => {
    let warning = '';
    if (response.status === 409) {
      warning = '店铺空间或素材目录已切换，请刷新页面。';
    } else if (response.status === 400) {
      const {error} = await response.json();
      if (/素材根目录|当前空间或素材目录/.test(error)) {
        warning = '当前空间或素材目录已切换或失效，请刷新后返回主控台核对。';
      }
    }
    if (warning && state?.scope === scope) {
      expiredImageScope = scope;
      const lightbox = $('lightbox-dialog');
      if (lightbox.open) lightbox.close();
      showStudioNavigation();
      message(warning, true);
    }
  }).catch(() => {}).finally(() => { imageScopeProbe = null; });
  return imageScopeProbe;
}
function setImageSource(img, url, thumbWidth = null) {
  if (typeof url !== 'string' || !url.startsWith('/image?')) return;
  const scope = state?.scope;
  const scoped = url + (scope ? '&scope=' + encodeURIComponent(scope) : '') + (thumbWidth ? '&w=' + thumbWidth : '');
  if (!img.dataset.imageUrl) img.addEventListener('error', () => reportImageScope(img));
  img.dataset.imageScope = scope || '';
  img.dataset.imageUrl = scoped;
  img.src = scoped;
}
function image(info, thumbWidth = 320, eager = false) {
  const n = el('img');
  n.draggable = false;
  setImageSource(n, info.url, thumbWidth);
  n.alt = info.name; n.decoding = 'async'; n.loading = eager ? 'eager' : 'lazy'; return n;
}
function key(folder, module, scope = state.scope) { return JSON.stringify([scope, folder, module]); }
function identity(scope, folder) { return JSON.stringify([scope, folder]); }
function uniqueId() { opSerial += 1; return 'op_' + Date.now().toString(36) + '_' + opSerial + '_' + Math.random().toString(36).slice(2, 12); }
function frozenTarget(row, module) { return Object.freeze({scope:state.scope, token:csrf, folder_name:row.folder_name, module}); }
function sameTarget(target) { return state && state.scope === target.scope; }
function getRow(folder) { return state.items.find(row => row.folder_name === folder); }
async function api(action, data = null, target = null) {
  const options = {credentials:'same-origin', headers:{}};
  if (data !== null) { options.method = 'POST'; options.headers = {'Content-Type':'application/json','X-Organizer-Token':target ? target.token : csrf}; options.body = JSON.stringify(data); }
  const response = await fetch('/api/' + action, options);
  if (response.headers?.get('X-Studio-Console') === '/console') showStudioNavigation();
  const result = await response.json();
  if (!response.ok) { const error = new Error(organizerMessage(result.error || '本地请求失败')); error.status = response.status; throw error; }
  return result;
}
function hasPending(target) { return queue.some(task => task.target.scope === target.scope && task.target.folder_name === target.folder_name); }
function clearItemMemory(target) {
  for (const map of [drafts, histories, selections]) for (const k of map.keys()) { const [scope, folder] = JSON.parse(k); if (scope === target.scope && folder === target.folder_name) map.delete(k); }
}
function fileSignature(value) { return value.files.map(info => [info.name, info.url]).sort((a,b) => String(a[0]).localeCompare(String(b[0]))).map(v => JSON.stringify(v)).join('|'); }
function updateItem(target, result) {
  if (!sameTarget(target) || !result || !result.modules) return;
  const old = getRow(target.folder_name), index = state.items.indexOf(old);
  if (index < 0) return;
  MODULES.forEach(module => {
    const k = key(target.folder_name, module, target.scope);
    if (fileSignature(old.modules[module]) !== fileSignature(result.modules[module])) { histories.delete(k); selections.delete(k); drafts.delete(k); }
  });
  state.items[index] = result;
  renderSyncControls();
  if (current && current.folder_name === target.folder_name) current = result;
  if (result.folder_name !== target.folder_name) {
    const displayIndex = displayOrder.indexOf(target.folder_name);
    if (displayIndex >= 0) displayOrder[displayIndex] = result.folder_name;
    clearItemMemory(target); cancelWaiting(target);
  }
}
function cancelWaiting(target) {
  for (let i = queue.length - 1; i >= 1; i--) {
    if (identity(queue[i].target.scope, queue[i].target.folder_name) === identity(target.scope, target.folder_name)) {
      const task = queue.splice(i, 1)[0]; task.reject(new Error('该款前序操作失败或目录已更名，后续操作已取消，请核对后重做。'));
    }
  }
}
async function recoverItem(target) {
  // 单款回读不覆盖其他款的乐观调序；状态读仅协调锁信息。
  let fresh = null;
  try { fresh = await api('item?folder_name=' + encodeURIComponent(target.folder_name) + '&scope=' + encodeURIComponent(target.scope) + '&fast=1'); } catch (error) { if (error.status !== 409 && error.status !== 400) throw error; }
  const latest = await api('state?fast=1');
  if (!sameTarget(target)) return;
  if (latest.scope !== target.scope) { applyState(latest); return; }
  state.rollback_conflicts = latest.rollback_conflicts; state.active_uploads = latest.active_uploads; state.write_locked = latest.write_locked; state.catalog_count = latest.catalog_count;
  if (fresh) updateItem(target, fresh);
  else { const row = latest.items.find(r => r.folder_name === target.folder_name); if (row) updateItem(target, row); else applyState(latest); }
  renderHeader(); renderItems(); if (current && current.folder_name === target.folder_name) renderItem(true);
}
function assertWritable(target) {
  if (!sameTarget(target)) throw new Error('空间已切换，请刷新后操作。');
  if (refreshing || globalBusy) throw new Error('正在刷新或同步工作区，请稍候再整理。');
  if (state.write_locked || (state.rollback_conflicts || []).some(c => c.folder_name === target.folder_name) || recovering.has(identity(target.scope, target.folder_name))) throw new Error('当前工作区已锁定或正在恢复，请等待或核对磁盘文件后解除锁定。');
}
function enqueueWrite({target, action, buildBody = () => ({}), execute = null, onSuccess = null, expectedRevision = null}) {
  const frozen = Object.freeze({...target});
  try { assertWritable(frozen); } catch (error) { return Promise.reject(error); }
  const task = {target:frozen, action, buildBody, execute, onSuccess, opId:uniqueId(), expectedRevision};
  Object.assign(task, Promise.withResolvers());
  queue.push(task); updateUnloadGuard(); message('自动保存已排队…'); pump(); return task.promise;
}
async function pump() {
  if (pumping) return;
  pumping = true;
  while (queue.length) {
    const task = queue[0], target = task.target;
    try {
      if (!sameTarget(target)) throw new Error('店铺空间或素材目录已切换，旧操作已取消。');
      const row = getRow(target.folder_name);
      if (!row || !row.revision) throw new Error('该款状态已失效，请刷新后操作。');
      // 首次发送才锁定版本：继承前驱成功回读的版本，之后不变。
      if (!task.expectedRevision) task.expectedRevision = row.revision;
      const send = (action, body, opId = task.opId) => api(action, {...body,scope:target.scope,folder_name:target.folder_name,module:target.module,expected_revision:task.expectedRevision,op_id:opId,fast:true}, target);
      const prevRow = getRow(target.folder_name), activeBefore = prevRow ? view(prevRow).activeSkuColor : null;
      const result = task.execute ? await task.execute(send, task) : await send(task.action, await task.buildBody());
      updateItem(target, result);
      const customMessage = task.onSuccess ? task.onSuccess(result) : null;
      queue.shift(); updateUnloadGuard();
      if (!hasPending(target)) for (const k of drafts.keys()) { const [scope, folder] = JSON.parse(k); if (scope === target.scope && folder === target.folder_name && !drafts.get(k).untracked.length) drafts.delete(k); }
      if (sameTarget(target)) {
        renderItems();
        if (current && (current.folder_name === target.folder_name || current.folder_name === (result || {}).folder_name)) {
          if (task.action === 'order' && !hasPending(target) && current.folder_name === target.folder_name) {
            const workspace = $('workspace'), modBox = $('module-' + target.module);
            if (modBox && modBox._syncOrderResult && workspace._syncSummary && modBox._syncOrderResult(current)) workspace._syncSummary(current);
            else renderItem(true);
          } else if (!hasPending(target)) {
            patchWorkspace(prevRow, current, activeBefore);
          } else {
            renderItem(true);
          }
        }
      }
      message(typeof customMessage === 'string' && customMessage ? customMessage : '已自动保存到本地。完成整理后同步任务并重新检查素材。'); task.resolve(result);
    } catch (error) {
      recovering.add(identity(target.scope, target.folder_name)); cancelWaiting(target); clearItemMemory(target);
      try { if (sameTarget(target)) await recoverItem(target); } catch (refreshError) { error.message += '；重新读取失败：' + refreshError.message; }
      message((error.status === 409 ? '版本或写锁冲突：' : '') + error.message + ' 后续排队操作已取消，请核对最新状态。', true);
      recovering.delete(identity(target.scope, target.folder_name)); queue.shift(); updateUnloadGuard(); task.reject(error);
    }
  }
  pumping = false;
}
function mutate(target, action, body = {}) { return enqueueWrite({target, action, buildBody:() => body}); }
async function globalWrite(action, body = {}, expected = null, hooks = null) {
  if (queue.length || refreshing || globalBusy) throw new Error('请等待自动保存、导入与同步完成后再执行全局操作。');
  if (expected && (!state || state.scope !== expected.scope || csrf !== expected.token)) {
    throw new Error('店铺空间或素材目录已切换，后续操作已停止。');
  }
  globalBusy = true; updateUnloadGuard();
  const scope = expected ? expected.scope : state.scope, token = expected ? expected.token : csrf;
  try {
    const result = await api(action, {...body, scope, op_id:uniqueId(), fast:true}, {token});
    if (hooks && hooks.onCommitted) hooks.onCommitted(result);
    await refresh();
    return result;
  }
  catch (error) { if (error.status === 409) await refresh(); throw error; }
  finally { globalBusy = false; updateUnloadGuard(); }
}
async function syncTasks(onlyReady = false) {
  const control = $('sync-tasks');
  if (!state || syncingTasks || (onlyReady ? $('sync-ready') : control).disabled) return;
  if (lastSyncError && $('message').textContent === lastSyncError) {
    errorVisible = false;
    message('');
  }
  lastSyncError = '';
  const scope = state.scope, token = csrf;
  let destination = '';
  $('sync-ready').disabled = true;
  syncingTasks = true; updateUnloadGuard();
  control.disabled = true;
  try {
    while (queue.length) {
      control.textContent = '等待自动保存…';
      try { await Promise.all(queue.map(task => task.promise)); }
      catch (error) { throw new Error('同步已取消，自动保存失败。' + error.message, { cause: error }); }
      if (state.scope !== scope || csrf !== token) throw new Error('工作区已切换，请在当前工作区重新点同步。');
    }
    const unsaved = state.items.find(row => {
      const itemView = views.get(identity(scope, row.folder_name));
      const draft = itemView && itemView.bindingDraft;
      return draft && (draft.item_id || row.item_id) && (draft.item_id !== row.item_id || draft.note !== row.note);
    });
    if (unsaved) throw new Error(`「${unsaved.folder_name}」的宝贝 ID 或备注尚未保存，请核对后再同步。`);
    control.textContent = '正在同步任务…';
    const result = await globalWrite('sync_tasks', {only_ready:onlyReady}, {scope, token});
    if (result.errors?.length) {
      lastSyncError = '已导入 ' + result.imported + ' 款，以下问题需处理：\n' + result.errors.join('\n');
      message(lastSyncError, true);
      return;
    }
    if (onlyReady && result.imported === 0) {
      lastSyncError = '当前没有通过完整检查的就绪款可同步，请刷新并核对红点款项。';
      message(lastSyncError, true);
      return;
    }
    if (state.console_url === '/console') {
      if (state.scope !== scope || csrf !== token) throw new Error('工作区已切换，请刷新任务。');
      destination = '/console#synced=' + result.imported + '&pending=' + result.unreviewed_chart_ids.length;
    } else {
      message('已同步 ' + result.imported + ' 个任务到桌面端。请在桌面端继续检查方案。');
    }
  } catch (error) {
    lastSyncError = error.message;
    throw error;
  } finally {
    syncingTasks = false; updateUnloadGuard();
    renderSyncControls();
    control.disabled = false;
  }
  if (destination) window.location.assign(destination);
}
function parseHashParams(raw) {
  const text = typeof raw === 'string' ? raw.replace(/^#/, '') : '';
  if (!text) return null;
  const params = {};
  for (const part of text.split('&')) {
    if (!part) continue;
    const eq = part.indexOf('=');
    const rawKey = eq >= 0 ? part.slice(0, eq) : part;
    const rawVal = eq >= 0 ? part.slice(eq + 1) : '';
    try {
      const keyName = decodeURIComponent(rawKey.replace(/\+/g, ' '));
      const val = decodeURIComponent(rawVal.replace(/\+/g, ' '));
      if (keyName && val) params[keyName] = val;
    } catch (_) {
      // 忽略格式异常的锚点参数。
    }
  }
  return (params.folder || params.item_id || params.module) ? params : null;
}
function consumeUrlFocus() {
  const loc = window && window.location;
  if (!loc || !loc.hash) return null;
  const parsed = parseHashParams(loc.hash);
  if (!parsed) return null;
  const nextUrl = (loc.pathname || '/') + (loc.search || '');
  if (window.history && typeof window.history.replaceState === 'function') {
    try { window.history.replaceState(null, '', nextUrl); } catch (_) { loc.hash = ''; }
  } else {
    loc.hash = '';
  }
  return parsed;
}
function showStudioNavigation() {
  studioConsole = '/console';
  if ($('studio-nav')) $('studio-nav').hidden = false;
}
function resolveFocusTarget(result, focus) {
  if (!focus || !result || !Array.isArray(result.items)) return null;
  const items = result.items.filter(r => !r.error);
  const module = MODULES.includes(focus.module) ? focus.module : '';
  let row = null;
  if (focus.folder) {
    const folderRow = items.find(r => r.folder_name === focus.folder);
    if (focus.item_id && folderRow?.bound && folderRow.item_id && folderRow.item_id !== focus.item_id) {
      return {row: null, module, conflict: {folder: folderRow.folder_name, boundId: folderRow.item_id, expectedId: focus.item_id}};
    }
    row = folderRow || null;
  } else if (focus.item_id) {
    const byId = items.filter(r => r.item_id === focus.item_id);
    if (byId.length === 1) row = byId[0];
  }
  const missing = !row && (focus.folder || focus.item_id);
  return {row, module, missing, parent: focus.parent === '1'};
}
function showFocusedItem(focused) {
  if (!focused) return;
  if (focused.conflict) {
    const {folder, boundId, expectedId} = focused.conflict;
    message(`素材绑定冲突：目录「${folder}」已绑定商品 ID ${boundId}，任务预期商品 ID ${expectedId}。请核对绑定。`, true);
  } else if (focused.missing) {
    message('未在当前素材根目录找到目标款（' + focused.missing + '），请检查目录结构或重名冲突。', true);
  } else if (focused.module && current) {
    const box = jumpToModule(focused.module, true);
    highlightSkippedDetail(box, focused.module);
  }
}
function applyState(result, selectName = current && current.folder_name) {
  drafts.clear(); histories.clear(); selections.clear(); if (!state || state.scope !== result.scope) views.clear();
  state = result; csrf = result.csrf_token;
  if (result.console_url === '/console') showStudioNavigation();
  const focus = consumeUrlFocus() || result.initial_focus || null;
  const focused = resolveFocusTarget(result, focus);
  displayOrder = result.items.map(row => {
    const priority = !row.bound ? 0 : needsAttention(row) ? 1 :
      MODULES.some(module => moduleVisualState(row, module) === 'warn') ? 2 : isItemReady(row) ? 3 : 4;
    return {folder: row.folder_name, priority};
  }).sort((a, b) => a.priority - b.priority).map(entry => entry.folder);
  current = (focused?.missing || focused?.conflict) ? null : focused?.row ||
    (selectName && result.items.find(r => r.folder_name === selectName && !r.error)) || result.items.find(r => !r.error) || null;
  renderHeader(); renderItems(); if (current) renderItem(true); else renderEmptyWorkspace();
  showFocusedItem(focused);
  return focused;
}
async function refresh() {
  if (queue.length) throw new Error('请等待自动保存与导入完成后刷新。');
  const serial = ++refreshSerial;
  refreshing = true;
  try {
    const result = await api('state?fast=1'); if (serial !== refreshSerial) return;
    const focused = applyState(result);
    if (focused?.missing || focused?.conflict) return;
    if (focused?.parent) message('已切换到该款所在的上级目录：' + result.root);
    else message(`已刷新 ${result.items.length} 款。调序自动保存，整理完成后同步任务。`);
  } finally { if (serial === refreshSerial) refreshing = false; }
}
function isItemReady(row) {
  if (typeof row?.is_ready === 'boolean') return row.is_ready;
  return !!(row && !row.error && row.bound && !row.untracked_count && !Object.values(row.modules || {}).some(v => v.status === 'invalid') && Object.values(row.modules || {}).some(v => v.status === 'ready'));
}
function syncTasksLabel() {
  return state?.console_url === '/console' ? '完成整理，去检查方案' : '完成整理，同步到桌面';
}
function closeHeaderMenus() {
  ['datasource-menu', 'batch-more-menu'].forEach(id => { const m = $(id); if (m) m.open = false; });
}
function renderHeader() {
  $('space').textContent = state.space_name; $('root').textContent = state.root; $('root').title = state.root; $('catalog-count').textContent = `商品索引 ${state.catalog_count || 0} 条`;
  const conflicts = state.rollback_conflicts || [];
  $('write-state').textContent = conflicts.length ? `回滚冲突 ${conflicts.length} 款 · 写入锁定` : state.write_locked ? '运行 / 切换中 · 仅浏览' : '本地工作区 · 可整理';
  $('write-state').className = 'badge' + (conflicts.length ? ' invalid' : ''); $('clear-conflict').hidden = !conflicts.length;
  renderSyncControls();
  if (conflicts.length) message('回滚未完整恢复，请先核对磁盘文件与原图备份：\n' + conflicts.map(c => c.folder_name + '：' + c.message + ' ' + (c.conflicts || []).join('；')).join('\n'), true);
}
function renderSyncControls() {
  const readyCount = state.items.filter(isItemReady).length;
  $('sync-ready').textContent = '只同步就绪款（' + readyCount + '）';
  $('sync-ready').disabled = !readyCount || syncingTasks || state.write_locked;
  if (!syncingTasks && $('sync-tasks')) $('sync-tasks').textContent = syncTasksLabel();

}
function needsAttention(row) { return !!(row.error || row.untracked_count || Object.values(row.modules || {}).some(v => v.status === 'invalid')); }
function matchesFilter(row, filter) { return filter === 'all' || filter === 'draft' && !row.bound || filter === 'invalid' && needsAttention(row) || filter === 'ready' && isItemReady(row); }
function visibleItems() {
  const query = $('search').value.toLocaleLowerCase();
  const rows = new Map(state.items.map(row => [row.folder_name, row]));
  const ordered = displayOrder.map(folder => rows.get(folder)).filter(Boolean);
  const seen = new Set(displayOrder);
  state.items.forEach(row => { if (!seen.has(row.folder_name)) ordered.push(row); });
  return ordered.filter(row => matchesFilter(row, $('filter').value) && `${row.folder_name} ${row.item_id || ''} ${(row.catalog_match || {}).title || ''}`.toLocaleLowerCase().includes(query));
}
function syncActiveItem() {
  const activeName = current && current.folder_name;
  Array.from($('items').children).forEach(node => {
    if (node.dataset.folder === activeName) node.classList.add('active');
    else node.classList.remove('active');
  });
}
function setNextPendingStatus(text) {
  const status = $('next-pending-status');
  status.textContent = text;
  status.hidden = !text;
}
function renderEmptyWorkspace() {
  setNextPendingStatus('');
  $('workspace').replaceChildren(el('div', '从左侧选择一款，开始整理。', 'empty'));
}
function selectItem(row) {
  if (row?.error) { message(row.error, true); return; }
  current = row ? getRow(row.folder_name) : null;
  if ($('items').children.length) syncActiveItem(); else renderItems();
  if (current) {
    setNextPendingStatus('');
    renderItem();
  } else {
    renderEmptyWorkspace();
  }
}
function hasOnlyChartInvalid(row) {
  const chart = (row.modules || {}).size_chart || {};
  return chart.status === 'invalid' && (chart.files || []).length > 0 && !row.untracked_count && MODULES.filter(m => m !== 'size_chart').every(m => ((row.modules || {})[m] || {}).status !== 'invalid');
}
function renderItems() {
  if (!state) return;
  setNextPendingStatus('');
  const scroll = $('items').scrollTop; $('items').replaceChildren();
  const labels = {all:'全部',draft:'待绑 ID',invalid:'需处理',ready:'本地检查通过'};
  const statusZh = {ready:'已就绪', invalid:'需处理', warn:'有提醒', no_material:'无素材'};
  Array.from($('filter').children).forEach(option => { option.textContent = `${labels[option.value]} (${state.items.filter(row => matchesFilter(row, option.value)).length})`; });
  visibleItems().forEach(row => {
    const node = el('div', undefined, 'item' + (current && current.folder_name === row.folder_name ? ' active' : ''));
    node.dataset.folder = row.folder_name; node.title = row.folder_name;
    const select = button('', () => selectItem(row), 'item-select');
    select.addEventListener('click', event => event.stopPropagation());
    node.addEventListener('click', () => selectItem(row));
    append(select, el('span', row.folder_name, 'item-name'));
    const sub = (row.catalog_match || {}).title || row.error || '';
    if (sub) append(select, el('span', sub, 'item-title'));
    const lights = el('div', undefined, 'lights');
    MODULES.forEach(module => {
      const visual = moduleVisualState(row, module);
      const dot = el('button', undefined, 'light ' + visual);
      dot.type = 'button';
      dot.title = `${LABELS[module]}：${statusZh[visual]}`;
      dot.setAttribute('aria-label', dot.title);
      dot.addEventListener('click', event => {
        event.stopPropagation();
        if (row.error) { message(row.error, true); return; }
        if (!current || current.folder_name !== row.folder_name) selectItem(row);
        const box = jumpToModule(module, true);
        highlightSkippedDetail(box, module);
      });
      lights.appendChild(dot);
    });
    const badgeCls = !row.bound ? 'badge invalid' : needsAttention(row) ? 'badge invalid' : isItemReady(row) ? 'badge ready' : 'badge';
    const badgeText = !row.bound ? '待绑 ID' : hasOnlyChartInvalid(row) ? `${row.item_id} · 待审尺码` : needsAttention(row) ? `${row.item_id} · 需处理` : row.item_id;
    append(node, select, append(el('div', undefined, 'item-meta'), el('span', badgeText, badgeCls), lights));
    $('items').appendChild(node);
  }); $('items').scrollTop = scroll;
}
function view(row) { const k = identity(state.scope, row.folder_name); if (!views.has(k)) views.set(k, {setup:!row.bound, focus:false, preview:'accepted', activeSkuColor:null, more:{}, poolOpen:{}}); return views.get(k); }
function itemPool(row) { return (row && row.candidate_pool) || {images_34:[], images_11:[], long_image:[], detail_groups:[], other:[]}; }
function effectiveSkuColors(row) {
  const value = ((row || {}).modules || {}).sku_images || {};
  if (value.has_custom_targets) return value.colors || [];
  if (Array.isArray(value.colors) && value.colors.length) return value.colors;
  return ((row || {}).catalog_match || {}).colors || [];
}
function detailSkipCount(value) {
  return value.status === 'ready' ? Math.max(0, (value.ordered_files || []).length - (value.accepted_files || []).length) : 0;
}
function moduleVisualState(row, module, value = ((row.modules || {})[module] || {})) {
  if (value.status === 'invalid' || (value.untracked_files || []).length ||
      ((module === 'images_34' || module === 'images_11') && (value.ordered_files || []).length > 5)) return 'invalid';
  if (module === 'detail' && detailSkipCount(value)) return 'warn';
  if (module === 'sku_images') {
    const colors = effectiveSkuColors(row);
    const present = new Set((value.files || []).map(info => info.color_name));
    if (colors.some(color => !present.has(color)) || [...present].some(color => !colors.includes(color))) return 'warn';
  }
  return value.status || 'no_material';
}
function nextMissingSkuColor(row, excludeColor = null) {
  const value = ((row || {}).modules || {}).sku_images || {};
  const colors = effectiveSkuColors(row);
  const present = new Set((value.files || []).map(info => info.color_name));
  return colors.find(c => c !== excludeColor && !colorProblem(c, colors) && !present.has(c)) || null;
}
function findInfoByRelpath(row, relpath) {
  if (!row || !relpath) return null;
  for (const mod of ['images_34', 'images_11', 'long_image', 'detail', 'sku_images']) {
    const found = (((row.modules || {})[mod] || {}).files || []).find(f => f.relpath === relpath);
    if (found) return found;
  }
  const pool = itemPool(row);
  for (const keyName of ['images_34', 'images_11', 'long_image', 'other']) {
    const found = (pool[keyName] || []).find(f => f.relpath === relpath);
    if (found) return found;
  }
  return (row.loose_files || []).find(f => f.relpath === relpath) || null;
}
function syncSkuPicking() {
  const skuBox = $('module-sku_images');
  if (skuBox && skuBox._syncPicking) skuBox._syncPicking();
  ['images_34', 'images_11'].forEach(mod => {
    const box = $('module-' + mod);
    if (box && box._syncActiveSku) box._syncActiveSku();
  });
}
function placeWithOptimism(target, assignments) {
  try { assertWritable(target); } catch (error) { return Promise.reject(error); }
  const p = mutate(target, 'place', {assignments});
  if (current && current.folder_name === target.folder_name) {
    const box = $('module-' + target.module);
    if (box) {
      if (target.module === 'long_image' && assignments.length === 1) {
        const info = findInfoByRelpath(current, assignments[0].relpath);
        const thumb = box.querySelector('.single-thumb');
        if (info && thumb) { thumb.classList.remove('empty-slot'); thumb.replaceChildren(image(info, 320, true)); }
        const nameEl = box.querySelector('.single-info .card-name');
        if (info && nameEl) nameEl.textContent = info.name + ' · 保存中…';
      } else if (target.module === 'images_34' || target.module === 'images_11') {
        const empties = Array.from(box.querySelectorAll('.slots .empty-slot'));
        let emptyIdx = 0;
        assignments.forEach(a => {
          const info = findInfoByRelpath(current, a.relpath);
          if (!info) return;
          if (a.replace_file) {
            const existing = Array.from(box.querySelectorAll('.slots [data-filename]')).find(n => n.dataset.filename === a.replace_file);
            const img = existing && existing.querySelector('img');
            if (img) setImageSource(img, info.url, 320);
          } else if (emptyIdx < empties.length) {
            empties[emptyIdx++].replaceChildren(image(info, 320, true));
          }
        });
      }
    }
  }
  return p;
}
function assignSkuFromAbove(row, color, relpath) {
  const v = view(row), target = frozenTarget(row, 'sku_images');
  try { assertWritable(target); } catch (error) { return Promise.reject(error); }
  const matchedInfo = findInfoByRelpath(current || row, relpath);
  const p = enqueueWrite({
    target,
    action: 'sku',
    buildBody: () => ({copy_sources: true, mappings: [{color_name: color, source_relpath: relpath}]}),
    onSuccess: result => {
      const moreSku = queue.slice(1).some(t => t.target.scope === target.scope && t.target.folder_name === target.folder_name && t.action === 'sku');
      if (!moreSku) v.activeSkuColor = nextMissingSkuColor(result);
      if (v.activeSkuColor) return `已自动保存并配入【${color}】，请继续点击上方图片配入【${v.activeSkuColor}】`;
      return `已自动保存并配入【${color}】，本款已有 SKU 名称已全部配图。`;
    },
  });
  if (current && current.folder_name === row.folder_name) {
    if (matchedInfo) {
      const skuBox = $('module-sku_images');
      const slot = skuBox && Array.from(skuBox.querySelectorAll('.sku-slot')).find(n => n.dataset.color === color);
      if (slot) {
        const thumb = slot.querySelector('.sku-thumb');
        if (thumb) thumb.replaceChildren(image(matchedInfo, 320, true));
        const hint = slot.querySelector('.sku-meta .hint');
        if (hint) hint.textContent = color + '.jpg · 保存中…';
      }
    }
    const nextColor = nextMissingSkuColor(current, color);
    v.activeSkuColor = nextColor;
    syncSkuPicking();
  }
  return p;
}
function hasAutoOrganizable(row) {
  const mods = row.modules || {}, pool = itemPool(row);
  if (mods.detail && mods.detail.status === 'no_material' && !(mods.detail.files || []).length && !mods.detail.has_manifest && (pool.detail_groups || []).length >= 1) return true;
  for (const mod of ['images_11', 'images_34']) {
    if (mods[mod] && mods[mod].status === 'no_material' && !(mods[mod].files || []).length && !mods[mod].has_manifest && (pool[mod] || []).some(c => c.ratio_ok && !c.error)) return true;
  }
  if (mods.long_image && mods.long_image.status === 'no_material' && !(mods.long_image.files || []).length && (pool.long_image || []).some(c => c.ratio_ok && !c.error)) return true;
  return false;
}
function scrollToNode(node, block = 'nearest') { if (node && node.scrollIntoView) node.scrollIntoView({behavior:window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',block}); }
function highlightSkippedDetail(box, module) {
  if (box && module === 'detail' && current && detailSkipCount(current.modules.detail)) {
    box.querySelectorAll('.too-tall').forEach(card => card.classList.add('skip-highlight'));
  }
}
function jumpToModule(module, expand = module !== 'detail') {
  const v = view(current);
  if (expand && v.focus) { v.focus = false; renderItem(true); }
  const box = $('module-' + module);
  scrollToNode(box, 'start');
  return box;
}
function setupSig(row) {
  return [row.folder_name, row.bound, row.item_id, row.note, row.png_count, (row.catalog_match || {}).title || '', row.candidates || []];
}
function moduleSig(row, module) {
  const value = (row.modules || {})[module] || {}, pool = itemPool(row);
  const base = [value.status, value.reasons, value.warnings, value.files, value.ordered_files, value.disabled_files, value.untracked_files, value.accepted_files, value.over_99_limit];
  if (module === 'images_34' || module === 'images_11') base.push(pool[module] || []);
  else if (module === 'long_image') base.push(pool.long_image || []);
  else if (module === 'detail') base.push(pool.detail_groups || [], value.undoable_splits || [], value.stale_split_count || 0, row.split_summary || null);
  else if (module === 'sku_images') base.push(value.colors, value.catalog_colors, value.has_custom_targets, (row.catalog_match || {}).colors || []);
  else if (module === 'size_chart') base.push(value.review_status, value.chart_summary || null, (row.loose_files || []).map(f => f.relpath), ((row.modules || {}).detail || {}).files || []);
  return base;
}
function renderModuleBox(row, module, parent) {
  if (module === 'images_34' || module === 'images_11' || module === 'detail') return renderOrdered(row, module, parent);
  if (module === 'long_image') return renderSingle(row, 'long_image', parent);
  if (module === 'size_chart') return renderChart(row, parent);
  if (module === 'video') return renderVideo(row, parent);
  if (module === 'sku_images') return renderSKU(row, parent);
}
function renderOtherDrawer(row, parent) {
  const others = itemPool(row).other || [];
  if (!others.length) return null;
  const v = view(row), refBox = el('details', undefined, 'panel more ref-drawer');
  refBox.open = !!v.poolOpen.other;
  append(refBox, el('summary', `参考原片 (${others.length} 张 · 非主图/长图比例，仅作参考备查)`));
  let mounted = false;
  function mountGrid() {
    if (mounted) return;
    mounted = true;
    const grid = el('div', undefined, 'reserve');
    others.forEach(info => {
      const card = mediaCard(info, true); card.querySelector('img').addEventListener('click', () => openLightbox(info));
      append(card, el('p', `来源：${info.source_folder || '根目录'}`, 'hint card-meta'));
      bar(card, button('放大', () => openLightbox(info)));
      grid.appendChild(card);
    });
    refBox.appendChild(grid);
  }
  if (refBox.open) mountGrid();
  refBox.addEventListener('toggle', () => { v.poolOpen.other = refBox.open; if (refBox.open) mountGrid(); });
  if (parent) parent.appendChild(refBox);
  return refBox;
}
function patchWorkspace(prevRow, nextRow, activeBefore) {
  if (!prevRow || !nextRow || prevRow.folder_name !== nextRow.folder_name) { renderItem(true); return; }
  const workspace = $('workspace');
  if (!workspace._syncSummary) { renderItem(true); return; }
  const v = view(nextRow), skuColors = effectiveSkuColors(nextRow);
  if (v.activeSkuColor && (!skuColors.includes(v.activeSkuColor) || colorProblem(v.activeSkuColor, skuColors))) v.activeSkuColor = null;
  workspace._syncSummary(nextRow);
  if (workspace._syncTodo) workspace._syncTodo(nextRow);
  if (workspace._syncAutoBtn) workspace._syncAutoBtn(nextRow);
  renderHeader();
  if (JSON.stringify(setupSig(prevRow)) !== JSON.stringify(setupSig(nextRow))) {
    const oldSetup = workspace.querySelector('.setup');
    if (oldSetup) { const tmp = el('div'); renderSetup(nextRow, tmp); swapNode(oldSetup, tmp.children[0]); }
  }
  const activeChanged = activeBefore !== v.activeSkuColor;
  MODULES.forEach(module => {
    const oldBox = $('module-' + module);
    if (!oldBox) return;
    if (JSON.stringify(moduleSig(prevRow, module)) !== JSON.stringify(moduleSig(nextRow, module))) {
      const scrolls = new Map();
      oldBox.querySelectorAll('[data-scroll-key]').forEach(n => scrolls.set(n.dataset.scrollKey, [n.scrollTop, n.scrollLeft || 0]));
      const tmp = el('div'); renderModuleBox(nextRow, module, tmp);
      const nextBox = tmp.children[0];
      swapNode(oldBox, nextBox);
      nextBox.querySelectorAll('[data-scroll-key]').forEach(n => {
        if (scrolls.has(n.dataset.scrollKey)) { const [t, l] = scrolls.get(n.dataset.scrollKey); n.scrollTop = t; if (l) n.scrollLeft = l; }
      });
    } else if (activeChanged) {
      if ((module === 'images_34' || module === 'images_11') && oldBox._syncActiveSku) oldBox._syncActiveSku();
      else if (module === 'sku_images' && oldBox._syncPicking) oldBox._syncPicking();
    }
  });
  if (JSON.stringify(itemPool(prevRow).other || []) !== JSON.stringify(itemPool(nextRow).other || [])) {
    const refSlot = $('ref-slot');
    if (refSlot) { refSlot.replaceChildren(); renderOtherDrawer(nextRow, refSlot); }
  }
}
function renderItem(preserve = false) {
  if (!current) return;
  const workspace = $('workspace'), oldScroll = workspace.scrollTop;
  const scrolls = new Map(); workspace.querySelectorAll('[data-scroll-key]').forEach(n => scrolls.set(n.dataset.scrollKey, [n.scrollTop, n.scrollLeft || 0]));
  workspace.replaceChildren(); const row = current, v = view(row);
  const skuColors = effectiveSkuColors(row);
  if (v.activeSkuColor && (!skuColors.includes(v.activeSkuColor) || colorProblem(v.activeSkuColor, skuColors))) v.activeSkuColor = null;
  const strip = el('div', undefined, 'top-strip'), summary = el('div', undefined, 'summary'), autoWrap = el('span');
  const pills = MODULES.map(module => {
    const pill = button('', () => {
      const box = jumpToModule(module);
      highlightSkippedDetail(box, module);
    }, 'pill');
    summary.appendChild(pill); return pill;
  });
  function syncSummary(nextRow) {
    MODULES.forEach((module, index) => {
      const value = nextRow.modules[module], count = ['images_34','images_11','detail'].includes(module) ? value.ordered_files.length : value.files.length;
      const skipCount = module === 'detail' ? detailSkipCount(value) : 0;
      const visual = moduleVisualState(nextRow, module), pill = pills[index];
      pill.textContent = skipCount ? `详情 · ${(value.accepted_files || []).length}传/${skipCount}跳` : `${SHORT[index]} · ${count}`;
      pill.className = 'pill ' + visual;
      pill.title = [LABELS[module], VISUAL_LABELS[visual], ...(value.reasons || []), ...(value.warnings || [])].join(' · ');
    });
  }
  function syncAutoBtn(nextRow) {
    if (hasAutoOrganizable(nextRow)) autoWrap.replaceChildren(button('本款按比例归位', () => mutate(frozenTarget(nextRow), 'auto_organize'), 'primary'));
    else autoWrap.replaceChildren();
  }
  syncSummary(row); syncAutoBtn(row);
  workspace._syncSummary = syncSummary; workspace._syncAutoBtn = syncAutoBtn;
  append(strip, summary, autoWrap);
  strip.appendChild(button(v.focus ? '展开上方看板' : '收起上方看板', () => { v.focus = !v.focus; renderItem(true); }, 'fold-toggle'));
  workspace.appendChild(strip);
  const todoStrip = el('div', undefined, 'todo-strip'); todoStrip.id = 'item-todo';
  function syncTodo(nextRow) {
    const chips = [];
    if (!nextRow.bound) {
      chips.push(button('① 未绑宝贝 ID · 点此绑定', () => {
        const setupBox = workspace.querySelector('.setup');
        if (setupBox) { setupBox.open = true; v.setup = true; const f = setupBox.querySelector('input'); if (f && f.focus) f.focus(); scrollToNode(setupBox, 'start'); }
      }, 'todo-chip todo-invalid'));
    }
    MODULES.forEach(module => {
      const mval = (nextRow.modules || {})[module] || {};
      const untracked = (mval.untracked_files || []).length;
      if (module === 'size_chart' && mval.status === 'invalid' && (mval.files || []).length) {
        chips.push(button('尺码表未审核 · 立即识别核对', () => openChartReview(nextRow), 'todo-chip todo-invalid'));
      } else if (untracked > 0) {
        chips.push(button(`${LABELS[module]}有 ${untracked} 张新图未确认 · 点此确认`, () => jumpToModule(module), 'todo-chip todo-invalid'));
      } else if ((module === 'images_34' || module === 'images_11') && (mval.ordered_files || []).length > 5) {
        chips.push(button(`${LABELS[module]}超 5 张 · 点此禁用多余图`, () => jumpToModule(module), 'todo-chip todo-invalid'));
      }
    });
    if ((nextRow.untracked_count || 0) > 0 && !chips.some(c => c.textContent.includes('新图未确认'))) {
      chips.push(button(`有 ${nextRow.untracked_count} 张新图未确认 · 点此确认`, () => jumpToModule('detail'), 'todo-chip todo-invalid'));
    }
    if ((nextRow.png_count || 0) > 0) {
      chips.push(busyButton(`含 ${nextRow.png_count} 张 PNG · 一键转白底 JPG`, () => mutate(frozenTarget(nextRow), 'convert'), 'todo-chip todo-warn'));
    }
    const colors = effectiveSkuColors(nextRow);
    const present = new Set((((nextRow.modules || {}).sku_images || {}).files || []).map(info => info.color_name));
    const missingSku = colors.filter(c => !colorProblem(c, colors) && !present.has(c));
    if (missingSku.length) {
      chips.push(button(`SKU 缺 ${missingSku.length} 色 · 点此配图`, () => {
        v.activeSkuColor = missingSku[0];
        if (v.focus) { v.focus = false; renderItem(true); }
        else syncSkuPicking();
        scrollToNode($('module-sku_images'), 'start');
      }, 'todo-chip todo-warn'));
    }
    if (!chips.length && isItemReady(nextRow)) {
      chips.push(el('span', '✓ 本款检查全部通过', 'badge todo-ok'), button('下一待处理款 →', () => $('next-pending').click(), 'todo-chip'));
    }
    todoStrip.hidden = !chips.length;
    todoStrip.replaceChildren(el('span', '本款待办：', 'todo-label'), ...chips);
  }
  workspace._syncTodo = syncTodo;
  syncTodo(row);
  workspace.appendChild(todoStrip);
  renderSetup(row, workspace);
  const board = el('div', undefined, 'panorama-board'); board.id = 'panorama'; board.hidden = v.focus; workspace.appendChild(board);
  const grid = el('div', undefined, 'panorama-grid'); board.appendChild(grid);
  const mainCol = el('div', undefined, 'panorama-col panorama-main');
  const sideCol = el('div', undefined, 'panorama-col panorama-side');
  const sideTop = el('div', undefined, 'panorama-side-pair');
  append(grid, mainCol, sideCol);
  ['images_11', 'images_34'].forEach(module => renderOrdered(row, module, mainCol));
  sideCol.appendChild(sideTop);
  renderSingle(row, 'long_image', sideTop);
  renderVideo(row, sideTop);
  renderSKU(row, sideCol);
  renderChart(row, sideCol);
  renderOrdered(row, 'detail', workspace);
  const refSlot = el('div'); refSlot.id = 'ref-slot'; renderOtherDrawer(row, refSlot); workspace.appendChild(refSlot);
  if (preserve) { workspace.scrollTop = oldScroll; workspace.querySelectorAll('[data-scroll-key]').forEach(n => { if (scrolls.has(n.dataset.scrollKey)) { const [t, l] = scrolls.get(n.dataset.scrollKey); n.scrollTop = t; if (l) n.scrollLeft = l; } }); }
}
function renderSetup(row, parent) {
  const target = frozenTarget(row), v = view(row), box = el('details', undefined, 'panel setup'); box.open = v.setup;
  const summary = el('summary', `${row.folder_name} · ${row.bound ? row.item_id : '待绑 ID'}`); append(summary, el('span','改绑 ID / 开荒工具','badge setup-toggle')); append(box, summary); parent.appendChild(box);
  box.addEventListener('toggle', () => { v.setup = box.open; });
  append(box, el('p',(row.catalog_match || {}).title || '核对本店商品索引后绑定精确宝贝 ID。','hint'));
  const draft = v.bindingDraft || row;
  const id = input(draft.item_id,'宝贝 ID'), note = input(draft.note,'目录备注');
  id.inputMode = 'numeric';
  id.setAttribute('aria-label','宝贝 ID');
  note.setAttribute('aria-label','目录备注');
  const bindingHelp = '粘贴完整 ID 自动绑定。手输后按回车，或离开 ID 和备注输入区保存。';
  const bindingHint = el('p',bindingHelp,'hint');
  bindingHint.id = 'binding-hint';
  bindingHint.setAttribute('role','status');
  id.setAttribute('aria-describedby', bindingHint.id);
  const minDigits = state.min_item_id_digits || 9;
  const validId = value => /^[0-9]+$/.test(value) && value.length >= minDigits;
  function rememberBinding() {
    id.removeAttribute('aria-invalid');
    bindingHint.textContent = bindingHelp;
    v.bindingDraft = {item_id:id.value.trim(), note:note.value};
  }
  async function saveBinding() {
    const values = v.bindingDraft;
    if (!values) return;
    const saved = v.pendingBinding || (sameTarget(target) ? getRow(target.folder_name) : null);
    if (!saved) return;
    if (values.item_id === saved.item_id && values.note === saved.note) {
      if (!v.pendingBinding) delete v.bindingDraft;
      return;
    }
    if (!values.item_id && !saved.item_id) return;
    if (!validId(values.item_id)) {
      id.setAttribute('aria-invalid','true');
      bindingHint.textContent = `请输入至少 ${minDigits} 位纯数字宝贝 ID。`;
      return;
    }
    v.pendingBinding = values;
    try {
      await enqueueWrite({target, action:'bind', buildBody:() => values, onSuccess:() => {
        if (v.bindingDraft && v.bindingDraft.item_id === values.item_id && v.bindingDraft.note === values.note) {
          delete v.bindingDraft;
        }
        return `已绑定宝贝 ID ${values.item_id}。`;
      }});
    } finally {
      if (v.pendingBinding === values) delete v.pendingBinding;
    }
  }
  for (const field of [id,note]) {
    field.addEventListener('input',rememberBinding);
    field.addEventListener('blur',event => {
      if (event.relatedTarget !== id && event.relatedTarget !== note) run(saveBinding);
    });
    field.addEventListener('keydown',event => {
      if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); run(saveBinding); }
    });
  }
  id.addEventListener('paste',event => {
    const value = event.clipboardData && event.clipboardData.getData('text/plain').trim();
    if (!value || !validId(value)) return;
    event.preventDefault();
    id.value = value;
    rememberBinding();
    run(saveBinding);
  });
  bar(box,id,note);
  append(box,bindingHint);
  function bindCatalog(itemId) {
    const priorDraft = v.bindingDraft;
    return enqueueWrite({target, action:'bind', buildBody:() => ({item_id:itemId}), onSuccess:() => {
      if (v.bindingDraft === priorDraft) delete v.bindingDraft;
      return `已绑定宝贝 ID ${itemId}。`;
    }});
  }
  if (!row.bound) {
    (row.candidates || []).forEach(entry => bar(box,button(`${entry.item_id} · ${entry.title}`, () => bindCatalog(entry.item_id))));
  }
  const query = input(row.note,'搜索本店 ID / 款号 / 标题'), results = el('div', undefined, 'bar search-results');
  let searchSerial = 0;
  async function searchCatalog() {
    const serial = ++searchSerial, text = query.value;
    const entries = await api('catalog_search?query=' + encodeURIComponent(text) + '&scope=' + encodeURIComponent(target.scope));
    if (serial !== searchSerial || query.value !== text) return;
    results.replaceChildren();
    if (!entries.length) results.appendChild(el('span','本店索引未找到匹配商品。','hint'));
    entries.forEach(entry => results.appendChild(button(`${entry.item_id} · ${entry.title}`, () => bindCatalog(entry.item_id))));
  }
  query.addEventListener('keydown',event => {
    if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); run(searchCatalog); }
  });
  bar(box,query,button('搜索本店索引',searchCatalog)); box.appendChild(results);
  bar(box, button('本款按比例自动归位', () => mutate(target, 'auto_organize')), el('span', '仅填充当前无素材的空槽（不覆盖已整理槽位，原片留作参考）', 'hint'));
  if (row.png_count) {
    bar(box, el('span', `检测到 PNG ${row.png_count} 张`, 'hint'), button('PNG 转白底真 JPG', () => mutate(target, 'convert')));
  }
}
const VISUAL_LABELS = {invalid:'▲ 需处理', warn:'△ 有提醒', ready:'● 已就绪', no_material:'○ 无素材'};
function status(box, row, module) {
  const value = row.modules[module], visual = moduleVisualState(row, module);
  const invalid = value.status === 'invalid';
  const badge = el('span', VISUAL_LABELS[visual], 'badge ' + visual);
  const notes = [...(value.reasons || []), ...(value.warnings || [])];
  if (notes.length) badge.title = notes.join('；');
  box._titleGroup.appendChild(badge);
  if (invalid || (value.warnings && value.warnings.length) || value.over_99_limit) {
    const wrap = el('div', undefined, 'blocker ' + visual);
    if (invalid) wrap.appendChild(el('p', '整模块阻断：' + ((value.reasons || []).join('；') || '请处理异常后重新检查')));
    (value.warnings || []).forEach(text => wrap.appendChild(el('p', text)));
    if (value.over_99_limit) wrap.appendChild(el('p', '超过 99 张上限，请禁用或移走多余图片。', 'warning'));
    box.appendChild(wrap);
  }
  return badge;
}
function clearButton(row, module) {
  const target = frozenTarget(row,module), count = row.modules[module].files.length;
  return button('清空本模块素材', () => { if (confirm(`清空「${LABELS[module]}」的 ${count} 个文件？原图和排序信息将备份，可恢复。清空后跑批跳过该模块，不删线上内容。`)) return mutate(target,'clear'); }, 'danger');
}
function picker(parent, target, label = '导入图片', options = {}) {
  const field = input(); field.type = 'file'; field.accept = '.jpg,.jpeg,.png,.webp'; field.multiple = !options.single; field.hidden = true;
  field.addEventListener('change', () => run(async () => { const files = Array.from(field.files || []); field.value = ''; if (files.length) await upload(target,files,options); })); parent.appendChild(field);
  return button(label, () => field.click());
}
function isExternal(event) { return !isInternal(event) && Array.from(event.dataTransfer.types || []).includes('Files'); }
function isInternal(event) { return Array.from(event.dataTransfer.types || []).includes(INTERNAL); }
function stopDrop(event) { event.preventDefault(); event.stopPropagation(); }
function dropArea(node, target, options = {}, internalDrop = null, style = 'drop-replace', crossDrop = null) {
  function allowed(event) { return isExternal(event) || (!!internalDrop || !!crossDrop) && isInternal(event); }
  node.addEventListener('dragover', event => { if (!allowed(event)) return; stopDrop(event); node.classList.add(style); event.dataTransfer.dropEffect = isExternal(event) ? 'copy' : 'move'; });
  node.addEventListener('dragleave', () => node.classList.remove(style));
  node.addEventListener('drop', event => {
    if (!allowed(event)) return; stopDrop(event); node.classList.remove(style);
    run(async () => {
      if (isExternal(event)) { const entries = Array.from(event.dataTransfer.items || []); if (entries.some(entry => entry.webkitGetAsEntry && (entry.webkitGetAsEntry() || {}).isDirectory)) throw new Error('请拖入图片文件，不支持文件夹。'); return upload(target,Array.from(event.dataTransfer.files || []),options); }
      let payload; try { payload = JSON.parse(event.dataTransfer.getData(INTERNAL)); } catch (_) { return; } finally { draggingModule = ''; }
      if (payload.scope !== target.scope || payload.folder_name !== target.folder_name) return;
      if (crossDrop && payload.module !== target.module) return crossDrop(payload, event);
      if (!internalDrop || payload.module !== target.module || !Array.isArray(payload.files)) return;
      return internalDrop(payload.files, event);
    });
  });
}
async function readBase64(file) {
  if (typeof file._base64 === 'string') return file._base64;
  if (file.arrayBuffer) { const bytes = new Uint8Array(await file.arrayBuffer()); let binary = ''; for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i,i + 8192)); return btoa(binary); }
  return new Promise((resolve,reject) => { const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(',')[1]); reader.onerror = () => reject(new Error('读取图片失败：' + file.name)); reader.readAsDataURL(file); });
}
function splitFiles(files) {
  if (!files.length) throw new Error('请拖入 JPG / PNG / WebP 图片文件，不支持文件夹。');
  const batches = []; let batch = [], size = 0;
  for (const file of files) {
    if (!/\.(jpe?g|png|webp)$/i.test(file.name) || !Number.isFinite(file.size) || file.size <= 0) throw new Error('只支持非空 JPG / PNG / WebP 图片，不能拖入文件夹。');
    if (file.size > 10 * 1024 * 1024) throw new Error('单张图片不能超过 10MB：' + file.name);
    if (batch.length && (size + file.size > BATCH_BYTES || batch.length >= 50)) { batches.push(batch); batch = []; size = 0; }
    batch.push(file); size += file.size;
  }
  if (batch.length) batches.push(batch); return batches;
}
function upload(target, files, options = {}) {
  const batches = splitFiles(files), {single, ...body} = options;
  if ((single || body.mode === 'replace' || target.module === 'long_image' || target.module === 'size_chart' || body.color_name) && files.length !== 1) throw new Error('该槽位一次只能投放一张图片。');
  const batchId = uniqueId();
  return enqueueWrite({target,action:'upload',execute:async (send,task) => {
    let result;
    try {
      for (let i = 0; i < batches.length; i++) {
        message(`正在导入 ${i + 1}/${batches.length} 批，完成前不会发布半套素材…`);
        const encoded = []; for (const file of batches[i]) encoded.push({filename:file.name, content_base64:await readBase64(file)});
        result = await send('upload',{mode:'append',...body,files:encoded,batch_id:batchId,batch_index:i,batch_total:batches.length},i === 0 ? task.opId : task.opId + '_' + i);
      }
      if (!result || result.staged || !result.modules) throw new Error('分批图片未完整提交，已请求取消暂存，请重新导入。');
      return result;
    } catch (error) {
      if (batches.length > 1) {
        try { await send('upload_abort',{batch_id:batchId},task.opId + '_abort'); } catch (abortError) { error.message += '；暂存取消未确认：' + abortError.message; }
      }
      throw error;
    }
  }});
}
function snapshot(value) { return {ordered:[...value.ordered_files],disabled:[...value.disabled_files],untracked:[...(value.untracked_files || [])]}; }
function reorder(files, selected, before) {
  if (selected.has(before)) return files.slice();
  const moving = files.filter(name => selected.has(name)), others = files.filter(name => !selected.has(name));
  const position = before === null ? others.length : others.indexOf(before); others.splice(position < 0 ? others.length : position,0,...moving); return others;
}
function renderOrdered(row, module, parent) {
  let currentRow = row, value = row.modules[module];
  const detail = module === 'detail', target = frozenTarget(row,module), k = key(row.folder_name,module);
  const box = panel(detail ? '详情图分屏工作台' : LABELS[module], parent, module);
  const infos = new Map(value.files.map(info => [info.name,info]));
  let local = drafts.get(k) || snapshot(value), selected = selections.get(k) || new Set(), anchor = null, lastPhoneSig = '';
  selected = new Set([...selected].filter(name => infos.has(name))); selections.set(k,selected);
  const choose = names => { selected.clear(); names.forEach(name => selected.add(name)); selections.set(k,selected); };
  const history = histories.get(k) || []; histories.set(k,history);
  const statusBadge = status(box, row, module);
  const detailHint = detail ? el('span', '', 'hint') : null;
  if (detailHint) box._titleGroup.appendChild(detailHint);
  const blockerSlot = el('div', undefined, 'blocker-slot');
  const existingBlocker = Array.from(box.children).find(n => n.classList && n.classList.contains('blocker'));
  if (existingBlocker) {
    box.replaceChildren(box._head, blockerSlot);
    blockerSlot.appendChild(existingBlocker);
  } else {
    blockerSlot.hidden = true;
    box.appendChild(blockerSlot);
  }
  function refreshHeaderStatus() {
    const visual = moduleVisualState(currentRow, module, {...value, ordered_files:local.ordered, untracked_files:local.untracked});
    statusBadge.className = 'badge ' + visual;
    statusBadge.title = [...(value.reasons || []), ...(value.warnings || [])].join('；');
    if (detail) {
      statusBadge.textContent = VISUAL_LABELS[visual];
      if (value.status === 'ready') {
        detailHint.textContent = `启用 ${value.ordered_files.length} 张 · 素材检查通过 ${value.accepted_files.length} 张 · 跳过超长 ${value.ordered_files.filter(n => (infos.get(n) || {}).too_tall).length} 张`;
        detailHint.hidden = false;
      } else { detailHint.textContent = ''; detailHint.hidden = true; }
    } else {
      statusBadge.textContent = local.ordered.length > 5 ? `▲ ${local.ordered.length}/5 超出` : `${visual === 'invalid' ? '▲' : local.ordered.length ? '●' : '○'} ${local.ordered.length}/5 张`;
    }
    const showBlocker = value.status === 'invalid' || (value.warnings && value.warnings.length) || value.over_99_limit;
    if (showBlocker) {
      const wrap = el('div', undefined, 'blocker ' + visual);
      if (value.status === 'invalid') wrap.appendChild(el('p', '整模块阻断：' + ((value.reasons || []).join('；') || '请处理异常后重新检查')));
      (value.warnings || []).forEach(text => wrap.appendChild(el('p', text)));
      if (value.over_99_limit) wrap.appendChild(el('p', '超过 99 张上限，请禁用或移走多余图片。', 'warning'));
      blockerSlot.replaceChildren(wrap); blockerSlot.hidden = false;
    } else { blockerSlot.replaceChildren(); blockerSlot.hidden = true; }
  }
  const undoButton = button('撤销', () => { if (!history.length) return; assertWritable(target); const previous = history.pop(); return save(previous,false); });
  append(box._actions, picker(box,target), undoButton, clearButton(row,module));
  const splitBar = el('div', undefined, 'detail-split-bar');
  if (detail) box.appendChild(splitBar);
  function drawSplitBar() {
    if (!detail) return;
    splitBar.replaceChildren();
    const tall = local.ordered.some(name => (infos.get(name) || {}).too_tall);
    const undoable = value.undoable_splits || [];
    splitBar.hidden = !!(local.untracked.length || (value.warnings || []).length ||
      !(tall || undoable.length || value.stale_split_count));
    if (splitBar.hidden) return;
    if (tall) append(splitBar, busyButton('一键白边智能切段', () => enqueueWrite({target, action:'detail/split-tall', onSuccess:formatSplitMessage}), 'primary'));
    if (undoable.length) append(splitBar, busyButton('撤销切段', () => enqueueWrite({target, action:'detail/undo-split', buildBody:() => ({split_id:undoable[undoable.length - 1].split_id}), onSuccess:() => '已撤销切段并从备份恢复原详情图。'})));
    else if (value.stale_split_count) append(splitBar, el('p', '切段记录已失效，原图已备份，可恢复。', 'hint'));
    for (const entry of (currentRow.split_summary || {}).unsplit_files || []) {
      if (!local.ordered.includes(entry.name)) continue;
      const notice = el('div', undefined, 'warning detail-split-notice');
      append(notice, el('span', entry.name + ' · ' + entry.reason),
        button('预览切线并确认切段', () => openSplitPreview(target, entry.name)));
      splitBar.appendChild(notice);
    }
  }
  const body = el('div',undefined,detail ? 'detail-split' : ''), left = el('div'), batchBar = el('div',undefined,'batch-bar'), enabled = el('div',undefined,detail ? 'grid' : 'slots'), reserve = el('div',undefined,'reserve');
  append(left,batchBar,enabled); body.appendChild(left); box.appendChild(body);
  const more = el('details',undefined,'more'), moreSummary = el('summary','更多操作 / 已禁用图片恢复区'); more.open = !!view(row).more[module]; more.addEventListener('toggle',() => { view(row).more[module] = more.open; }); append(more,moreSummary);
  const phone = el('div',undefined,'phone'); phone.dataset.scrollKey = 'phone';
  const poolCrossDrop = payload => {
    if (payload.module !== 'pool_' + module || !Array.isArray(payload.relpaths) || !payload.relpaths.length) return;
    if (local.ordered.length >= 5) throw new Error('主图已满 5 张，请直接拖到要替换的第 #1～#5 张卡片上');
    const room = 5 - local.ordered.length;
    return placeWithOptimism(target, payload.relpaths.slice(0, room).map(relpath => ({relpath, target_module: module})));
  };
  if (detail) {
    const frame = el('div',undefined,'phone-frame'), phoneHead = el('div',undefined,'phone-head'), mode = el('select'); mode.setAttribute('aria-label','手机预览模式');
    [['accepted','纯无缝终态（仅实际上传）'],['skipped','跳过位置示意（含不上传标记）']].forEach(([id,text]) => { const option = el('option',text); option.value = id; mode.appendChild(option); }); mode.value = view(row).preview;
    mode.addEventListener('change',() => { view(currentRow).preview = mode.value; drawPhone(); }); append(phoneHead,el('span','375px 预览','hint'),mode); append(frame,phoneHead,phone); body.appendChild(frame);
    const zone = el('div','拖入图片追加到末尾','dropzone'); dropArea(zone,target,{mode:'append'},names => save({...local,ordered:reorder(local.ordered,new Set(names),null)})); left.appendChild(zone);
  } else {
    dropArea(enabled,target,{mode:'append'},names => save({...local,ordered:reorder(local.ordered,new Set(names),null)}), 'drop-replace', poolCrossDrop);
  }
  bar(more,button('按现有文件重建顺序',() => { if (confirm('按当前磁盘文件重新确认全部图片并启用，替换现有排序清单？请先核对文件；坏图与比例问题仍须处理。')) return save({ordered:[...infos.keys()],disabled:[],untracked:[]}); }),button('物理重编号',() => { if (hasPending(target)) throw new Error('请等待自动保存完成后重编号。'); if (confirm('按已保存顺序物理重命名？原图与清单保留备份，通常无需改名。')) return mutate(target,'renumber'); })); more.appendChild(reserve); box.appendChild(more);
  const unconfirmed = el('div'), unconfirmedGrid = el('div',undefined,'unconfirmed-box'); box.appendChild(unconfirmed);
  const pool = itemPool(row), pickCards = [];
  function syncPickButton(card, relpath) {
    if (detail) return;
    const sku = view(currentRow).activeSkuColor;
    let btnNode = card._skuPickBtn;
    if (!sku) {
      if (btnNode && btnNode.parentNode) card.replaceChildren(...Array.from(card.children).filter(n => n !== btnNode));
      card._skuPickBtn = null;
      return;
    }
    if (!btnNode) {
      btnNode = busyButton('配【' + sku + '】', () => assignSkuFromAbove(currentRow, view(currentRow).activeSkuColor, relpath), 'sku-pick-btn primary');
      card._skuPickBtn = btnNode; card.appendChild(btnNode);
    } else {
      btnNode.textContent = '配【' + sku + '】';
    }
  }
  box._syncActiveSku = () => pickCards.forEach(item => syncPickButton(item.card, item.relpath));
  const initialCanPlaceMain = !detail && (pool[module] || []).length > 0 && local.ordered.length < 5;
  if (!detail && (pool[module] || []).length) {
    const drawer = el('details', undefined, 'more candidate-drawer'), poolList = pool[module];
    drawer.open = !!view(row).poolOpen[module];
    drawer.addEventListener('toggle', () => { view(currentRow).poolOpen[module] = drawer.open; });
    append(drawer, el('summary', `同款 ${module === 'images_11' ? '1:1' : '3:4'} 备选图池 (${poolList.length} 张 · 仅同比例，可拖到上方卡片替换或配 SKU)`));
    const grid = el('div', undefined, 'reserve');
    poolList.forEach(info => {
      const card = mediaCard(info); card.draggable = true; card.dataset.relpath = info.relpath; card.appendChild(dragGrip());
      card.querySelector('img').addEventListener('click', () => openLightbox(info));
      card.addEventListener('dragstart', event => {
        draggingModule = 'pool_' + module;
        event.dataTransfer.setData(INTERNAL, JSON.stringify({scope:target.scope, folder_name:target.folder_name, module:'pool_' + module, relpaths:[info.relpath]}));
        event.dataTransfer.effectAllowed = 'copyMove';
      });
      card.addEventListener('dragend', () => { draggingModule = ''; });
      card.querySelector('.card-name').title = `${info.name} · ${info.width || '?'}×${info.height || '?'} · 来源：${info.source_folder || '根目录'}`;
      const cardActions = [];
      if (local.ordered.length < 5) {
        cardActions.push(busyButton('入主图', () => placeWithOptimism(target, [{relpath:info.relpath, target_module:module}])));
      } else {
        const repSelect = el('select', undefined, 'slot-replace-select');
        repSelect.setAttribute('aria-label', '替换主图槽位');
        const placeholder = el('option', '替换槽位…'); placeholder.value = ''; repSelect.appendChild(placeholder);
        ['替换 #1 首图', '替换 #2', '替换 #3', '替换 #4', '替换 #5'].forEach((label, idx) => {
          const opt = el('option', label); opt.value = String(idx); repSelect.appendChild(opt);
        });
        repSelect.addEventListener('change', () => {
          const idxStr = repSelect.value; repSelect.value = '';
          if (idxStr === '') return;
          const targetFile = ((currentRow.modules[module] || {}).ordered_files || [])[Number(idxStr)];
          if (!targetFile) return;
          run(() => placeWithOptimism(target, [{relpath:info.relpath, target_module:module, replace_file:targetFile}]));
        });
        cardActions.push(repSelect);
      }
      bar(card, ...cardActions);
      pickCards.push({card, relpath: info.relpath});
      syncPickButton(card, info.relpath);
      grid.appendChild(card);
    });
    drawer.appendChild(grid); box.appendChild(drawer);
  }
  if (detail && !local.ordered.length && (pool.detail_groups || []).length) {
    const drawer = el('details', undefined, 'more candidate-drawer'); drawer.open = true;
    append(drawer, el('summary', `发现同宽详情切片组 (${pool.detail_groups.length} 组 · 点击采用为详情图)`));
    pool.detail_groups.forEach(group => {
      const head = el('div', undefined, 'detail-group-head');
      append(head, el('span', `目录「${group.folder}」· ${group.count} 张 · 宽 ${group.width}px`, 'hint'),
        busyButton('采用为详情图', () => mutate(target, 'place', {assignments: group.files.map(f => ({relpath: f.relpath, target_module: 'detail'}))}), 'primary'));
      drawer.appendChild(head);
      const grid = el('div', undefined, 'reserve');
      group.files.slice(0, 6).forEach(info => { const card = mediaCard(info, true); card.querySelector('img').addEventListener('click', () => openLightbox(info)); grid.appendChild(card); });
      drawer.appendChild(grid);
    });
    box.appendChild(drawer);
  }
  function save(next, remember = true) {
    assertWritable(target);
    if (next.untracked.length) { message('请继续逐张确认剩余新增图片启用或禁用，确认完将自动保存。',false); local = next; drafts.set(k,local); draw(); return; }
    if (remember && !local.untracked.length) { history.push({ordered:[...local.ordered],disabled:[...local.disabled],untracked:[]}); if (history.length > 20) history.shift(); }
    local = {ordered:[...next.ordered],disabled:[...next.disabled],untracked:[]}; drafts.set(k,local); draw();
    const frozen = {ordered_files:[...local.ordered],disabled_files:[...local.disabled]};
    return enqueueWrite({target,action:'order',buildBody:() => frozen});
  }
  function locate(name, fromPhone) {
    choose([name]); draw();
    const card = enabled.querySelectorAll('[data-filename]'); card.forEach(n => { if (n.dataset.filename === name) { n.classList.add('located'); if (fromPhone) scrollToNode(n); } });
    phone.querySelectorAll('[data-filename]').forEach(n => { if (n.dataset.filename === name) { n.classList.add('located'); if (!fromPhone) scrollToNode(n); } });
  }
  function drawPhone() {
    const phoneSig = JSON.stringify([view(currentRow).preview, local.ordered, value.accepted_files || [], Array.from(selected)]);
    if (phoneSig === lastPhoneSig) return;
    lastPhoneSig = phoneSig;
    phone.replaceChildren();
    const accepted = new Set(value.accepted_files || []), names = view(currentRow).preview === 'accepted' ? local.ordered.filter(n => accepted.has(n)) : local.ordered;
    names.forEach(name => {
      const info = infos.get(name); if (!info) return;
      if (!accepted.has(name)) { const mark = el('div',`${name} · ${info.too_tall ? '超长不上传切片' : '模块未通过检查，不上传'}`,'skip-marker'); mark.dataset.filename = name; mark.addEventListener('click',() => locate(name,true)); phone.appendChild(mark); }
      else { const n = image(info, 750); n.dataset.filename = name; if (selected.has(name)) n.classList.add('located'); n.addEventListener('click',() => locate(name,true)); phone.appendChild(n); }
    });
  }
  const slotCards = new Map();
  function shownCard(name, index) {
    let entry = slotCards.get(name);
    if (!entry) {
      const info = infos.get(name);
      const card = mediaCard(info, false, !detail || index < 12); card.draggable = true; card.dataset.filename = name;
      card.appendChild(dragGrip());
      if (detail && info.too_tall) {
        card.classList.add('too-tall');
        card.addEventListener('animationend', () => card.classList.remove('skip-highlight'));
      }
      const numNode = el('span', '', 'number'); card.appendChild(numNode);
      function selectCard(event) {
        if (event.shiftKey && anchor !== null && local.ordered.includes(anchor)) { const a = local.ordered.indexOf(anchor), b = local.ordered.indexOf(name); local.ordered.slice(Math.min(a,b),Math.max(a,b) + 1).forEach(n => selected.add(n)); }
        else if (event.ctrlKey || event.metaKey) { if (selected.has(name)) selected.delete(name); else selected.add(name); }
        else choose([name]); anchor = name; draw();
        if (detail) phone.querySelectorAll('[data-filename]').forEach(n => { if (n.dataset.filename === name) scrollToNode(n); });
      }
      card.addEventListener('click',event => { if (!['BUTTON','INPUT','IMG'].includes(event.target.tagName)) selectCard(event); });
      const thumbnail = card.querySelector('img'); thumbnail.addEventListener('click',event => { if (detail) { event.stopPropagation(); selectCard(event); } else openLightbox(info); });
      card.addEventListener('dragstart',event => { draggingModule = target.module; if (!selected.has(name)) choose([name]); event.dataTransfer.setData(INTERNAL,JSON.stringify({...target,token:undefined,files:local.ordered.filter(n => selected.has(n)),relpaths:[info.relpath]})); event.dataTransfer.effectAllowed = 'move'; });
      card.addEventListener('dragend', () => { draggingModule = ''; });
      dropArea(card,target,{mode:'replace',target_file:name,single:true},(names,event) => {
        const rect = card.getBoundingClientRect(), after = event.clientX > rect.left + rect.width / 2;
        const before = after ? local.ordered[local.ordered.indexOf(name) + 1] || null : name;
        return save({...local,ordered:reorder(local.ordered,new Set(names),before)});
      }, 'drop-replace', !detail ? payload => {
        if (payload.module !== 'pool_' + module || !Array.isArray(payload.relpaths) || payload.relpaths.length !== 1) return;
        return placeWithOptimism(target, [{relpath: payload.relpaths[0], target_module: module, replace_file: name}]);
      } : null);
      card.addEventListener('dragover',event => {
        if (!isInternal(event)) return;
        card.classList.remove('drop-replace','drop-before','drop-after');
        if (!detail && draggingModule === 'pool_' + module) { card.classList.add('drop-replace'); return; }
        const rect = card.getBoundingClientRect();
        card.classList.add(event.clientX > rect.left + rect.width / 2 ? 'drop-after' : 'drop-before');
      });
      ['dragleave','drop','dragend'].forEach(type => card.addEventListener(type,() => card.classList.remove('drop-replace','drop-before','drop-after')));
      const actions = [button('首图',() => save({...local,ordered:[name,...local.ordered.filter(n => n !== name)]})),button('禁用',() => { selected.delete(name); return save({...local,ordered:local.ordered.filter(n => n !== name),disabled:[...local.disabled,name]}); })];
      if (detail) {
        actions.push(button('放大',() => openLightbox(info)));
        if (info.too_tall) actions.push(button('切段', () => openSplitPreview(target, name)));
        const cropBtn = button('框选',() => openCrop(target,info)); cropBtn.title = '从该切片框选提取尺码图'; actions.push(cropBtn);
        const setChartBtn = button('设尺码',() => mutate(frozenTarget(currentRow,'size_chart'),'size-chart/extract',{source_relpath:info.relpath})); setChartBtn.title = '直接将此切片整张设为尺码表截图'; actions.push(setChartBtn);
      }
      bar(card,...actions);
      if (detail) card.querySelector('.bar').classList.add('detail-hover-bar');
      if (!detail) pickCards.push({card, relpath: info.relpath});
      syncPickButton(card, info.relpath);
      let unit = card;
      if (detail) {
        unit = el('div',undefined,'slice-unit'); const gap = el('div','＋ 插入','insert-zone'); gap.dataset.beforeFile = name;
        dropArea(gap,target,{mode:'insert',before_file:name},names => save({...local,ordered:reorder(local.ordered,new Set(names),name)}),'drop-before');
        append(unit,gap,card);
      }
      entry = {card, numNode, unit, relpath: info.relpath};
      slotCards.set(name, entry);
    }
    syncPickButton(entry.card, entry.relpath);
    entry.numNode.textContent = index === 0 ? '#1 首图' : '#' + (index + 1);
    if (selected.has(name)) entry.card.classList.add('selected'); else entry.card.classList.remove('selected');
    entry.card.classList.remove('located');
    return entry.unit;
  }
  function draw() {
    const phoneScroll = phone.scrollTop;
    enabled.replaceChildren(); reserve.replaceChildren(); unconfirmed.replaceChildren(); unconfirmedGrid.replaceChildren(); batchBar.replaceChildren(); batchBar.hidden = !detail || !selected.size; undoButton.disabled = !history.length;
    moreSummary.textContent = local.disabled.length ? `更多操作 / 已禁用图片恢复区 (${local.disabled.length})` : '更多操作 / 已禁用图片恢复区';
    refreshHeaderStatus();
    drawSplitBar();
    if (detail && selected.size) append(batchBar,el('span',`已选 ${selected.size} 张`),button('移到最前',() => save({...local,ordered:[...local.ordered.filter(n => selected.has(n)),...local.ordered.filter(n => !selected.has(n))]})),button('移到末尾',() => save({...local,ordered:reorder(local.ordered,selected,null)})),button('批量禁用',() => { const moving = local.ordered.filter(n => selected.has(n)); choose([]); return save({...local,ordered:local.ordered.filter(n => !moving.includes(n)),disabled:[...local.disabled,...moving]}); }),button('取消选择',() => { choose([]); draw(); }));
    const shown = detail ? local.ordered : local.ordered.slice(0,5);
    shown.forEach((name,index) => {
      if (!infos.has(name)) return;
      enabled.appendChild(shownCard(name, index));
    });
    if (!detail) for (let i = shown.length; i < 5; i++) { const slot = el('div',undefined,'empty-slot'); append(slot,el('span','#' + (i + 1) + ' 空槽'),picker(slot,target,'补图')); dropArea(slot,target,{mode:'append'},null,'drop-replace',poolCrossDrop); enabled.appendChild(slot); }
    const extras = detail ? [] : local.ordered.slice(5);
    [...extras,...local.disabled,...local.untracked].forEach(name => {
      if (!infos.has(name)) return; const card = mediaCard(infos.get(name)), untracked = local.untracked.includes(name), disabled = local.disabled.includes(name); card.classList.add(untracked ? 'untracked' : disabled ? 'disabled' : 'overflow'); card.dataset.filename = name;
      append(card,el('p',untracked ? '新增未确认' : disabled ? '已禁用' : '超过第 5 槽，请禁用','warning card-warn'));
      if (disabled || untracked) bar(card,button('启用并排到末尾',() => save({...local,ordered:[...local.ordered,name],disabled:local.disabled.filter(n => n !== name),untracked:local.untracked.filter(n => n !== name)})));
      if (untracked || !disabled) bar(card,button(untracked ? '确认禁用' : '禁用',() => save({...local,ordered:local.ordered.filter(n => n !== name),disabled:[...local.disabled,name],untracked:local.untracked.filter(n => n !== name)})));
      (untracked || extras.includes(name) ? unconfirmedGrid : reserve).appendChild(card);
    });
    if (unconfirmedGrid.children.length) unconfirmed.appendChild(unconfirmedGrid);
    if (local.untracked.length) bar(unconfirmed,button('确认全部新图并启用',() => save({...local,ordered:[...local.ordered,...local.untracked],untracked:[]})));
    if (detail) { drawPhone(); phone.scrollTop = phoneScroll; }
  }
  if (detail) box._clearSelection = () => {
    if (!selected.size) return;
    choose([]); anchor = null;
    slotCards.forEach(({card}) => card.classList.remove('selected','located'));
    batchBar.replaceChildren(); batchBar.hidden = true;
    const phoneScroll = phone.scrollTop;
    drawPhone();
    phone.scrollTop = phoneScroll;
  };
  box._syncOrderResult = nextRow => {
    if (!detail && (itemPool(nextRow)[module] || []).length > 0 && ((nextRow.modules[module].ordered_files.length < 5) !== initialCanPlaceMain)) return false;
    currentRow = nextRow; value = nextRow.modules[module];
    refreshHeaderStatus();
    drawSplitBar();
    const ws = $('workspace');
    if (ws && ws._syncTodo) ws._syncTodo(nextRow);
    if (detail) drawPhone();
    return true;
  };
  draw();
}
function dragGrip() {
  const grip = el('span', '⠿', 'drag-grip');
  grip.setAttribute('aria-hidden', 'true');
  return grip;
}
function mediaCard(info, skipRatioWarn = false, eager = false) {
  const card = el('div',undefined,'card'), kb = Math.max(1,Math.round((info.bytes || 0) / 1024));
  const nameNode = el('p',info.name,'card-name'), metaNode = el('p',`${info.width || '?'}×${info.height || '?'} · ${kb}KB`,'card-meta');
  nameNode.title = info.name; metaNode.title = `${info.width || '?'} × ${info.height || '?'} · ${info.format || '?'} · ${kb} KB`;
  append(card,image(info, 320, eager),nameNode,metaNode);
  if (info.error || (!skipRatioWarn && !info.ratio_ok)) append(card,el('p',info.error || '尺寸比例不合格','warning card-warn'));
  if (info.too_tall) append(card,el('p','超长切片 · 不上传','warning card-warn')); return card;
}
function renderSingle(row, module, parent) {
  const box = panel(LABELS[module],parent,module), value = row.modules[module], target = frozenTarget(row,module); status(box,row,module);
  append(box._actions,picker(box,target,'导入图片',{single:true}),clearButton(row,module));
  const body = el('div',undefined,'single-body'), file = value.files[0];
  const thumb = el('div',undefined,'single-thumb' + (file ? '' : ' empty-slot')), infoBox = el('div',undefined,'single-info');
  if (file) {
    const n = image(file, 320, true); n.addEventListener('click',() => openLightbox(file)); thumb.appendChild(n);
    append(infoBox,el('p',file.name,'card-name'),el('p',`${file.width || '?'} × ${file.height || '?'} · ${file.format || '?'} · ${Math.max(1,Math.round((file.bytes || 0) / 1024))} KB`,'card-meta'),el('p','点击缩略图放大 · 拖入单张图片或备选卡直接替换','hint'));
    if (!file.ratio_ok || file.error) append(infoBox,el('p',file.error || '尺寸比例不合格','warning card-warn'));
  } else {
    thumb.textContent = '空槽\n拖入';
    append(infoBox,el('p','当前无长图 · 跑批自动跳过','hint'),el('p','拖入单张竖长图或点右上「导入图片」','hint'));
  }
  const longCrossDrop = payload => {
    if (payload.module !== 'pool_long_image' || !Array.isArray(payload.relpaths) || payload.relpaths.length !== 1) return;
    return placeWithOptimism(target, [{relpath: payload.relpaths[0], target_module:'long_image', replace:!!file}]);
  };
  dropArea(body,target,{single:true}, null, 'drop-replace', longCrossDrop); append(body,thumb,infoBox); box.appendChild(body);
  if (module === 'long_image') {
    const longPool = itemPool(row).long_image || [];
    if (longPool.length) {
      const v = view(row), drawer = el('details', undefined, 'more candidate-drawer');
      drawer.open = !!v.poolOpen.long_image;
      drawer.addEventListener('toggle', () => { v.poolOpen.long_image = drawer.open; });
      append(drawer, el('summary', `长图备选图池 (${longPool.length} 张 · 仅 2:3 比例，可点按钮或拖入上方替换)`));
      const grid = el('div', undefined, 'reserve');
      longPool.forEach(info => {
        const card = mediaCard(info); card.draggable = true; card.dataset.relpath = info.relpath; card.appendChild(dragGrip());
        card.querySelector('img').addEventListener('click', () => openLightbox(info));
        card.addEventListener('dragstart', event => {
          draggingModule = 'pool_long_image';
          event.dataTransfer.setData(INTERNAL, JSON.stringify({scope:target.scope, folder_name:target.folder_name, module:'pool_long_image', relpaths:[info.relpath]}));
          event.dataTransfer.effectAllowed = 'copyMove';
        });
        card.addEventListener('dragend', () => { draggingModule = ''; });
        card.querySelector('.card-name').title = `${info.name} · ${info.width || '?'}×${info.height || '?'} · ${info.named_long ? '2160/长图命名 · ' : ''}来源：${info.source_folder || '根目录'}`;
        bar(card,
          busyButton(file ? '替换长图' : '设为长图', () => placeWithOptimism(target, [{relpath:info.relpath, target_module:'long_image', replace:!!file}])));
        grid.appendChild(card);
      });
      drawer.appendChild(grid); box.appendChild(drawer);
    }
  }
  return box;
}
function renderVideo(row, parent) {
  const box = panel('主图视频',parent,'video'), value = row.modules.video; status(box,row,'video');
  box._actions.appendChild(el('span','只读检视','badge no_material'));
  const body = el('div',undefined,'video-body');
  if (value.files.length) value.files.forEach(file => append(body,el('p',`${file.name} · ${(file.bytes / 1024 / 1024).toFixed(2)} MB`,'card-name')));
  else append(body,el('p','未检测到 视频.mp4 · 跑批自动跳过','hint'));
  append(body,el('p','请在本地款文件夹中准备或替换视频。','hint')); box.appendChild(body);
}
function colorList(row, id) {
  const list = el('datalist'); list.id = id;
  const all = [...effectiveSkuColors(row), ...((row.catalog_match || {}).colors || [])];
  const seen = new Set();
  all.forEach(color => { if (color && !seen.has(color)) { seen.add(color); const option = el('option'); option.value = color; list.appendChild(option); } });
  return list;
}
function colorProblem(color, colors) {
  if (typeof color !== 'string' || !color.trim() || color !== color.trim() || /^[.]/.test(color) || /[.]$/.test(color) || /[<>:"/\\|?*\x00-\x1f\x7f-\x9f]/.test(color) || /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)/i.test(color)) return '颜色名含非法文件名字符 / 保留名称';
  if (colors.filter(c => c.toUpperCase().toLowerCase() === color.toUpperCase().toLowerCase()).length > 1) return '缓存颜色大小写重名'; return '';
}
function renderSKU(row, parent) {
  const value = row.modules.sku_images, target = frozenTarget(row,'sku_images'), box = panel('SKU 颜色对位栏',parent,'sku_images'), v = view(row);
  const colors = effectiveSkuColors(row);
  status(box,row,'sku_images'); append(box._titleGroup,el('span',`目标色 ${colors.length} · 本地 ${value.files.length} 张`,'hint'));
  append(box._actions,picker(box,target),clearButton(row,'sku_images'));
  const skuInput = input('', '先输入本款 SKU 名称（多个用顿号、逗号或空格分隔，如：金色、银色）');
  function addSkuNames() {
    const raw = skuInput.value.trim();
    if (!raw) throw new Error('请先输入 SKU 名称');
    const parts = /[,，、;；|\n\r]/.test(raw) ? raw.split(/[,，、;；|\n\r]+/) : raw.split(/\s+/);
    const names = parts.map(s => s.trim()).filter(Boolean);
    if (!names.length) throw new Error('请输入有效的 SKU 名称');
    const merged = [...colors], seen = new Set(merged.map(c => c.toLocaleLowerCase()));
    names.forEach(name => {
      const bad = colorProblem(name, []);
      if (bad) throw new Error(`${name}：${bad}`);
      if (!seen.has(name.toLocaleLowerCase())) { seen.add(name.toLocaleLowerCase()); merged.push(name); }
    });
    const firstMissing = merged.find(c => !colorProblem(c, merged) && !value.files.some(info => info.color_name === c)) || null;
    return enqueueWrite({
      target, action:'sku_targets', buildBody:() => ({colors: merged}),
      onSuccess: result => {
        skuInput.value = '';
        v.activeSkuColor = firstMissing || nextMissingSkuColor(result);
        if (v.activeSkuColor) return `已自动保存 SKU 名称，请直接点击上方 1:1 或 3:4 图片配入【${v.activeSkuColor}】`;
        return '已自动保存 SKU 名称。';
      },
    });
  }
  skuInput.addEventListener('keydown', event => { if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); run(addSkuNames); } });
  const addBar = el('div', undefined, 'sku-add-bar');
  append(addBar, skuInput, button('添加 SKU 名称', addSkuNames, 'primary'), button('从后台读 SKU', async () => {
    if (!row.bound || !row.item_id) throw new Error('请先在上方绑定本款宝贝 ID，再从后台读取 SKU');
    message(`正在从后台只读读取【${row.item_id}】的 SKU 名称，请稍候（不会改动线上商品）…`);
    const folder = row.folder_name;
    const res = await globalWrite('sync_live_skus', {folder_name: folder});
    const latestRow = getRow(folder);
    if (latestRow) {
      current = latestRow;
      const nextColor = nextMissingSkuColor(latestRow);
      if (nextColor) {
        view(latestRow).activeSkuColor = nextColor;
        syncSkuPicking();
      }
    }
    if (res.warnings && res.warnings.length) message(res.warnings.join('；'), true);
    else if (res.stopped_error) message(res.stopped_error, true);
    else {
      const colorsRead = (res.synced && res.synced[0] && res.synced[0].colors) || [];
      const active = view(current || row).activeSkuColor;
      if (active) message(`已从后台同步 ${colorsRead.length} 个 SKU（${colorsRead.join('、')}），请点击上方图片配入【${active}】`);
      else message(`已从后台同步 ${colorsRead.length} 个 SKU 名称（${colorsRead.join('、')}）。`);
    }
  }));
  if (value.has_custom_targets && Array.isArray(value.catalog_colors) && value.catalog_colors.length) {
    addBar.appendChild(button('恢复索引/后台颜色', () => enqueueWrite({
      target, action: 'sku_targets', buildBody: () => ({colors: [], reset_to_catalog: true}),
      onSuccess: result => {
        v.activeSkuColor = nextMissingSkuColor(result);
        return v.activeSkuColor ? `已恢复后台/索引颜色清单，请点击上方图片配入【${v.activeSkuColor}】` : '已恢复后台/索引颜色清单。';
      },
    })));
  }
  const baseAddBarCount = addBar.children.length;
  box.appendChild(addBar);
  const slots = el('div',undefined,'sku-scroll'); slots.dataset.scrollKey = 'sku'; box.appendChild(colorList(row,'sku-colors')); box.appendChild(slots);
  const slotControls = [];
  colors.forEach(color => {
    const problem = colorProblem(color,colors), matched = value.files.find(info => info.color_name === color);
    const isPicking = !problem && v.activeSkuColor === color;
    const slot = el('div',undefined,'sku-slot' + (problem ? ' readonly' : isPicking ? ' picking' : '')), thumb = el('div',undefined,'sku-thumb'), meta = el('div',undefined,'sku-meta');
    slot.dataset.color = color; meta.appendChild(el('strong',color));
    if (matched) { const n = image(matched, 320, true); n.addEventListener('click',() => openLightbox(matched)); thumb.appendChild(n); }
    else thumb.textContent = '缺图';
    if (problem) meta.appendChild(el('p','只读警示：' + problem,'warning'));
    else {
      const options = {single:true,color_name:color};
      const hintNode = el('p', matched ? matched.name : isPicking ? '点击上方 1:1 / 3:4 图片配入' : '拖入或点「从上面选」生成 ' + color + '.jpg', 'hint');
      meta.appendChild(hintNode);
      const pickBtn = button(isPicking ? '取消选图' : '从上面选', () => { v.activeSkuColor = (v.activeSkuColor === color) ? null : color; syncSkuPicking(); }, isPicking ? 'primary' : '');
      const slotActions = [
        pickBtn,
        picker(meta,target,'投放单图',options),
        button('改名', () => {
          const nextName = prompt('输入新的 SKU 名称：', color);
          if (nextName === null) return;
          const trimmed = nextName.trim();
          if (!trimmed || trimmed === color) return;
          const nextList = colors.map(c => c === color ? trimmed : c);
          const bad = colorProblem(trimmed, nextList);
          if (bad) throw new Error(bad);
          return enqueueWrite({
            target, action:'sku_targets',
            buildBody:() => ({colors: nextList, rename_from: {[color]: trimmed}}),
            onSuccess: () => { if (v.activeSkuColor === color) v.activeSkuColor = trimmed; return `已自动保存并改名为【${trimmed}】`; },
          });
        }),
        button('移除', () => {
          if (matched && !confirm(`移除 SKU「${color}」？对应本地图片将备份，可恢复。`)) return;
          const nextList = colors.filter(c => c !== color);
          return enqueueWrite({
            target, action:'sku_targets',
            buildBody:() => ({colors: nextList, remove_deleted_files: true, removed_colors: [color]}),
            onSuccess: result => { if (v.activeSkuColor === color) v.activeSkuColor = nextMissingSkuColor(result); return `已自动保存并移除【${color}】`; },
          });
        }, 'danger'),
      ];
      bar(meta, ...slotActions);
      slotControls.push({color, matched, slot, pickBtn, hintNode});
      dropArea(slot, target, options, null, 'drop-replace', payload => {
        if (!['images_34', 'images_11', 'pool_images_34', 'pool_images_11'].includes(payload.module)) return;
        if (!Array.isArray(payload.relpaths) || payload.relpaths.length !== 1) throw new Error('请拖入单张图片匹配 SKU');
        return assignSkuFromAbove(row, color, payload.relpaths[0]);
      });
    }
    append(slot,thumb,meta); slots.appendChild(slot);
  });
  function syncPickControls() {
    const sku = v.activeSkuColor, base = Array.from(addBar.children).slice(0, baseAddBarCount);
    if (sku) {
      addBar.replaceChildren(...base,
        el('span', `正在为【${sku}】选图：点击上方 1:1 / 3:4 图片或拖入色槽`, 'badge picking-badge'),
        button('结束选图', () => { v.activeSkuColor = null; syncSkuPicking(); }));
    } else {
      const nextColor = nextMissingSkuColor(row);
      if (nextColor) addBar.replaceChildren(...base, button('从上方图配 SKU', () => { v.activeSkuColor = nextColor; syncSkuPicking(); }));
      else addBar.replaceChildren(...base);
    }
    slotControls.forEach(({color, matched, slot, pickBtn, hintNode}) => {
      const isPicking = sku === color;
      if (isPicking) slot.classList.add('picking'); else slot.classList.remove('picking');
      if (hintNode && !matched) hintNode.textContent = isPicking ? '点击上方 1:1 / 3:4 图片配入' : '拖入或点「从上面选」生成 ' + color + '.jpg';
      if (pickBtn) { pickBtn.textContent = isPicking ? '取消选图' : '从上面选'; pickBtn.className = isPicking ? 'primary' : ''; }
    });
  }
  syncPickControls();
  box._syncPicking = syncPickControls;
  const unmatched = value.files.filter(info => !colors.includes(info.color_name));
  unmatched.forEach(info => {
    const slot = el('div',undefined,'sku-slot local-sku'), thumb = el('div',undefined,'sku-thumb'), meta = el('div',undefined,'sku-meta');
    slot.dataset.localSku = info.name; const n = image(info); n.addEventListener('click',() => openLightbox(info)); thumb.appendChild(n);
    append(meta,el('strong',info.color_name || info.name),el('p',colors.length ? '未匹配目标色' : `${info.width || '?'}×${info.height || '?'} · 本地 SKU`,colors.length ? 'warning' : 'hint'));
    append(slot,thumb,meta); slots.appendChild(slot);
  });
  if (!colors.length && !value.files.length) append(box,el('p','可点「从后台读 SKU」、导入欢乐逛/千牛商品表，或在上方手动输入本款 SKU 名称，再从上方主图点选配图。','hint'));
  else if (colors.length && unmatched.length) append(box,el('p',`未匹配目标 SKU 名称：${unmatched.map(info => info.name).join('、')}`,'warning'));
  else if (!colors.length && unmatched.length) append(box,el('p','尚未录入目标 SKU 名称，以上为本地已有 SKU 图；可在下方校正颜色名。','hint'));
  const mappings = [], mapSources = [...value.files];
  if (mapSources.length) {
    const more = el('details',undefined,'more'), mapGrid = el('div',undefined,'sku-map-grid');
    append(more,el('summary',`已有 SKU 图颜色名校正 (${mapSources.length})`),mapGrid);
    mapSources.forEach(info => {
      const card = mediaCard(info), field = input('','精确颜色名'); field.setAttribute('list','sku-colors');
      append(card,field,el('p',`当前：${info.color_name || info.name}`,'hint')); mapGrid.appendChild(card); mappings.push({info,field});
    });
    bar(more,button('应用 SKU 映射校正',() => { const chosen = mappings.filter(v => v.field.value); chosen.forEach(({field}) => { const problem = colorProblem(field.value,colors); if (problem) throw new Error(problem); }); return mutate(target,'sku',{mappings:chosen.map(({info,field}) => ({source_relpath:info.relpath,color_name:field.value}))}); }));
    box.appendChild(more);
  }
}
async function extractAndReview(target, info) {
  await mutate(target, 'size-chart/extract', {source_relpath:info.relpath});
  const fresh = sameTarget(target) && getRow(target.folder_name);
  if (fresh) return openChartReview(fresh);
}
function renderChart(row, parent) {
  const box = panel('尺码表 · 提取与审核', parent, 'size_chart'), value = row.modules.size_chart, target = frozenTarget(row, 'size_chart'); status(box, row, 'size_chart');
  const sources = [...row.modules.detail.files, ...(row.loose_files || [])], candidates = el('div', undefined, 'candidates-grid'), source = el('select'); source.setAttribute('aria-label', '框选原图');
  sources.forEach(info => { const option = el('option', info.relpath); option.value = info.relpath; source.appendChild(option); }); if (sources.length) source.value = sources[0].relpath;
  append(box._actions, button('扫描候选', async () => {
    message('正在离线扫描尺码候选…'); const results = await api('size-chart/candidates', {scope: target.scope, folder_name: target.folder_name}, target); candidates.replaceChildren();
    if (!results.length) append(candidates, el('p', '未发现候选，请选择详情原图框选。', 'hint'));
    results.forEach((info, idx) => {
      const card = mediaCard(info);
      append(card, el('p', (info.hit_words || []).join('/') + ' ' + (info.text_preview || info.error || ''), 'hint card-meta'));
      bar(card, busyButton(idx === 0 ? '采用并去 OCR 核对' : '采用并核对', () => extractAndReview(target, info), idx === 0 ? 'primary' : ''),
        button('框选此候选', () => openCrop(target, info)));
      candidates.appendChild(card);
    }); message('扫描完成，请核对候选。');
  }), picker(box, target, '导入截图', {single: true}), clearButton(row, 'size_chart'));
  const body = el('div', undefined, 'single-body'), file = value.files[0];
  const thumb = el('div', undefined, 'single-thumb' + (file ? '' : ' empty-slot')), infoBox = el('div', undefined, 'single-info'), pickBar = el('div', undefined, 'chart-select-bar');
  if (file) { const n = image(file, 320, true); n.addEventListener('click', () => openLightbox(file)); thumb.appendChild(n); }
  else thumb.textContent = '无截图\n拖入';
  dropArea(thumb, target, {single: true}, null, 'drop-replace', payload => {
    if (payload.module !== 'detail') return;
    if ((payload.files || []).length > 1) throw new Error('一次只能拖入单张详情切片设为尺码表。');
    if (payload.relpaths?.length !== 1) return;
    return mutate(target, 'size-chart/extract', {source_relpath:payload.relpaths[0]});
  });
  append(pickBar, source, button('框选提取', () => { const info = sources.find(v => v.relpath === source.value); if (!info) throw new Error('请先导入详情原图或扫描候选。'); openCrop(target, info); }));
  append(infoBox, el('p', '审核状态：' + value.review_status, 'chart-status'));
  if (file) {
    if (value.status === 'ready' && value.chart_summary) {
      const cs = value.chart_summary, sizeText = (cs.sizes || []).join(' / ');
      append(infoBox, el('p', `已核对 ${cs.row_count} 行 × ${(cs.headers || []).length} 列${sizeText ? '（' + sizeText + '）' : ''}`, 'hint'));
    }
    bar(infoBox, button(value.status === 'ready' ? '查看 / 修改尺码表' : '识别并审核尺码表', () => openChartReview(row), value.status === 'ready' ? '' : 'primary'));
  }
  append(infoBox, pickBar, el('p', '提取或导入截图后，直接点「识别并审核尺码表」在此页完成核对。', 'hint'));
  append(body, thumb, infoBox); append(box, body, candidates);
}
const CHART_HAN_HEADER = /^[\u4e00-\u9fff]{1,4}$/;
function validateChartGrid(headers, rows) {
  if (!Array.isArray(headers) || headers.length < 2 || !Array.isArray(rows) || !rows.length) return '尺码表必须包含「尺寸」、至少一个数据列和一行数据。';
  if (headers[0] !== '尺寸') return '第一列表头必须严格为「尺寸」。';
  const seenHeaders = new Set();
  for (const h of headers) {
    if (typeof h !== 'string' || !CHART_HAN_HEADER.test(h)) return `列头「${h}」不符合规则（仅中文、最多4字）。`;
    if (seenHeaders.has(h)) return `列头「${h}」重复，请修正。`;
    seenHeaders.add(h);
  }
  const seenSizes = new Set();
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    if (!Array.isArray(r) || r.length !== headers.length) return `第 ${i + 1} 行列数与表头不一致。`;
    const size = typeof r[0] === 'string' ? r[0] : '';
    if (!size.trim() || size !== size.trim()) return `第 ${i + 1} 行尺码不能为空或含首尾空格。`;
    if (seenSizes.has(size)) return `尺码「${size}」重复，请修正。`;
    seenSizes.add(size);
  }
  return '';
}
function syncChartDialogButtons() {
  const saving = !!(chartSession && chartSession.saving);
  const busy = !chartSession || chartSession.busy || saving;
  const ready = !busy && !chartSession.unitDirty && !chartSession.stale
    && chartSession.headers.length >= 2 && chartSession.rows.length >= 1;
  $('chart-review-approve').disabled = !ready;
  $('chart-review-reocr').disabled = busy;
  if ($('chart-review-jin')) $('chart-review-jin').disabled = busy;
  if ($('chart-review-reload')) {
    $('chart-review-reload').hidden = !(chartSession && chartSession.stale);
    $('chart-review-reload').disabled = busy;
  }
  if ($('chart-review-cancel')) $('chart-review-cancel').disabled = saving;
  ['chart-add-row', 'chart-del-row', 'chart-add-col', 'chart-del-col'].forEach(id => { $(id).disabled = busy; });
  $('chart-undo-del').disabled = busy || !chartSession.undoStack.length;
  $('chart-review-table-wrap').querySelectorAll('input').forEach(node => { node.disabled = busy; });
}
function renderChartTable() {
  const wrap = $('chart-review-table-wrap');
  wrap.replaceChildren();
  if (!chartSession) return;
  const tbl = el('table', undefined, 'chart-edit-table');
  const thead = el('thead'), headRow = el('tr');
  headRow.appendChild(el('th', '行', 'row-num'));
  function makeCellInput(r, c, value) {
    const field = input(value);
    field.type = 'text';
    field.disabled = !!(chartSession && (chartSession.busy || chartSession.saving));
    field.dataset.row = String(r);
    field.dataset.col = String(c);
    if (chartSession.suspectSet.has(r + ',' + c)) field.classList.add('suspect');
    if (chartSession.selectedRow === r && chartSession.selectedCol === c) field.classList.add('active-cell');
    const selectCell = () => {
      if (!chartSession || chartSession.saving) return;
      chartSession.selectedRow = r; chartSession.selectedCol = c;
      $('chart-review-selection').textContent = `已选中：${r === -1 ? '列头行' : '第 ' + (r + 1) + ' 行'}，第 ${c + 1} 列${c === 0 ? '（尺寸列不可删除）' : ''}`;
      wrap.querySelectorAll('.active-cell').forEach(n => n.classList.remove('active-cell'));
      field.classList.add('active-cell');
    };
    field.addEventListener('focus', selectCell);
    field.addEventListener('click', selectCell);
    field.addEventListener('input', () => {
      if (!chartSession || chartSession.busy || chartSession.saving) return;
      if (r === -1) chartSession.headers[c] = field.value;
      else chartSession.rows[r][c] = field.value;
      chartSession.dirty = true;
      $('chart-review-error').textContent = '';
    });
    return field;
  }
  chartSession.headers.forEach((h, c) => { const th = el('th'); th.appendChild(makeCellInput(-1, c, h)); headRow.appendChild(th); });
  thead.appendChild(headRow);
  const tbody = el('tbody');
  chartSession.rows.forEach((rowValues, r) => {
    const tr = el('tr');
    tr.appendChild(el('td', String(r + 1), 'row-num'));
    rowValues.forEach((cellVal, c) => { const td = el('td'); td.appendChild(makeCellInput(r, c, cellVal)); tr.appendChild(td); });
    tbody.appendChild(tr);
  });
  append(tbl, thead, tbody);
  wrap.appendChild(tbl);
  syncChartDialogButtons();
}
async function loadChartOcr(forceOcr) {
  if (!chartSession) return;
  const seq = ++chartReqSeq, session = chartSession;
  session.busy = true;
  syncChartDialogButtons();
  $('chart-review-error').textContent = '';
  $('chart-review-selection').textContent = forceOcr ? '正在重新识别尺码表，请稍候…' : '正在离线读取 / 识别尺码表，请稍候…';
  try {
    const res = await api('size-chart/ocr', {
      scope: session.target.scope,
      folder_name: session.target.folder_name,
      force_ocr: !!forceOcr,
      weight_jin_to_kg: forceOcr ? !!$('chart-review-jin').checked : false,
    }, session.target);
    if (chartSession !== session || seq !== chartReqSeq || !$('chart-review-dialog').open) return;
    session.screenshot_sha256 = res.screenshot_sha256 || '';
    session.review_identity = res.review_identity ? {...res.review_identity} : {sha256: null};
    session.headers = [...(res.headers || [])];
    session.rows = (res.rows || []).map(r => [...r]);
    session.processing = res.processing || null;
    session.suspectSet = new Set((res.suspicious_cells || []).map(([r, c]) => r + ',' + c));
    session.undoStack = [];
    session.selectedRow = null;
    session.selectedCol = null;
    session.dirty = !!forceOcr;
    session.stale = false;
    const actualJin = !!(res.processing && res.processing.weight_jin_to_kg === true);
    $('chart-review-jin').checked = actualJin;
    session.appliedJinToKg = actualJin;
    session.unitDirty = false;
    setImageSource($('chart-review-image'), res.screenshot_url);
    $('chart-review-selection').textContent = res.from_saved && res.approved
      ? '已加载上次审核通过的尺码表；可直接修改并重新保存，或点「重新识别」。'
      : session.suspectSet.size
        ? `识别完成，发现 ${session.suspectSet.size} 处红底可疑格，请对照上方截图核对后点保存。`
        : '识别完成，请对照截图核对无误后点击「审核通过并保存」。';
    renderChartTable();
  } catch (error) {
    if (chartSession === session && seq === chartReqSeq) {
      $('chart-review-error').textContent = error.message;
      $('chart-review-selection').textContent = '';
    }
  } finally {
    if (chartSession === session && seq === chartReqSeq) {
      session.busy = false;
      syncChartDialogButtons();
    }
  }
}
function openChartReview(row) {
  const latest = getRow(row.folder_name) || row;
  const file = (((latest.modules || {}).size_chart || {}).files || [])[0];
  if (!file) throw new Error('请先导入或从详情图提取尺码表截图。');
  dialogFocus.set('chart-review-dialog', document.activeElement);
  const target = frozenTarget(latest, 'size_chart');
  $('chart-review-jin').checked = false;
  chartSession = {
    target, screenshot_sha256: '', review_identity: {sha256: null},
    headers: [], rows: [], suspectSet: new Set(), processing: null,
    selectedRow: null, selectedCol: null, undoStack: [],
    dirty: false, busy: true, saving: false, stale: false,
    appliedJinToKg: false, unitDirty: false,
  };
  setImageSource($('chart-review-image'), file.url);
  $('chart-review-table-wrap').replaceChildren();
  $('chart-review-error').textContent = '';
  syncChartDialogButtons();
  $('chart-review-dialog').showModal();
  return loadChartOcr(false);
}
function openLightbox(info) { dialogFocus.set('lightbox-dialog',document.activeElement); const n = $('lightbox-image'); setImageSource(n, info.url); n.alt = info.name; $('lightbox-dialog').showModal(); }
let splitSession = null;
function formatSplitMessage(res) {
  const s = (res && res.split_summary) || {};
  const unsplit = (s.unsplit_files || []).length;
  if (s.split_count > 0 && unsplit) return `已智能切段 ${s.split_count} 张（生成 ${s.generated_count} 段）；另有 ${unsplit} 张无通栏白边未自动硬切，请点「预览切线并确认切段」。`;
  if (s.split_count > 0) return `已智能切段 ${s.split_count} 张超长详情图（生成 ${s.generated_count} 段），375px 预览已同步更新。`;
  if (unsplit) return `未检出安全通栏白边（${unsplit} 张未自动硬切），请在详情区点「预览切线并确认切段」人工确认。`;
  return '当前没有需要切段的超长详情图。';
}
async function openSplitPreview(target, filename) {
  const row = getRow(target.folder_name), dialog = $('split-preview-dialog');
  const previous = document.activeElement;
  const preview = await api('detail/split-preview', {scope:target.scope, folder_name:target.folder_name, target_file:filename}, target);
  if (!sameTarget(target) || getRow(target.folder_name)?.revision !== row.revision || dialog.open) return;
  if (!preview.too_tall) throw new Error('当前图片无需切段。');
  splitSession = {target, filename, cuts:preview.cuts, revision:row.revision, preview};
  dialogFocus.set('split-preview-dialog', previous);
  const status = $('split-preview-status'), lines = $('split-preview-lines'), image = $('split-preview-image');
  status.textContent = preview.can_auto_split ? '已识别白边安全切缝' : '未检出通栏白边 · 需人工确认均匀切线';
  status.className = preview.can_auto_split ? 'badge ready' : 'badge warn';
  $('split-preview-heights').textContent = preview.segment_heights.join(' / ') + ' px';
  lines.replaceChildren();
  for (const cut of preview.cuts) {
    const line = el('div', undefined, 'split-preview-line');
    line.style.top = (cut / preview.height * 100) + '%';
    lines.appendChild(line);
  }
  $('split-confirm').disabled = true;
  image.onload = () => { if (splitSession?.preview === preview) $('split-confirm').disabled = false; };
  image.onerror = () => { if (splitSession?.preview === preview) status.textContent = '原图加载失败，请重新打开。'; };
  setImageSource(image, preview.url);
  dialog.showModal();
}
$('split-confirm').addEventListener('click', () => run(async () => {
  if (!splitSession || $('split-confirm').disabled) return;
  const {target, filename, cuts, revision} = splitSession;
  $('split-preview-dialog').close();
  await enqueueWrite({target, action:'detail/split-tall', expectedRevision:revision,
    buildBody:() => ({files:[filename], allow_fallback:true, custom_cuts:cuts}), onSuccess:formatSplitMessage});
}));
$('split-preview-dialog').addEventListener('close', () => {
  splitSession = null;
  $('split-preview-image').onload = null;
  $('split-preview-image').onerror = null;
});

function openCrop(target, info) {
  dialogFocus.set('crop-dialog',document.activeElement);
  const n = $('crop-image'); cropSession = {target:Object.freeze({...target,module:'size_chart'}),info,ready:false,start:null,box:null}; $('crop-full').disabled = true; $('crop-confirm').disabled = true; $('crop-selection').hidden = true; $('crop-hint').textContent = '正在加载原图…';
  n.onload = () => { if (!cropSession || cropSession.info !== info) return; cropSession.ready = n.naturalWidth >= 8 && n.naturalHeight >= 8; $('crop-full').disabled = !cropSession.ready; $('crop-hint').textContent = cropSession.ready ? '拖拽框选尺码区域。' : '图片尺寸太小，无法提取。'; };
  n.onerror = () => { if (cropSession) { cropSession.ready = false; $('crop-full').disabled = true; $('crop-confirm').disabled = true; $('crop-hint').textContent = '原图加载失败，请重新打开。'; } };
  setImageSource(n, info.url); $('crop-dialog').showModal();
}
$('crop-full').addEventListener('click', () => run(async () => {
  if (!cropSession?.ready) return;
  const {target, info} = cropSession;
  $('crop-dialog').close();
  await extractAndReview(target, info);
}));
function cropPoint(event) { const rect = $('crop-image').getBoundingClientRect(); return [Math.max(0,Math.min(rect.width,event.clientX - rect.left)),Math.max(0,Math.min(rect.height,event.clientY - rect.top))]; }
function drawCrop(event) {
  if (!cropSession || !cropSession.ready || !cropSession.start) return;
  const end = cropPoint(event), start = cropSession.start, n = $('crop-image'), rect = n.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const left = Math.min(start[0],end[0]), top = Math.min(start[1],end[1]), right = Math.max(start[0],end[0]), bottom = Math.max(start[1],end[1]);
  const box = [Math.round(left * n.naturalWidth / rect.width),Math.round(top * n.naturalHeight / rect.height),Math.round(right * n.naturalWidth / rect.width),Math.round(bottom * n.naturalHeight / rect.height)];
  cropSession.box = box; const selection = $('crop-selection'); selection.hidden = false; Object.assign(selection.style,{left:left + 'px',top:top + 'px',width:(right - left) + 'px',height:(bottom - top) + 'px'});
  const valid = box[2] - box[0] >= 8 && box[3] - box[1] >= 8; $('crop-confirm').disabled = !valid; $('crop-hint').textContent = valid ? `提取 ${box[2] - box[0]} × ${box[3] - box[1]} 像素` : '选区宽高均须至少 8 像素。';
}
$('crop-image').addEventListener('mousedown',event => { if (!cropSession || !cropSession.ready) return; event.preventDefault(); cropSession.start = cropPoint(event); cropSession.box = null; $('crop-confirm').disabled = true; $('crop-selection').hidden = true; });
window.addEventListener('mousemove',drawCrop);
window.addEventListener('mouseup',event => { drawCrop(event); if (cropSession) cropSession.start = null; });
$('crop-confirm').addEventListener('click',() => run(async () => {
  if (!cropSession || !cropSession.ready || !cropSession.box || $('crop-confirm').disabled) return;
  const {target,info,box} = cropSession; $('crop-dialog').close(); cropSession = null; return mutate(target,'size-chart/extract',{source_relpath:info.relpath,crop_box:[...box]});
}));
$('chart-review-jin').addEventListener('change', () => {
  if (!chartSession || chartSession.busy || chartSession.saving) return;
  chartSession.unitDirty = $('chart-review-jin').checked !== chartSession.appliedJinToKg;
  if (chartSession.unitDirty) {
    $('chart-review-error').textContent = '体重单位选项已修改，请先点「重新识别」并核对换算后的数值，再保存。';
  } else if ($('chart-review-error').textContent.includes('体重单位选项已修改')) {
    $('chart-review-error').textContent = '';
  }
  syncChartDialogButtons();
});
$('chart-review-reocr').addEventListener('click', () => {
  if (!chartSession || chartSession.busy || chartSession.saving) return;
  if (chartSession.dirty && !confirm('重新识别会覆盖当前表格中未保存的修改，是否继续？')) return;
  return loadChartOcr(true);
});
$('chart-review-reload').addEventListener('click', () => {
  if (!chartSession || chartSession.busy || chartSession.saving) return;
  return loadChartOcr(false);
});
$('chart-add-row').addEventListener('click', () => {
  if (!chartSession || chartSession.busy) return;
  chartSession.undoStack = [];
  chartSession.rows.push(new Array(chartSession.headers.length).fill(''));
  chartSession.dirty = true;
  $('chart-review-error').textContent = '';
  renderChartTable();
});
$('chart-del-row').addEventListener('click', () => {
  if (!chartSession || chartSession.busy) return;
  const r = chartSession.selectedRow;
  if (r === null || r < 0 || r >= chartSession.rows.length) {
    $('chart-review-error').textContent = '请先点击要删除的数据行里的格子（列头行不可删除）。';
    return;
  }
  const removed = chartSession.rows.splice(r, 1)[0];
  const shifted = new Set(), removedSuspectCols = [];
  chartSession.suspectSet.forEach(k => {
    const [sr, sc] = k.split(',').map(Number);
    if (sr === r) removedSuspectCols.push(sc);
    else if (sr > r) shifted.add((sr - 1) + ',' + sc);
    else shifted.add(k);
  });
  chartSession.suspectSet = shifted;
  chartSession.undoStack.push({type: 'row', index: r, row: removed, suspectCols: removedSuspectCols});
  chartSession.selectedRow = chartSession.rows.length ? Math.min(r, chartSession.rows.length - 1) : null;
  chartSession.dirty = true;
  $('chart-review-error').textContent = '';
  renderChartTable();
});
$('chart-add-col').addEventListener('click', () => {
  if (!chartSession || chartSession.busy) return;
  chartSession.undoStack = [];
  chartSession.headers.push('');
  chartSession.rows.forEach(row => row.push(''));
  chartSession.dirty = true;
  $('chart-review-error').textContent = '';
  renderChartTable();
});
$('chart-del-col').addEventListener('click', () => {
  if (!chartSession || chartSession.busy) return;
  const c = chartSession.selectedCol;
  if (c === null || c < 0 || c >= chartSession.headers.length) {
    $('chart-review-error').textContent = '请先点击要删除那一列中的任意格子。';
    return;
  }
  if (c === 0) {
    $('chart-review-error').textContent = '第 1 列「尺寸」受保护，不可删除。';
    return;
  }
  const header = chartSession.headers.splice(c, 1)[0];
  const values = chartSession.rows.map(row => row.splice(c, 1)[0]);
  const shifted = new Set(), removedSuspectRows = [];
  chartSession.suspectSet.forEach(k => {
    const [sr, sc] = k.split(',').map(Number);
    if (sc === c) removedSuspectRows.push(sr);
    else if (sc > c) shifted.add(sr + ',' + (sc - 1));
    else shifted.add(k);
  });
  chartSession.suspectSet = shifted;
  chartSession.undoStack.push({type: 'col', index: c, header, values, suspectRows: removedSuspectRows});
  chartSession.selectedCol = Math.min(c, chartSession.headers.length - 1);
  chartSession.dirty = true;
  $('chart-review-error').textContent = '';
  renderChartTable();
});
$('chart-undo-del').addEventListener('click', () => {
  if (!chartSession || chartSession.busy || !chartSession.undoStack.length) return;
  const entry = chartSession.undoStack.pop();
  if (entry.type === 'row') {
    chartSession.rows.splice(entry.index, 0, entry.row);
    const shifted = new Set();
    chartSession.suspectSet.forEach(k => {
      const [sr, sc] = k.split(',').map(Number);
      shifted.add((sr >= entry.index ? sr + 1 : sr) + ',' + sc);
    });
    (entry.suspectCols || []).forEach(sc => shifted.add(entry.index + ',' + sc));
    chartSession.suspectSet = shifted;
  } else if (entry.type === 'col') {
    chartSession.headers.splice(entry.index, 0, entry.header);
    chartSession.rows.forEach((row, idx) => row.splice(entry.index, 0, entry.values[idx] || ''));
    const shifted = new Set();
    chartSession.suspectSet.forEach(k => {
      const [sr, sc] = k.split(',').map(Number);
      shifted.add(sr + ',' + (sc >= entry.index ? sc + 1 : sc));
    });
    (entry.suspectRows || []).forEach(sr => shifted.add(sr + ',' + entry.index));
    chartSession.suspectSet = shifted;
  }
  chartSession.dirty = true;
  $('chart-review-error').textContent = '';
  renderChartTable();
});
$('chart-review-approve').addEventListener('click', () => {
  if (!chartSession || chartSession.busy || chartSession.saving) return;
  if (chartSession.stale) {
    $('chart-review-error').textContent = '磁盘审核身份已变化，请点「加载最新审核稿」或「重新识别」后再保存。';
    syncChartDialogButtons();
    return;
  }
  if (chartSession.unitDirty) {
    $('chart-review-error').textContent = '体重单位选项已修改，请先点「重新识别」并核对换算后的数值，再保存。';
    syncChartDialogButtons();
    return;
  }
  const err = validateChartGrid(chartSession.headers, chartSession.rows);
  if (err) { $('chart-review-error').textContent = err; return; }
  const session = chartSession;
  const frozenPayload = {
    screenshot_sha256: session.screenshot_sha256,
    review_identity: session.review_identity ? {...session.review_identity} : {sha256: null},
    headers: [...session.headers],
    rows: session.rows.map(r => [...r]),
    processing: session.processing ? JSON.parse(JSON.stringify(session.processing)) : null,
  };
  session.saving = true;
  session.busy = true;
  syncChartDialogButtons();
  $('chart-review-error').textContent = '';
  return enqueueWrite({
    target: session.target,
    action: 'size-chart/approve',
    buildBody: () => frozenPayload,
    onSuccess: () => '尺码表已审核通过并保存。',
  }).then(() => {
    if (chartSession === session) {
      session.saving = false;
      session.busy = false;
      if ($('chart-review-dialog').open) $('chart-review-dialog').close();
    }
  }).catch(error => {
    if (chartSession === session) {
      session.saving = false;
      session.busy = false;
      if (error.status === 409) {
        session.stale = true;
        $('chart-review-error').textContent = error.message + ' 请点「加载最新审核稿」或「重新识别」后再次保存。';
      } else {
        $('chart-review-error').textContent = error.message;
      }
      syncChartDialogButtons();
    }
  });
});
if (typeof HTMLButtonElement === 'undefined' || !('commandForElement' in HTMLButtonElement.prototype)) {
  $('split-cancel').addEventListener('click', () => $('split-preview-dialog').close());
  $('crop-cancel').addEventListener('click', () => $('crop-dialog').close());
  $('chart-review-cancel').addEventListener('click', () => {
    if (chartSession && chartSession.saving) return;
    $('chart-review-dialog').close();
  });
  $('lightbox-close').addEventListener('click', () => $('lightbox-dialog').close());
}
$('crop-dialog').addEventListener('close',() => { cropSession = null; $('crop-image').onload = null; $('crop-image').onerror = null; });
$('chart-review-dialog').addEventListener('cancel', event => {
  if (chartSession && chartSession.saving) event.preventDefault();
});
$('chart-review-dialog').addEventListener('close', () => {
  chartSession = null;
  $('chart-review-image').removeAttribute('src');
  $('chart-review-jin').checked = false;
  $('chart-review-table-wrap').replaceChildren();
  $('chart-review-error').textContent = '';
  $('chart-review-selection').textContent = '';
});
if (typeof HTMLDialogElement === 'undefined' || !('closedBy' in HTMLDialogElement.prototype)) {
  $('lightbox-dialog').addEventListener('click', event => {
    if (event.target !== $('lightbox-dialog')) return;
    const rect = $('lightbox-dialog').getBoundingClientRect();
    if (rect.top <= event.clientY && event.clientY <= rect.top + rect.height && rect.left <= event.clientX && event.clientX <= rect.left + rect.width) return;
    $('lightbox-dialog').close();
  });
}
['split-preview-dialog','crop-dialog','chart-review-dialog','lightbox-dialog'].forEach(id => $(id).addEventListener('close',() => {
  if (id !== 'chart-review-dialog') $(id === 'crop-dialog' ? 'crop-image' : id === 'split-preview-dialog' ? 'split-preview-image' : 'lightbox-image').removeAttribute('src');
  const previous = dialogFocus.get(id), target = previous && previous.isConnected ? previous : $('workspace');
  if (target && target.focus) target.focus({preventScroll:true}); dialogFocus.delete(id);
}));
$('search').addEventListener('input',renderItems); $('filter').addEventListener('change',renderItems);
$('refresh').addEventListener('click',() => run(refresh));
$('dismiss-message').addEventListener('click',() => { errorVisible = false; message(''); });
$('next-pending').addEventListener('click',() => {
  if (!state) return;
  const rows = visibleItems(), at = rows.findIndex(row => current && row.folder_name === current.folder_name);
  const available = rows.length - (at >= 0 ? 1 : 0);
  for (let offset = 1; offset <= available; offset++) {
    const row = rows[(at + offset) % rows.length];
    if (!row.error && (!row.bound || needsAttention(row))) { selectItem(row); return; }
  }
  setNextPendingStatus('当前筛选范围内没有下一待处理款。');
});
window.addEventListener('keydown',event => {
  if (event.key === 'Escape' && !document.querySelector('dialog[open]')) {
    closeHeaderMenus();
    $('module-detail')?._clearSelection?.();
    return;
  }
  if (!state || !['ArrowUp','ArrowDown'].includes(event.key) || document.querySelector('dialog[open]') || event.target && (['INPUT','SELECT','TEXTAREA'].includes(event.target.tagName) || event.target.isContentEditable)) return;
  const rows = visibleItems().filter(r => !r.error), at = rows.findIndex(r => current && r.folder_name === current.folder_name), next = at < 0 ? 0 : at + (event.key === 'ArrowDown' ? 1 : -1); if (rows[next]) { event.preventDefault(); selectItem(rows[next]); }
});
function formatConvertSummary(r) {
  return (r.reused_pngs || 0) > 0
    ? `新转白底 JPG ${r.total_pngs} 张（复用已有 JPG ${r.reused_pngs} 张，涉及 ${r.converted_count} 款）`
    : `新转白底 JPG ${r.total_pngs} 张（${r.converted_count} 款）`;
}
$('smart-organize').addEventListener('click', () => run(async () => {
  if (!state) return;
  closeHeaderMenus();
  const pinned = {scope: state.scope, token: csrf};
  const assertSameScope = completed => {
    if (!state || state.scope !== pinned.scope || csrf !== pinned.token) {
      const done = completed.length ? `已完成：${completed.join('，')}。` : '尚未执行写入。';
      throw new Error(`店铺空间或素材目录已切换，已立即停止后续步骤。${done}`);
    }
  };
  const parts = [];
  let hasErr = false;
  try {
    if ((state.catalog_count || 0) > 0 && state.items.some(r => !r.error && !r.bound)) {
      message('第 1 步：正在按商品索引匹配绑定宝贝 ID…');
      await globalWrite('batch_bind', {}, pinned, {
        onCommitted: b => parts.push(`绑定 ID ${b.bound_count} 款` + (b.skipped_count ? `（跳过未唯一匹配 ${b.skipped_count} 款）` : '')),
      });
      assertSameScope(parts);
    }
    message('正在整批按比例自动归位…');
    await globalWrite('batch_auto_organize', {}, pinned, {
      onCommitted: o => {
        parts.push(`归位 ${o.organized_count}/${o.total_count} 款`);
        if (o.errors && o.errors.length) { hasErr = true; parts.push('归位提示：' + o.errors.join('；')); }
      },
    });
    assertSameScope(parts);
    if (state.items.some(r => !r.error && (r.png_count || 0) > 0)) {
      message('正在将 PNG 自动转为白底真 JPG…');
      await globalWrite('batch_convert_pngs', {}, pinned, {
        onCommitted: c => {
          parts.push(formatConvertSummary(c));
          if (c.errors && c.errors.length) { hasErr = true; parts.push('转换提示：' + c.errors.join('；')); }
        },
      });
      assertSameScope(parts);
    }
    message('一键智能整理完成：' + parts.join('，') + '。请处理左侧标红的款，再同步任务。', hasErr);
  } catch (error) {
    if (parts.length && !error.message.includes('已完成：')) {
      error.message += `（已完成：${parts.join('，')}）`;
    }
    throw error;
  }
}));
$('batch-organize').addEventListener('click',() => { closeHeaderMenus(); return run(async () => {
  const r = await globalWrite('batch_auto_organize');
  message(`整批按比例归位完成：已归位 ${r.organized_count}/${r.total_count} 款` + (r.organized_folders && r.organized_folders.length ? `（${r.organized_folders.join('、')}）` : '（暂无新增可无歧义归位的款）'));
}); });
$('batch-bind').addEventListener('click',() => { closeHeaderMenus(); return run(async () => {
  const r = await globalWrite('batch_bind');
  message(`批量匹配绑定完成：新绑定 ${r.bound_count} 款，跳过未唯一匹配 ${r.skipped_count} 款` + (r.bound && r.bound.length ? '\n' + r.bound.map(b => `${b.from} → 商品 ${b.item_id}`).join('\n') : ''));
}); });
$('batch-convert').addEventListener('click', () => { closeHeaderMenus(); return run(async () => {
  const r = await globalWrite('batch_convert_pngs');
  const msg = `整批 PNG 转白底 JPG 完成：${formatConvertSummary(r)}` + (r.errors && r.errors.length ? '\n' + r.errors.join('\n') : '');
  message(msg, !!(r.errors && r.errors.length));
}); });
$('sync-live-skus').addEventListener('click',() => { closeHeaderMenus(); return run(async () => {
  message('正在从后台只读同步已绑商品的 SKU 名称（按安全节奏逐款读取，不会修改线上商品）…');
  const r = await globalWrite('sync_live_skus');
  if (r.already_complete) { message(`全部 ${r.total_bound} 个已绑款均已有 SKU 颜色（已跳过）。`); return; }
  const detail = (r.synced || []).map(x => `${x.item_id}（${(x.colors || []).length}色）`).join('、');
  const parts = [`后台只读同步完成：本次获取 ${r.synced_count} 款，跳过已有颜色 ${r.skipped_count} 款` + (detail ? `：${detail}` : '')];
  if (r.warnings && r.warnings.length) parts.push('提示：' + r.warnings.join('；'));
  if (r.stopped_error) parts.push('中途停止：' + r.stopped_error + '（此前已获取的颜色已保留）');
  message(parts.join('\n'), !!(r.stopped_error || (r.warnings && r.warnings.length)));
}); });
$('catalog-sync').addEventListener('click',() => { closeHeaderMenus(); return run(async () => { const r = await globalWrite('catalog_sync'); message(`本店索引已同步 ${r.imported} 个宝贝。\n${(r.warnings || []).join('\n')}`); }); });
if ($('nav-console')) $('nav-console').addEventListener('click', () => {
  if (!studioConsole) return;
  if (queue.length || syncingTasks || globalBusy) {
    message('请等待整理操作、保存和同步完成后返回主控台。', true);
    return;
  }
  window.location.assign(studioConsole);
});
$('sync-ready').addEventListener('click', () => { closeHeaderMenus(); return run(() => syncTasks(true)); });
$('sync-tasks').addEventListener('click',() => { closeHeaderMenus(); return run(syncTasks); });
$('clear-conflict').addEventListener('click',() => run(async () => { if (confirm('确认已逐项核对冲突路径、正式素材与原图备份？解除锁定不会自动修复磁盘文件。')) { await globalWrite('clear_conflict'); errorVisible = false; message('已解除冲突锁定，请重新检查素材。'); } }));
$('catalog-file').addEventListener('change',() => { closeHeaderMenus(); return run(async () => { const file = $('catalog-file').files[0]; if (!file) return; if (file.size > 16 * 1024 * 1024) throw new Error('商品表不能超过 16MB'); const content = await readBase64(file); const r = await globalWrite('catalog_import',{filename:file.name,content_base64:content}); message(`已导入 ${r.imported} 条商品索引，可点顶栏「一键智能整理」自动匹配绑 ID。\n${(r.warnings || []).join('\n')}`); $('catalog-file').value = ''; }); });
function protectWrite(event) {
  event.preventDefault();
  event.returnValue = '';
}
function updateUnloadGuard() {
  if (queue.length || syncingTasks || globalBusy) window.addEventListener('beforeunload', protectWrite);
  else window.removeEventListener('beforeunload', protectWrite);
}
window.addEventListener('dragend', () => { draggingModule = ''; });
window.addEventListener('dragover',event => { if (isExternal(event)) { event.preventDefault(); event.dataTransfer.dropEffect = 'none'; } });
window.addEventListener('drop',event => { draggingModule = ''; if (isExternal(event)) { event.preventDefault(); message('请将图片拖入具体模块槽位、卡片或追加区（主图视频与只读色槽不支持拖入）。',true); } });
window.addEventListener('hashchange', () => {
  if (!state) return;
  const focus = consumeUrlFocus();
  const focused = resolveFocusTarget(state, focus);
  if (!focused) return;
  if (focused.missing || focused.conflict) {
    selectItem(null);
  } else if (focused.row && current?.folder_name !== focused.row.folder_name) {
    selectItem(focused.row);
  }
  showFocusedItem(focused);
});
run(refresh);
