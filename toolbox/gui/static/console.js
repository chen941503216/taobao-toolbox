'use strict';

const $ = id => document.getElementById(id);
const API = '/api/console/';
const FILTERS = ['all', 'unfinished', 'attention', 'failed'];
const RUN_SCOPES = ['all', 'unfinished', 'failed', 'selected'];
const SHORT = ['3:4', '1:1', '长图', '视频', '详情', 'SKU', '尺码'];
const CAPABILITIES = {verified: '已实店验证', authorized: '可运行 · 未实店验证', dry: '仅可演练', unavailable: '未接入'};
const FIELD_IDS = {name: 'plan-name', run_mode: 'run-mode', no_entry: 'no-entry', smart_discount: 'smart-discount'};
const ADVANCED = {
  gap_min: '链接最小间隔（秒）', gap_max: '链接最大间隔（秒）',
  batch_gap_min: '批次最小间隔（秒）', batch_gap_max: '批次最大间隔（秒）',
  items_per_batch: '每批数量', daily_limit: '每日上限',
  stop_after_consecutive_failures: '连续失败多少次后停止本批（需重新检查再开跑）', max_attempts: '最多尝试次数',
  backoff_seconds: '重试等待（秒，逗号分隔）',
};
let state, receipt, cursor = 0, taskFilter = 'all', rootDirty = false;
let draftRevision = 0, validationTimer, pendingIds = [], reviewing = false;
let currentDecision = null, decisionSent = false, tick = 0, loading = false;
let runRequest = false, awaitingRun = false, checkRequest = false, dialogVersion = 0;
let appliedSeq = 0, refreshVersion = 0;
const selected = new Set();

function node(tag, text, classes) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = String(text);
  if (classes) element.className = classes;
  return element;
}

function append(parent, ...children) {
  children.forEach(child => parent.appendChild(child));
  return parent;
}

function put(id, text) { $(id).textContent = String(text ?? ''); }
function visible(id, show) { $(id).hidden = !show; }
function checked(id) { return $(id).checked; }
function value(id) { return $(id).value; }
function disabled(id, off) { $(id).disabled = Boolean(off); }

function webMessage(text) {
  return String(text ?? '').replaceAll('重新预检', '重新检查素材').replaceAll('预检页', '第②步')
    .replaceAll('预检结果', '素材检查结果').replaceAll('预检', '检查素材')
    .replaceAll('回读', '保存后复查').replaceAll('熔断', '停止本批').replaceAll('停批', '停止本批')
    .replaceAll('缺入口策略', '页面上找不到这个功能时').replaceAll('review_identity', '审核稿版本')
    .replaceAll('source_run_id', '来源批次');
}

function notice(text, isError = false) {
  put('notice', text);
  visible('notice', Boolean(text));
  $('notice').classList.toggle('problem', isError);
}

function dialogError(text) {
  put('dialog-error', text);
  visible('dialog-error', Boolean(text));
}

function showError(error) {
  if ($('dialog').open && !$('decision-dialog').open) dialogError(webMessage(error.message));
  else notice(webMessage(error.message), true);
}

async function perform(action) {
  try { return await action(); }
  catch (error) { showError(error); }
}

function listen(id, event, action) {
  $(id).addEventListener(event, e => perform(() => action(e)));
}

function button(text, action, classes) {
  const element = node('button', text, classes);
  element.type = 'button';
  element.addEventListener('click', () => perform(async () => {
    element.disabled = true;
    try { await action(); }
    finally { element.disabled = false; }
  }));
  return element;
}

function options(element, rows, preferred) {
  const chosen = preferred ?? element.value;
  element.replaceChildren(...rows.map(([key, label]) => {
    const option = node('option', label);
    option.value = key;
    return option;
  }));
  if (rows.some(([key]) => key === chosen)) element.value = chosen;
}

function labelled(label, input) { return append(node('label', label, 'dialog-field'), input); }

function control(id, initial = '', type = 'text') {
  const input = node('input');
  input.type = type;
  input.id = id;
  input.value = initial ?? '';
  return input;
}

function toggleActive(id, active) {
  $(id).classList.toggle('active', active);
  $(id).setAttribute('aria-pressed', String(active));
}

function safeReportLink(text, url) {
  if (!/^\/console\/runs\/[A-Za-z0-9_-]+\/(?:visual_report\.html(?:#item-[0-9]+)?|report\.xlsx)$/.test(url || '')) return null;
  const link = node('a', text, 'button-link');
  link.href = url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  return link;
}

async function get(path) {
  const result = await fetch(API + path, {credentials: 'same-origin', cache: 'no-store'});
  const body = await result.json();
  if (!result.ok) throw new Error(body.error || '无法读取主控台状态');
  return body;
}

let pendingWrites = 0;
function protectWrite(event) {
  event.preventDefault();
  event.returnValue = '';
}

async function send(action, payload = {}) {
  const protectedWrite = ['save_review', 'invalidate_review', 'start', 'resolve', 'reset'].includes(action) ||
    (action === 'note' && Boolean(payload.source_run_id));
  if (protectedWrite && ++pendingWrites === 1) window.addEventListener('beforeunload', protectWrite);
  try { return await post(action, payload); }
  finally {
    if (protectedWrite && --pendingWrites === 0) window.removeEventListener('beforeunload', protectWrite);
  }
}

async function post(action, payload = {}) {
  if (!state) throw new Error('主控台正在连接本地后台，请稍候。');
  const result = await fetch(API + action, {
    method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-Console-Token': state.csrf_token},
    body: JSON.stringify({space_key: state.space_key, ...payload}),
  });
  const body = await result.json();
  if (!result.ok) throw new Error(body.error || '本地操作失败');
  return body;
}

function changeStep(step) {
  if (step === 3 && !canStart() && !busy() && !state?.last_run_result && !state?.latest_attention) return;
  for (let index = 1; index <= 3; index++) {
    toggleActive('step-' + index, index === step);
    visible('panel-' + index, index === step);
  }
}

function currentRoot() { return value('material-root').trim(); }
function isReal() { return state?.mode_info.driver === 'real'; }
function busy() { return Boolean(state?.running || runRequest || awaitingRun); }
function canStart() {
  return Boolean(receipt && receipt.summary.runnable && checked('precheck-seen') &&
    (value('run-mode') !== 'auto' || checked('confirm-auto')) && !busy() && !reviewing && !rootDirty);
}

function syncControls() {
  const offline = !state;
  const running = busy();
  const receiptReady = canStart();
  for (const id of ['pick-root', 'material-root', 'task-add', 'task-import-path', 'task-upload', 'catalog-upload',
                   'shop-select', 'shop-create', 'shop-rename', 'plan-save', 'plan-load', 'presets']) {
    disabled(id, offline || running);
  }
  disabled('mode-fake', offline || running || !isReal());
  disabled('mode-real', offline || running || isReal());
  disabled('scan', offline || running || rootDirty || !currentRoot());
  disabled('open-organizer', offline || running || rootDirty || !currentRoot());
  disabled('empty-scan', offline || running || rootDirty || !currentRoot());
  disabled('empty-organize', offline || running || rootDirty || !currentRoot());
  disabled('task-delete', offline || running || !selected.size);
  disabled('pending-review-open', offline || running);
  disabled('precheck', offline || running || checkRequest || rootDirty || reviewing);
  disabled('start', !receiptReady);
  disabled('step-3', !receiptReady && !running && !state?.last_run_result && !state?.latest_attention);
  disabled('pause', !state?.running || state.paused);
  disabled('resume', !state?.running || !state.paused);
  disabled('stop', !state?.running);
  put('scope-selected-label', '仅已勾选 ' + selected.size + ' 项');
  put('selection-summary', '已勾选 ' + selected.size + ' 项');
  put('step-plan-summary', receipt ? '已检查 · 可运行 ' + receipt.summary.runnable + ' 项' : '检查素材和运行范围');
}

function filteredTasks() {
  const keyword = value('search').trim().toLocaleLowerCase();
  return (state?.tasks || []).filter(row => (taskFilter === 'all' || row[taskFilter]) &&
    [row.item_id, row.note, row.material_dir].some(field => String(field ?? '').toLocaleLowerCase().includes(keyword)));
}

function selectTask(item, enabled) {
  if (enabled) selected.add(item);
  else selected.delete(item);
  if (checked('scope-selected')) invalidate();
  syncControls();
  updateSelectAll();
}

function updateSelectAll(rows = filteredTasks()) {
  const count = rows.filter(row => selected.has(row.item_id)).length;
  $('select-all').checked = rows.length > 0 && count === rows.length;
  $('select-all').indeterminate = count > 0 && count < rows.length;
  disabled('select-all', !rows.length);
}

function dots(row) {
  const box = node('div', undefined, 'dots-cell');
  state.module_order.forEach((key, index) => {
    const status = row.statuses[key];
    const colour = {done: 'ready', attention: 'warn', failed: 'invalid', invalid: 'invalid'}[status] || 'empty';
    const element = append(node('span', undefined, 'dot-col'), node('i', undefined, 'dot ' + colour), node('span', SHORT[index]));
    element.title = state.module_labels[key] + ' · ' + row.values[index + 2];
    box.appendChild(element);
  });
  return box;
}

function renderTasks() {
  const rows = filteredTasks();
  visible('task-empty', !rows.length);
  const found = !rootDirty && !state.tasks.length && state.ready_folder_count > 0;
  visible('empty-actions', found);
  put('empty-text', found ? '发现 ' + state.ready_folder_count + ' 个符合「宝贝ID」或「宝贝ID_备注」命名规则的目录' :
    state.tasks.length ? '没有符合当前筛选条件的任务。' : '暂无任务。选择素材根目录后，可打开整理台整理或读取已有款。');
  $('tasks').replaceChildren(...rows.map(row => {
    const mark = control('select-' + row.item_id, '', 'checkbox');
    mark.checked = selected.has(row.item_id);
    mark.setAttribute('aria-label', '勾选 ' + row.item_id);
    mark.addEventListener('change', () => selectTask(row.item_id, mark.checked));
    const organize = button('整理', () => openOrganizer(row));
    const review = button('尺码审核', () => openReview([row.item_id]));
    organize.disabled = review.disabled = busy();
    const note = node('div', row.note || '—', 'muted');
    const resultClass = ['done', 'attention', 'failed'].includes(row.tag) ? 'status-pill ' + row.tag : 'muted';
    return append(node('tr'),
      append(node('td'), mark),
      append(node('td'), node('strong', row.item_id, 'item-id'), note),
      append(node('td'), dots(row)),
      append(node('td'), node('span', webMessage(row.values.at(-1)), resultClass)),
      append(node('td'), append(node('div', undefined, 'actions'), organize, review,
        button('详情', () => taskDetail(row.item_id)), button('备注', () => editNote(row)))));
  }));
  updateSelectAll(rows);
}

function renderHeader(resetRoot) {
  if (!state) return;
  const info = state.mode_info;
  document.title = info.identity.title;
  put('version', 'Studio v2 · ' + state.version);
  put('task-identity', info.identity.tasks);
  put('attention-count', state.attention_rows.length);
  put('step-task-summary', state.tasks.length + ' 个任务 · ' + state.attention_rows.length + ' 项待人工');
  visible('real-shop', isReal());
  visible('simulation', !isReal());
  visible('scenario-area', !isReal());
  put('dry-option', isReal() ? '演练（会预传素材、可能留草稿，不提交商品）' : '演练（不提交）');
  put('start', isReal() ? '确认并开始（先只读自检）' : '确认并开始');
  put('simulation', info.identity.banner);
  toggleActive('mode-fake', !isReal());
  toggleActive('mode-real', isReal());
  const binding = info.shop?.bound_shop_name || '首次自检后绑定店铺';
  const confirmed = info.shop_name ? '只读自检已确认：' + info.shop_name : '本次尚未通过启动自检';
  put('shop-binding', '· ' + binding + ' · ' + confirmed);
  options($('shop-select'), info.shops.map(shop => [shop.shop_id, shop.display_name]), info.active_shop_id);
  if (!rootDirty || resetRoot) {
    $('material-root').value = state.settings.material_root || '';
    rootDirty = false;
  }
  options($('presets'), [['', '快捷方案'], ...state.preset_names.map(name => [name, name])]);
  options($('plans'), [['', '已保存方案'], ...state.plans.map(name => [name, name])]);
}

function capabilityBadge(key) {
  const status = state.capabilities.modules[key] || 'unavailable';
  const badge = node('small', CAPABILITIES[status], 'capability ' + status);
  if (status === 'authorized') {
    badge.title = '已允许提交，但尚无真实保存与回读证据，建议先逐品确认小批试跑';
  }
  return badge;
}

function renderPlan(form) {
  for (const [key, id] of Object.entries(FIELD_IDS)) $(id).value = form[key] ?? '';
  for (const key of Object.keys(ADVANCED)) $('adv-' + key).value = form[key] ?? '';
  $('module-grid').replaceChildren(...state.module_order.map(key => {
    const status = state.capabilities.modules[key] || 'unavailable';
    const label = node('label', undefined, 'module-card');
    const input = control('module-' + key, '', 'checkbox');
    input.checked = Boolean(form.modules[key]);
    input.disabled = isReal() && status === 'unavailable';
    input.addEventListener('change', planChanged);
    return append(label, input, node('strong', state.module_labels[key]),
      capabilityBadge(key));
  }));
  $('confirm-auto').checked = false;
  updatePlanHints();
}

function readForm() {
  const form = {modules: {}};
  for (const [key, id] of Object.entries(FIELD_IDS)) form[key] = value(id);
  for (const key of Object.keys(ADVANCED)) form[key] = value('adv-' + key);
  for (const key of state.module_order) form.modules[key] = checked('module-' + key);
  return form;
}

function updatePlanHints() {
  visible('auto-label', value('run-mode') === 'auto');
  visible('discount-warning', value('smart-discount') === 'enable');
}

function planChanged() {
  $('confirm-auto').checked = false;
  invalidate();
  updatePlanHints();
  clearTimeout(validationTimer);
  const revision = draftRevision;
  validationTimer = setTimeout(() => perform(async () => {
    const result = await send('validate_plan', {form: readForm()});
    if (revision !== draftRevision) return;
    const warnings = Object.entries(result.warnings || {}).map(([field, text]) => ADVANCED[field] + ' · ' + text);
    put('plan-errors', [...(result.errors || []), ...warnings].join('\n'));
  }), 220);
}

function invalidate() {
  receipt = null;
  if (state) state.precheck_token = null;
  draftRevision++;
  $('precheck-seen').checked = false;
  $('confirm-auto').checked = false;
  renderPrecheck();
  syncControls();
}

function duration(seconds) {
  const value = Math.ceil(seconds);
  if (value < 60) return value + ' 秒';
  return Math.floor(value / 60) + ' 分 ' + (value % 60) + ' 秒';
}

function renderStartCard() {
  // Badges describe real-store evidence in both modes; the simulation banner names the active driver.
  const info = state.mode_info;
  const mode = {confirm: '逐品确认（推荐）', dry: isReal() ? '演练（会预传素材、可能留草稿，不提交商品）' : '演练（不提交）', auto: '自动（无人值守提交）'};
  const summary = receipt.summary;
  $('start-context').replaceChildren(
    node('p', (isReal() ? '真实店铺' : '模拟练习') + ' · ' + (info.shop?.display_name || info.active_shop_id) +
      ' · ' + (info.shop?.bound_shop_name || '首次自检后绑定')),
    node('p', '可运行 ' + summary.runnable + ' · 会跳过 ' + summary.skipped + ' · 不合格 ' + summary.invalid),
    node('p', mode[value('run-mode')] + ' · 店铺智能优惠：' + (value('smart-discount') === 'enable' ? '开启智能优惠' : '放弃机会')));
  $('start-modules').replaceChildren(...state.module_order.filter(key => checked('module-' + key)).map(key =>
    append(node('span', state.module_labels[key] + ' '), capabilityBadge(key))));
  const e = receipt.estimate;
  if (!e) { put('estimate-text', '暂无耗时估算'); return; }
  const basis = e.estimated ? '按启用模块数估算' : '按同类历史 ' + e.sample_count + ' 项的处理时长中位数';
  put('estimate-text', (isReal() ? '' : '模拟模式极速运行，以下为按当前节奏换算的真实参考耗时。') +
    '预计耗时 ' + e.seconds.map(duration).join(' 至 ') + '（' + basis + '，每品 ' + e.per_item_range.join('–') + ' 秒）。' +
    (e.truncated ? '达到每日上限（' + e.daily_limit + '）后停止本批。' : ''));
}

function renderPrecheck() {
  visible('start-card', Boolean(receipt));
  if (receipt) renderStartCard();
  visible('precheck-seen-label', Boolean(receipt));
  const blocked = Boolean(receipt && !receipt.summary.runnable);
  visible('precheck-blocked', blocked);
  put('precheck-blocked', blocked ? (receipt.summary.total
    ? '本次没有可运行链接（已全部完成或存在不合格项），请查看素材检查结果。'
    : '所选范围没有任务。') : '');
  $('precheck-summary').replaceChildren();
  $('precheck-groups').replaceChildren();
  if (!receipt) {
    put('precheck-summary', rootDirty ? '请先保存素材根目录，再检查素材。' : '尚无适用于当前方案和范围的检查结果。');
    return;
  }
  const labels = {runnable: '可以跑', skipped: '会跳过', invalid: '不合格'};
  for (const [key, label] of Object.entries(labels)) {
    $('precheck-summary').appendChild(node('span', label + ' ' + receipt.summary[key] + ' 项', 'metric-chip ' + key));
  }
  const filter = value('precheck-filter');
  const groups = receipt.groups.filter(group => filter === 'all' || filter === group.status);
  $('precheck-groups').replaceChildren(...groups.map(group => {
    const detail = node('details');
    detail.open = group.open;
    const task = state.tasks.find(row => row.item_id === group.item_id);
    const modules = node('ul');
    for (const child of group.children) {
      const row = node('li', webMessage(child.text + ' · ' + child.values.slice(1).filter(Boolean).join(' · ')));
      if (task && child.tag !== 'done') {
        row.appendChild(button(child.module === 'size_chart' ? '尺码审核' : '整理', () =>
          child.module === 'size_chart' ? openReview([task.item_id]) : openOrganizer(task, child.module)));
      }
      modules.appendChild(row);
    }
    return append(detail, node('summary', webMessage([group.item_id, ...group.values].filter(Boolean).join(' · '))), modules);
  }));
}

function renderPending() {
  visible('pending-review', pendingIds.length > 0);
  const task = state?.tasks.find(row => row.item_id === pendingIds[0]);
  const folder = task?.material_dir.replaceAll('\\', '/').replace(/\/$/, '') || '';
  const root = currentRoot().replaceAll('\\', '/').replace(/\/$/, '');
  const separate = folder && folder.substring(0, folder.lastIndexOf('/')) !== root;
  put('pending-review-text', pendingIds.length + ' 项尺码表待审核。' +
    (separate ? '将切到该款所在上级目录，定位到对应尺码表。' : '去整理台逐格核对后保存。'));
  put('pending-review-open', '去整理台审核（' + pendingIds.length + '）');
  syncControls();
}

async function refreshPending() {
  const space = state.space_key.join('|');
  const result = await send('pending_reviews');
  if (state.space_key.join('|') !== space || result.space_key.join('|') !== space) return;
  pendingIds = result.item_ids;
  renderPending();
}

function runEtaText(runtime) {
  if (runtime.paused) return '已暂停，继续后重新计算预计完成时间';
  if (runtime.active_selfcheck_confirmation || runtime.active_item_confirmation) {
    return '等待人工确认，确认后重新计算预计完成时间';
  }
  const {remaining_seconds: remaining, eta_range_ms: eta, overrun} = runtime.progress;
  if (!remaining) return '预计剩余 / 预计完成时间（本机时间）将在开始后显示';
  if (!runtime.running) return '本批已结束';
  const now = Date.now();
  if (overrun || (eta && eta[1] <= now)) return '当前链接处理中，用时已超过初始估算，请耐心等待';
  let completion = '开始处理链接后显示预计完成时间（本机时间）';
  if (remaining[1] === 0) return completion;
  const upperOnly = remaining[0] === 0 || (eta && eta[0] <= now);
  const durationText = upperOnly ? duration(remaining[1]) + '以内' : remaining.map(duration).join(' 至 ');
  if (eta) {
    const localTime = ms => new Date(ms).toLocaleTimeString();
    completion = '预计完成时间（本机时间）' + (upperOnly ? localTime(eta[1]) + ' 前' : eta.map(localTime).join(' 至 '));
  }
  return (isReal() ? '' : '按真实节奏换算 · ') + '预计剩余 ' + durationText + ' · ' + completion;
}

function applyRuntime(runtime) {
  if (runtime.cursor < appliedSeq ||
      (runtime.runtime_space_key && runtime.runtime_space_key.join('|') !== state.space_key.join('|'))) return;
  appliedSeq = runtime.cursor;
  const wasRunning = state.running;
  Object.assign(state, runtime);
  if (awaitingRun && (runtime.running || runtime.last_run_result || runtime.latest_attention)) awaitingRun = false;
  if (!wasRunning && state.running) {
    rootDirty = false;
    invalidate();
    changeStep(3);
  }
  put('run-status', webMessage(runtime.status_text));
  put('step-run-summary', runtime.running ? (runtime.paused ? '已暂停' : '正在运行') : runtime.stopped ? '本批已停止' : runtime.last_run_result ? '本批已结束' : '等待开始');
  const progress = runtime.progress;
  $('run-progress').max = Math.max(1, progress.total);
  $('run-progress').value = runtime.last_run_result && !runtime.stopped ? progress.total : progress.processed;
  put('progress-count', progress.total ? progress.processed + ' / ' + progress.total : '');
  put('progress-label', [progress.item_id, progress.module].filter(Boolean).join(' · ') || webMessage(runtime.status_text));
  put('run-eta', runEtaText(runtime));
  const wait = runtime.wait_state;
  visible('wait-area', wait.active);
  put('wait-label', wait.action_label + (wait.remaining_seconds == null ? '' : ' · ' + Math.ceil(wait.remaining_seconds) + ' 秒'));
  $('wait-progress').max = Math.max(1, wait.total_seconds || 1);
  $('wait-progress').value = wait.remaining_seconds || 0;
  visible('batch-alert', Boolean(runtime.attention_message));
  put('batch-alert-text', webMessage(runtime.attention_message));
  const batchAttention = state.attention_rows.some(row => row.item_id === runtime.latest_attention?.item_id ||
    (row.source_run_id === runtime.progress.run_id && (row.unresolved || row.stage_unknown)));
  visible('batch-attention', Boolean(runtime.attention_message) && batchAttention);
  const reportError = runtime.last_run_result?.report_error;
  visible('report-warning', Boolean(reportError));
  put('report-warning', reportError ? '报告提示：' + reportError : '');
  renderResult();
  syncControls();
  renderDecision();
}

function renderResult() {
  const result = state.last_run_result;
  visible('result-banner', Boolean(result));
  if (!result) return;
  $('result-banner').classList.toggle('warning', state.stopped);
  put('result-text', webMessage(result.text));
  const run = state.runs.find(row => row.run_id === result.run_id);
  if ($('result-actions').dataset.run === (run?.visual_url || '') + (run?.xlsx_url || '') + (result.run_id || '')) return;
  $('result-actions').dataset.run = (run?.visual_url || '') + (run?.xlsx_url || '') + (result.run_id || '');
  $('result-actions').replaceChildren();
  const visual = safeReportLink('查看本次画报', run?.visual_url);
  if (visual) $('result-actions').appendChild(visual);
  if (result.run_id) $('result-actions').appendChild(button('导出 Excel', () => exportReport(result.run_id, run?.xlsx_url)));
}

function applyState(next) {
  const first = !state;
  const spaceChanged = first || next.space_key.join('|') !== state.space_key.join('|');
  const capabilitiesChanged = !first && JSON.stringify(state.capabilities) !== JSON.stringify(next.capabilities);
  const nextRuntime = Object.fromEntries(['running', 'paused', 'stopped', 'wait_state',
    'active_selfcheck_confirmation', 'active_item_confirmation', 'latest_attention',
    'attention_message', 'last_run_result', 'status_text', 'batch', 'progress', 'cursor', 'runtime_space_key'].map(key => [key, next[key]]));
  if (first) state = {...next, running: false};
  else {
    for (const [key, value] of Object.entries(next)) if (!(key in nextRuntime)) state[key] = value;
  }
  if (spaceChanged) {
    selected.clear();
    pendingIds = [];
    taskFilter = 'all';
    for (const filter of FILTERS) toggleActive('filter-' + filter, filter === 'all');
    rootDirty = false;
    invalidate();
    for (const scope of RUN_SCOPES) $('scope-' + scope).checked = scope === 'unfinished';
    if (next.running && next.batch) {
      for (const scope of RUN_SCOPES) $('scope-' + scope).checked = scope === next.batch.scope;
      for (const id of next.batch.selected_ids) selected.add(id);
    }
    renderPlan(next.running && next.batch?.form ? next.batch.form : state.plan_form);
    if (!first) {
      closeDialog();
      $('log-list').replaceChildren();
    }
  } else {
    if (capabilitiesChanged) {
      const form = readForm();
      invalidate();
      renderPlan(form);
    }
    const ids = new Set(state.tasks.map(row => row.item_id));
    for (const id of selected) if (!ids.has(id)) selected.delete(id);
    if (receipt && receipt.token !== state.precheck_token) invalidate();
  }
  renderHeader(spaceChanged);
  applyRuntime(nextRuntime);
  renderTasks();
  renderPending();
  if (first) {
    const sync = /^#synced=(\d+)&pending=(\d+)$/.exec(location.hash);
    if (sync) {
      changeStep(2);
      notice('已同步 ' + sync[1] + ' 个任务。待审尺码表 ' + sync[2] + ' 个。');
      window.history.replaceState(null, '', '/console');
    }
  }
  if (spaceChanged || first) perform(refreshPending);
}

async function refresh() {
  const id = ++refreshVersion;
  const next = await get('state');
  if (id === refreshVersion) applyState(next);
}

async function poll() {
  if (loading) return;
  loading = true;
  try {
    if (!state) await refresh();
    const result = await get('events?since=' + cursor + '&limit=300');
    let refreshNeeded = false;
    let pendingNeeded = false;
    for (const event of result.events) {
      if (event.type === 'run_accepted' || event.type === 'mode_changed' || event.type === 'shops_changed') $('log-list').replaceChildren();
      if (event.type === 'organizer_synced' || event.type === 'organizer_mutated') {
        pendingNeeded = true;
      }
      for (const line of event.text || []) $('log-list').appendChild(node('div', webMessage(line)));
      refreshNeeded ||= event.refresh;
    }
    while ($('log-list').childNodes.length > 500) $('log-list').firstChild.remove();
    if (result.events.length) $('log-list').scrollTop = $('log-list').scrollHeight;
    cursor = result.cursor;
    if (refreshNeeded || ++tick % 8 === 0) await refresh();
    else applyRuntime(await get('state?runtime=1'));
    if (pendingNeeded) perform(refreshPending);
  } catch (error) {
    notice(webMessage(error.message), true);
  } finally {
    loading = false;
  }
}

function closeDialog() {
  if ($('dialog').open) $('dialog').close();
  dialogVersion++;
  reviewing = false;
  syncControls();
}

function popup(title, body, actions = []) {
  put('dialog-title', title);
  $('dialog-body').replaceChildren(...body);
  $('dialog-actions').replaceChildren(...actions);
  dialogError('');
  if (!$('dialog').open) $('dialog').showModal();
  return ++dialogVersion;
}

function renderDecision() {
  const selfcheck = state.active_selfcheck_confirmation;
  const pending = selfcheck || state.active_item_confirmation;
  if (pending?.request_id === currentDecision?.pending.request_id) return;
  if (!pending) {
    if ($('decision-dialog').open) $('decision-dialog').close();
    visible('decision-stop', false);
    currentDecision = null;
    return;
  }
  currentDecision = {pending, selfcheck: Boolean(selfcheck)};
  decisionSent = false;
  put('decision-title', selfcheck ? '真实模式 · 确认店铺及只读自检' :
    (isReal() ? '逐品确认 · 真实店铺' : '逐品确认 · 模拟练习'));
  const evidence = pending.evidence || {};
  const skipped = (evidence.modules || []).filter(row => row.entry === false).map(row => state.module_labels[row.module]);
  const highlights = [];
  if (selfcheck && evidence.shop && !evidence.shop.bound_shop_name)
    highlights.push('首次绑定店铺提醒：确认后将本空间绑定到「' + evidence.shop_name + '」。');
  if (selfcheck && skipped.length) highlights.push('自检发现以下模块没有入口，将跳过：' + skipped.join('、'));
  put('selfcheck-highlights', highlights.join('\n'));
  visible('selfcheck-highlights', Boolean(highlights.length));
  put('decision-text', webMessage(pending.text));
  put('decision-chart', pending.chart_preview || '');
  visible('decision-chart', Boolean(pending.chart_preview));
  put('decision-error', webMessage(pending.chart_error));
  visible('decision-error', Boolean(pending.chart_error));
  put('decision-reject', selfcheck ? '取消，不运行' : '跳过本链接');
  put('decision-accept', selfcheck ? '确认店铺，开始本批运行' : '确认提交');
  disabled('decision-accept', Boolean(pending.chart_error));
  disabled('decision-reject', false);
  visible('decision-stop', !selfcheck);
  disabled('decision-stop', false);
  if (!$('decision-dialog').open) $('decision-dialog').showModal();
}

async function answerDecision(decision) {
  if (!currentDecision || decisionSent) return;
  const {pending, selfcheck} = currentDecision;
  if (decision === 'submit' && pending.chart_error) return;
  decisionSent = true;
  disabled('decision-accept', true);
  disabled('decision-reject', true);
  disabled('decision-stop', true);
  try {
    if (selfcheck) await send('selfcheck_confirm', {request_id: pending.request_id, confirmed: decision === 'submit'});
    else if (decision === 'stop') await send('stop');
    else await send('confirm', {request_id: pending.request_id, decision});
    applyRuntime(await get('state?runtime=1'));
  } catch (error) {
    if (currentDecision?.pending.request_id !== pending.request_id) return;
    decisionSent = false;
    put('decision-error', webMessage(error.message));
    visible('decision-error', true);
    disabled('decision-accept', Boolean(pending.chart_error));
    disabled('decision-reject', false);
    disabled('decision-stop', false);
  }
}

async function changeMode(driver) {
  const change = async () => {
    await send('mode_switch', {driver, confirmed: driver === 'real'});
    closeDialog();
    await refresh();
    changeStep(1);
  };
  if (driver === 'real') {
    popup('切换至真实店铺', [
      node('p', '真实模式会操作千牛后台，并可能修改店铺中正在出售的链接。'),
      node('p', '开跑前仍会只读自检并请你确认店铺。演练也可能预传图片和留下平台草稿。', 'warning-text'),
    ], [button('取消', closeDialog), button('确认切换至真实店铺', change, 'danger')]);
  } else await change();
}

function shopDialog(kind) {
  const rename = kind === 'shop_rename';
  const name = control('shop-display-name', rename ? state.mode_info.shop.display_name : '');
  popup(rename ? '重命名店铺空间' : '新建店铺空间', [labelled('空间名称', name)],
    [button('保存', async () => {
      const payload = {display_name: name.value.trim()};
      if (rename) payload.shop_id = state.mode_info.active_shop_id;
      await send(kind, payload);
      closeDialog();
      await refresh();
    }, 'primary')]);
}

async function pick(kind, purpose) {
  const space = state.space_key.join('|');
  const result = await send('pick_path', {kind, purpose});
  if (space !== state.space_key.join('|')) return '';
  if (!result.supported) notice(result.error);
  return result.path || '';
}

function rootChanged() {
  rootDirty = currentRoot() !== (state?.settings.material_root || '');
  invalidate();
  renderTasks();
}

let savingRoot = false;
async function applyRoot() {
  if (!rootDirty || savingRoot || busy() || !currentRoot()) return;
  const space = state.space_key.join('|');
  savingRoot = true;
  try {
    const path = currentRoot();
    const saved = await send('settings_save', {settings: {material_root: path}});
    if (space !== state.space_key.join('|')) return;
    state.settings.material_root = saved.material_root;
    state.ready_folder_count = saved.ready_folder_count;
    if (currentRoot() === path) {
      $('material-root').value = saved.material_root;
      rootDirty = false;
      notice('素材根目录已保存。');
    }
    renderTasks();
    syncControls();
  } finally { savingRoot = false; }
  if (rootDirty && space === state.space_key.join('|') && document.activeElement !== $('material-root')) await applyRoot();
}

function taskForm(action, title, row) {
  const id = control('task-id', row?.item_id || '');
  const folder = control('task-folder', '');
  const note = control('task-note', row?.note || '');
  const fields = [labelled('备注', note)];
  if (!row) fields.unshift(labelled('宝贝 ID', id), labelled('素材目录', folder),
    button('选择素材目录', async () => { const path = await pick('directory'); if (path) folder.value = path; }));
  popup(title, fields, [button('保存', async () => {
    const payload = row ? {item_id: row.item_id, text: note.value.trim()} :
      {item_id: id.value.trim(), material_dir: folder.value.trim(), note: note.value.trim()};
    const result = await send(action, payload);
    closeDialog();
    if (!row) invalidate();
    await refresh();
    perform(refreshPending);
    notice(result?.text || '已保存备注');
  }, 'primary')]);
}

function editNote(row) { taskForm('note', '添加备注 · ' + row.item_id, row); }

async function taskDetail(id) {
  const result = await send('task_detail', {item_id: id});
  popup('任务详情 · ' + id, [
    node('p', result.task.material_dir, 'item-id'), node('p', result.task.note || '尚无任务备注'),
    dots(result), node('h3', '历史备注'),
    node('pre', (result.notes || []).map(note => note.text || note.reason || note.note).filter(Boolean).join('\n') || '尚无历史备注'),
    node('h3', '最近事件'), node('pre', result.timeline.join('\n') || '尚无事件'),
  ], [button('重置指定模块…', () => attentionDialog(id, true))]);
}

async function openOrganizer(task, module) {
  const payload = {module};
  if (task) {
    payload.item_id = task.item_id;
    payload.folder = task.material_dir.replaceAll('\\', '/').split('/').filter(Boolean).at(-1);
  } else payload.root = currentRoot();
  const result = await send('open_organizer', payload);
  if (!/^\/(?:#(?:folder|item_id|module)=.*)?$/.test(result.url)) throw new Error('无法打开整理台地址');
  location.assign(result.url);
}

function pathImport() {
  const path = control('import-path');
  popup('从本机路径导入', [labelled('任务表路径（.csv / .xlsx）', path),
    button('选择表格', async () => { const chosen = await pick('open'); if (chosen) path.value = chosen; })],
  [button('导入任务', async () => {
    const result = await send('import_path', {path: path.value.trim()});
    closeDialog();
    invalidate();
    await refresh();
    perform(refreshPending);
    notice(result.text);
  }, 'primary')]);
}

function fileBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener('load', () => resolve(String(reader.result).split(',')[1]));
    reader.addEventListener('error', () => reject(new Error('无法读取所选文件')));
    reader.readAsDataURL(file);
  });
}

async function upload(input, action) {
  const file = input.files[0];
  if (!file) return;
  const space = state.space_key;
  try {
    if (file.size > 16 * 1024 * 1024 || !/\.(csv|xlsx)$/i.test(file.name)) throw new Error('请选择 16MB 以内的 CSV 或 XLSX 表格。');
    const result = await send(action, {filename: file.name, content_base64: await fileBase64(file), space_key: space});
    invalidate();
    await refresh();
    perform(refreshPending);
    notice(result.text || '已导入 ' + result.imported + ' 条商品索引\n' + (result.warnings || []).join('\n'));
  } finally {
    input.value = '';
    const menu = input.closest('details');
    if (menu) menu.open = false;
  }
}

function deleteTasks() {
  const ids = Array.from(selected);
  popup('删除选中的任务', [node('p', '从任务列表移出 ' + ids.length + ' 项。运行历史会保留。')],
    [button('确认删除', async () => {
      const result = await send('delete', {item_ids: ids});
      selected.clear();
      closeDialog();
      invalidate();
      await refresh();
      perform(refreshPending);
      notice('已移出 ' + result.removed + ' 项任务。');
    }, 'danger')]);
}

async function runPrecheck() {
  if (checkRequest || rootDirty) return;
  checkRequest = true;
  invalidate();
  const revision = draftRevision;
  const scope = RUN_SCOPES.find(name => checked('scope-' + name)) || 'unfinished';
  const selectedIds = scope === 'selected' ? Array.from(selected).sort() : [];
  try {
    if (scope === 'selected' && !selectedIds.length) throw new Error('请先勾选至少一个任务。');
    const result = await send('precheck', {form: readForm(), scope, selected_ids: selectedIds});
    if (revision !== draftRevision) return;
    receipt = result;
    state.precheck_token = result.token;
    put('plan-errors', '');
    renderPrecheck();
  } finally {
    checkRequest = false;
    syncControls();
  }
}

async function startRun() {
  if (!canStart()) return;
  const args = {plan: receipt.plan, scope: receipt.scope, selected_ids: receipt.selected_ids,
    precheck_token: receipt.token, confirm_auto: checked('confirm-auto'), scenario: isReal() ? null : value('scenario')};
  runRequest = true;
  syncControls();
  try {
    await send('start', args);
    notice('');
    awaitingRun = true;
    changeStep(3);
    $('confirm-auto').checked = false;
    invalidate();
    await poll();
  } catch (error) {
    invalidate();
    changeStep(2);
    throw error;
  } finally {
    runRequest = false;
    syncControls();
  }
}

function openAttention() {
  const rows = state.attention_rows;
  popup('待人工核查', rows.length ? rows.map(row => append(node('div', undefined, 'listing actions'),
    node('strong', row.item_id, 'item-id'), node('span', webMessage(row.guidance)),
    button('核查', () => attentionDialog(row.item_id)))) : [node('p', '当前没有待人工核查的任务。')]);
}

function attentionDialog(itemId, reset = false) {
  const current = state.attention_rows.find(row => row.item_id === itemId);
  if (!current && !reset) return openAttention();
  const row = current || {expected_modules: [], item_id: itemId};
  const fields = [];
  const actions = [button('返回列表', openAttention)];
  if (row.reason) fields.push(node('pre', webMessage(row.reason)));
  if (row.platform_text) fields.push(node('pre', row.platform_text));
  if (row.source_run_id) fields.push(node('p', '核查批次 · ' + row.source_run_id, 'muted'));
  if (row.pre_submit) {
    fields.unshift(node('h3', '已在浏览器处理好验证 / 登录 / 店铺了吗？'));
    const recheck = button('已处理，按原范围重新检查', () => recheckOriginal(row), 'primary');
    recheck.disabled = busy();
    actions.push(recheck);
  } else {
    const unresolved = Boolean(row.unresolved || row.stage_unknown);
    const canReset = !busy() && !unresolved;
    const reason = node('textarea');
    reason.id = 'attention-reason';
    reason.rows = 2;
    reason.placeholder = '填写亲眼看到的新旧内容、部分保存情况或重置原因';
    fields.push(labelled('核查依据（必填）', reason));
    if (reset && canReset) {
      const inputs = state.module_order.map(key => {
        const check = control('reset-' + key, '', 'checkbox');
        check.checked = row.expected_modules.includes(key);
        fields.push(labelled(state.module_labels[key], check));
        return [key, check];
      });
      const modules = () => inputs.filter(([, check]) => check.checked).map(([key]) => key);
      const save = button('重置所选模块', async () => {
        if (!reason.value.trim() || !modules().length || busy()) return;
        await send('reset', {item_id:itemId, reason:reason.value.trim(), modules:modules()});
        invalidate(); await refresh(); openAttention();
        notice('已将所选模块重置为待办。');
      }, 'danger');
      const update = () => { save.disabled = !reason.value.trim() || !modules().length; };
      inputs.forEach(([, check]) => check.addEventListener('change', update));
      reason.addEventListener('input', update);
      update(); actions.push(save);
    } else if (!reset) {
      fields.unshift(node('h3', '请到千牛打开宝贝 ' + itemId + '，看到的是本次新内容吗？'),
        button('复制 ID', async () => { await navigator.clipboard.writeText(itemId); notice('已复制宝贝 ID'); }));
      const answers = node('div', undefined, 'answers');
      const options = [['saved', '是，已全部保存'], ['not_saved', '不是，仍是旧内容'], ['note', '看不出来 / 部分是新的']];
      const controls = [];
      let posting = false;
      const allowed = key => !posting && !busy() && reason.value.trim() && row.source_run_id &&
        (key !== 'saved' || (row.can_save && !row.stage_unknown));
      const update = () => controls.forEach(([key, el]) => { el.disabled = !allowed(key); });
      for (const [key, label] of options) {
        const answer = node('button', label);
        answer.type = 'button'; answer.id = 'answer-' + key;
        answer.addEventListener('click', () => perform(async () => {
          if (!allowed(key)) return;
          posting = true; update();
          try {
            const basis = reason.value.trim();
            const source = {item_id:itemId, source_run_id:row.source_run_id};
            if (key === 'note') await send('note', {...source, text:basis});
            else await send('resolve', {...source, outcome:key, reason:basis});
            invalidate(); await refresh(); openAttention();
            notice(key === 'note' ? '已追加核查备注，该记录仍待人工。' : '已登记核查结论。');
          } finally { posting = false; update(); }
        }));
        controls.push([key, answer]); answers.appendChild(answer);
      }
      fields.push(answers);
      if (!row.can_save || row.stage_unknown) fields.push(node('p', row.save_blocked_reason ||
        row.guidance || '本次记录缺少可核对的提交证据。', 'warning-text'));
      if (!row.source_run_id) fields.push(node('p', '缺少来源批次，请刷新待人工列表。', 'warning-text'));
      if (busy()) fields.push(node('p', '请等待当前批次结束后再登记。', 'warning-text'));
      reason.addEventListener('input', update); update();
      if (canReset) actions.push(button('仅重置指定模块', () => attentionDialog(itemId, true)));
    } else fields.push(node('p', '请先完成本次提交结果核查，再重置指定模块。', 'warning-text'));
  }
  popup((reset ? '重置模块 · ' : '核查 · ') + itemId, fields, actions);
}

async function recheckOriginal(row) {
  closeDialog(); invalidate(); changeStep(2);
  await refresh();
  const latest = state.attention_rows.find(entry => entry.item_id === row.item_id);
  if (!row.source_run_id || !latest?.pre_submit || latest.source_run_id !== row.source_run_id) {
    throw new Error('来源批次已变化或缺失，请刷新待人工列表后核对。');
  }
  const scope = latest.original_scope;
  const ids = latest.selected_ids;
  if (!RUN_SCOPES.includes(scope) || (scope === 'selected' && (!Array.isArray(ids) || !ids.length ||
      ids.some(id => !state.tasks.some(task => task.item_id === id))))) {
    throw new Error('无法完整恢复来源批次的范围，请重新选择范围后检查素材。');
  }
  for (const key of RUN_SCOPES) $('scope-' + key).checked = scope === key;
  if (scope === 'selected') { selected.clear(); ids.forEach(id => selected.add(id)); }
  renderTasks(); await runPrecheck();
}

async function openReview(ids) {
  const result = await send('review_candidates', {item_ids: ids, include_reviewed: true});
  const candidates = result.candidates || [];
  if (!candidates.length) throw new Error(result.errors?.join('\n') || '所选任务没有可审核的尺码截图。');
  const choices = node('select');
  choices.id = 'review-item';
  options(choices, candidates.map(row => [row.item_id, row.item_id]));
  const fields = [labelled('选择宝贝 ID', choices)];
  if (result.errors?.length) fields.push(node('pre', result.errors.join('\n'), 'warning-text'));
  const identify = () => loadReview(choices.value || candidates[0].item_id, candidates);
  if (candidates.length === 1) await identify();
  else {
    reviewing = true;
    syncControls();
    popup('尺码表审核', fields, [button('识别并审核', identify, 'primary')]);
  }
}

async function loadReview(itemId, candidates, request = {}) {
  reviewing = true;
  syncControls();
  const viewVersion = popup('尺码表审核 · ' + itemId, [node('p', '正在读取审核结果或识别截图…')]);
  try {
    const result = await send('ocr', {item_id: itemId, ...request});
    if (viewVersion !== dialogVersion) return;
    showReview(result, candidates);
  } catch (error) {
    if (viewVersion !== dialogVersion) return;
    const task = state.tasks.find(row => row.item_id === itemId);
    popup('尺码表审核 · ' + itemId, [node('pre', error.message, 'warning-text')],
      [button('重试识别', () => loadReview(itemId, candidates, {force_ocr: true})),
       ...(task ? [button('去整理台选图、框选', () => openOrganizer(task, 'size_chart'))] : [])]);
  }
}

function showReview(draft, candidates) {
  const itemId = draft.item_id;
  const task = state.tasks.find(row => row.item_id === itemId);
  draft.edited ??= false;
  draft.jinCheckbox ??= Boolean(draft.processing?.weight_jin_to_kg);
  const banner = node('p', draft.edited ? '表格有修改，请逐格核对后保存。'
    : draft.approved ? '已通过审核。编辑后请重新核对并保存。' : '逐格核对截图后，再审核通过。红底标记识别可疑项。', 'muted');
  const preview = node('img', undefined, 'review-image');
  preview.alt = '待核对的尺码截图';
  if (/^[A-Za-z0-9+/]+={0,2}$/.test(draft.preview_png || '')) preview.src = 'data:image/png;base64,' + draft.preview_png;
  const grid = node('div', undefined, 'table-wrap');
  const picker = node('select');
  options(picker, candidates.map(row => [row.item_id, row.item_id]), itemId);
  const weight = control('review-weight', '', 'checkbox');
  weight.checked = draft.jinCheckbox;
  const switches = append(node('div', undefined, 'actions'),
    labelled('宝贝 ID', picker), append(node('label'), weight, node('span', '体重斤 ÷ 2 转 kg')));

  function touch() {
    draft.edited = true;
    banner.textContent = '表格有修改，请逐格核对后保存。';
  }

  function redraw() {
    const suspects = new Set((draft.suspicious_cells || []).map(pair => pair.join(':')));
    const table = node('table', undefined, 'review-table');
    const cell = (row, col, list) => {
      const input = control('review-cell-' + row + '-' + col, list[col]);
      input.setAttribute('aria-label', row < 0 ? '第 ' + (col + 1) + ' 列标题' : '第 ' + (row + 1) + ' 行第 ' + (col + 1) + ' 列');
      input.addEventListener('input', () => { list[col] = input.value; touch(); });
      return append(node(row < 0 ? 'th' : 'td', undefined, suspects.has(row + ':' + col) ? 'suspect' : ''), input);
    };
    const header = append(node('tr'), ...draft.headers.map((_, col) => cell(-1, col, draft.headers)));
    const body = draft.rows.map((row, index) => append(node('tr'), ...row.map((_, col) => cell(index, col, row))));
    grid.replaceChildren(append(table, append(node('thead'), header), append(node('tbody'), ...body)));
  }

  function regenerate(request) {
    const go = () => loadReview(itemId, candidates, request);
    if (draft.edited) {
      popup('重新识别尺码表', [node('p', '继续会用截图重新计算，当前未保存的表格编辑将丢失。')],
        [button('保留编辑', () => showReview(draft, candidates)), button('继续重算', go, 'primary')]);
    } else return go();
  }

  picker.addEventListener('change', () => perform(async () => {
    if (!draft.edited || window.confirm('切换宝贝会丢失当前未保存的编辑，确认继续？')) await loadReview(picker.value, candidates);
    else picker.value = itemId;
  }));
  weight.addEventListener('change', () => perform(() => regenerate({
    force_ocr: true, weight_jin_to_kg: weight.checked, crop_box: draft.processing?.crop_box,
  })));
  const tools = append(node('div', undefined, 'actions'),
    button('添加行', () => { draft.rows.push(draft.headers.map(() => '')); touch(); redraw(); }),
    button('删除末行', () => { if (draft.rows.length > 1) { draft.rows.pop(); touch(); redraw(); } }),
    button('添加列', () => { draft.headers.push(''); draft.rows.forEach(row => row.push('')); touch(); redraw(); }),
    button('删除末列', () => {
      if (draft.headers.length > 1) { draft.headers.pop(); draft.rows.forEach(row => row.pop()); touch(); redraw(); }
    }),
    button('重新识别', () => regenerate({
      force_ocr: true, weight_jin_to_kg: weight.checked, crop_box: draft.processing?.crop_box,
    })));
  if (task) tools.appendChild(button('去整理台选图、框选', () => {
    if (!draft.edited || window.confirm('打开整理台会离开当前页面，确认放弃未保存的编辑？')) return openOrganizer(task, 'size_chart');
  }));
  const identity = {item_id: itemId, screenshot_sha256: draft.screenshot_sha256, review_identity: draft.review_identity};
  const actions = [];
  if (draft.approved) actions.push(button('撤销审核', async () => {
    await send('invalidate_review', identity);
    invalidate();
    await refreshPending();
    await loadReview(itemId, candidates);
  }));
  actions.push(button('审核通过并保存', async () => {
    await send('save_review', {...identity, headers: draft.headers, rows: draft.rows, processing: draft.processing});
    closeDialog();
    invalidate();
    await refresh();
    perform(refreshPending);
    notice('已保存 ' + itemId + ' 的尺码审核结果。');
  }, 'primary'));
  redraw();
  popup('尺码表审核 · ' + itemId, [switches, banner, preview, grid, tools], actions);
}

function settingsDialog() {
  const current = state.settings;
  const connection = node('select');
  connection.id = 'browser-connection';
  options(connection, [['launch', '自动启动专用浏览器'], ['cdp', 'CDP 接入已打开浏览器']], current.browser.connection);
  const address = control('browser-address', current.browser.cdp_url || '');
  const enabled = control('notification-enabled', '', 'checkbox');
  enabled.checked = current.notification.enabled;
  const provider = node('select');
  options(provider, [['wecom', '企业微信机器人'], ['dingtalk', '钉钉机器人']], current.notification.provider);
  const webhook = control('notification-webhook', current.notification.url || '', 'password');
  const output = node('pre', '', 'muted');
  const diagnostics = control('diagnostics-path');
  const addressField = labelled('本机 CDP 地址', address);
  const connectionHint = () => { addressField.hidden = connection.value !== 'cdp'; };
  connection.addEventListener('change', connectionHint);
  connectionHint();
  popup('环境与设置', [
    node('p', '需要经典窗口时，在本机守护小窗点「切换为经典桌面窗口（备用）」。'),
    node('h3', '浏览器连接'), labelled('连接方式', connection), addressField,
    node('h3', 'Webhook 通知'), append(node('label'), enabled, node('span', '启用通知')),
    labelled('通知渠道', provider), labelled('Webhook 地址（已保存凭据脱敏）', webhook),
    node('h3', '诊断包导出'), labelled('ZIP 输出路径', diagnostics),
    append(node('div', undefined, 'actions'),
      button('选择导出位置', async () => { const path = await pick('save', 'diagnostics'); if (path) diagnostics.value = path; }),
      button('导出诊断包', async () => {
        if (!diagnostics.value.trim()) throw new Error('请输入诊断包 ZIP 路径。');
        const result = await send('export_diagnostics', {path: diagnostics.value.trim()});
        output.textContent = '诊断包已导出：' + result.path;
      })),
    output,
  ], [button('环境自检', async () => { output.textContent = (await send('env_check')).text; }),
    button('保存设置', async () => {
      await send('settings_save', {settings: {
        browser: {connection: connection.value, cdp_url: connection.value === 'cdp' ? address.value.trim() : null,
          channel: current.browser.channel || null},
        notification: {enabled: enabled.checked, provider: provider.value, url: webhook.value.trim()},
      }});
      closeDialog();
      invalidate();
      await refresh();
      notice('设置已保存。');
    }, 'primary')]);
}

async function exportReport(runId, url) {
  const existing = safeReportLink('下载已生成报告', url);
  const path = control('report-path');
  const body = [labelled('Excel 输出路径（留空使用默认目录）', path),
    button('选择导出位置', async () => { const picked = await pick('save', 'report'); if (picked) path.value = picked; })];
  if (existing) body.unshift(existing);
  popup('导出 Excel · ' + runId, body, [button('导出 Excel', async () => {
    const result = await send('export_report', {run_id: runId, path: path.value.trim() || null});
    closeDialog();
    notice('Excel 已导出：' + result.path);
    await refresh();
    showReports();
  }, 'primary')]);
}

function showReports() {
  const rows = state.runs;
  popup('验收报告与历史批次', rows.length ? rows.map(row => {
    const visual = safeReportLink('打开可视化画报', row.visual_url);
    const excel = safeReportLink('下载 Excel', row.xlsx_url);
    const controls = [button('导出 Excel…', () => exportReport(row.run_id, row.xlsx_url)),
      button('打开报告文件夹', () => send('open_path', {path: row.folder}))];
    if (visual) controls.unshift(visual);
    if (excel) controls.unshift(excel);
    return append(node('section', undefined, 'listing'), node('strong', row.run_id, 'item-id'),
      node('p', [row.shop_name, row.driver === 'real' ? '真实店铺' : '模拟练习', row.started_at || row.started].filter(Boolean).join(' · '), 'muted'),
      append(node('div', undefined, 'actions'), ...controls));
  }) : [node('p', '当前空间暂无验收报告。')]);
}

function savePlan() {
  const name = control('save-plan-name', value('plan-name'));
  popup('另存方案', [labelled('方案名称', name)], [
    button('保存', async () => {
      const form = {...readForm(), name: name.value.trim()};
      await send('plan_save', {form, name: form.name});
      closeDialog();
      await refresh();
      $('plans').value = form.name;
      notice('已保存方案 ' + form.name);
    }, 'primary'),
  ]);
}

function bindControls() {
  for (const [key, description] of Object.entries(ADVANCED)) {
    const field = control('adv-' + key);
    $('advanced-fields').appendChild(labelled(description, field));
    field.addEventListener('input', planChanged);
  }
  for (const id of Object.values(FIELD_IDS)) listen(id, id === 'plan-name' ? 'input' : 'change', planChanged);
  for (let index = 1; index <= 3; index++) listen('step-' + index, 'click', () => changeStep(index));
  for (const key of FILTERS) listen('filter-' + key, 'click', () => {
    taskFilter = key;
    FILTERS.forEach(mode => toggleActive('filter-' + mode, mode === key));
    renderTasks();
  });
  listen('next-plan', 'click', () => changeStep(2));
  listen('back-tasks', 'click', () => changeStep(1));
  listen('back-plan', 'click', () => changeStep(2));
  listen('search', 'input', renderTasks);
  listen('select-all', 'change', () => {
    const on = checked('select-all');
    for (const row of filteredTasks()) {
      if (on) selected.add(row.item_id);
      else selected.delete(row.item_id);
    }
    if (checked('scope-selected')) invalidate();
    renderTasks();
    syncControls();
  });
  listen('mode-fake', 'click', () => changeMode('fake'));
  listen('mode-real', 'click', () => changeMode('real'));
  listen('shop-create', 'click', () => shopDialog('shop_create'));
  listen('shop-rename', 'click', () => shopDialog('shop_rename'));
  listen('shop-select', 'change', async () => {
    const target = value('shop-select');
    try { await send('shop_switch', {shop_id: target}); await refresh(); changeStep(1); }
    catch (error) { $('shop-select').value = state.mode_info.active_shop_id; throw error; }
  });
  listen('material-root', 'input', rootChanged);
  listen('pick-root', 'click', async () => {
    const path = await pick('directory');
    if (path) { $('material-root').value = path; rootChanged(); await applyRoot(); }
  });
  listen('material-root', 'blur', applyRoot);
  listen('material-root', 'keydown', e => {
    if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); return applyRoot(); }
  });
  listen('empty-scan', 'click', () => $('scan').click());
  listen('empty-organize', 'click', () => openOrganizer());
  listen('scan', 'click', async () => {
    disabled('scan', true);
    try {
      const result = await send('scan', {root: currentRoot()});
      rootDirty = false;
      invalidate();
      await refresh();
      perform(refreshPending);
      notice(result.text);
    } finally { syncControls(); }
  });
  listen('open-organizer', 'click', () => openOrganizer());
  listen('nav-organizer', 'click', e => {
    if (rootDirty && !busy()) { e.preventDefault(); return openOrganizer(); }
  });
  listen('task-add', 'click', () => taskForm('add', '手动添加任务'));
  listen('task-delete', 'click', deleteTasks);
  listen('task-import-path', 'click', pathImport);
  listen('task-upload', 'change', e => upload(e.target, 'import_upload'));
  listen('catalog-upload', 'change', e => upload(e.target, 'catalog_import_upload'));
  listen('pending-review-open', 'click', () => {
    const task = state.tasks.find(row => row.item_id === pendingIds[0]);
    if (task) return openOrganizer(task, 'size_chart');
    return refreshPending();
  });
  const loadPlan = async payload => {
    invalidate();
    const revision = draftRevision;
    const panel = $('panel-2');
    panel.inert = true;
    try {
      const result = await send('plan_load', payload);
      if (revision === draftRevision) { renderPlan(result.form); planChanged(); }
    } finally { panel.inert = false; }
  };
  listen('presets', 'change', () => value('presets') && loadPlan({preset:value('presets')}));
  listen('plan-load', 'click', () => {
    if (!value('plans')) throw new Error('请先选择已保存的方案。');
    return loadPlan({name:value('plans')});
  });
  listen('plan-save', 'click', savePlan);
  for (const scope of RUN_SCOPES) listen('scope-' + scope, 'change', invalidate);
  listen('precheck', 'click', runPrecheck);
  listen('precheck-filter', 'change', renderPrecheck);
  listen('precheck-seen', 'change', syncControls);
  listen('confirm-auto', 'change', syncControls);
  listen('start', 'click', startRun);
  for (const action of ['pause', 'resume', 'stop']) listen(action, 'click', async () => {
    await send(action);
    notice({pause: '已请求暂停，等待到达安全位置。', resume: '已请求继续。', stop: '已请求停止，正在等待安全收尾。'}[action]);
    await poll();
  });
  listen('dialog-close', 'click', closeDialog);
  listen('dialog', 'cancel', e => { e.preventDefault(); closeDialog(); });
  listen('decision-accept', 'click', () => answerDecision('submit'));
  listen('decision-reject', 'click', () => answerDecision('skip'));
  listen('decision-stop', 'click', () => answerDecision('stop'));
  listen('decision-dialog', 'cancel', e => {
    e.preventDefault();
    if (currentDecision?.selfcheck) return answerDecision('skip');
    if (currentDecision && !decisionSent) {
      const chartError = currentDecision.pending.chart_error;
      put('decision-error', ['请选择「跳过本链接」「确认提交」或「安全停止本批」。', chartError].filter(Boolean).join(' '));
      visible('decision-error', true);
    }
  });
  for (const id of ['attention', 'batch-attention']) listen(id, 'click', openAttention);
  for (const id of ['reports', 'run-reports']) listen(id, 'click', showReports);
  listen('settings', 'click', settingsDialog);
}

bindControls();
syncControls();
if (location.hash === '#organizer') location.replace('/');
else {
  if (location.hash === '#need-material-root') notice('请先在主控台选择有效的素材根目录。');
  poll();
  setInterval(poll, 900);
}
