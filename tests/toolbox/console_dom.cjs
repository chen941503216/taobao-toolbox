// Exercise the actual Studio script without a display. Reject all dynamic HTML sinks.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.join(__dirname, '../../toolbox/gui/static');
const html = fs.readFileSync(path.join(root, 'console.html'), 'utf8');
const css = fs.readFileSync(path.join(root, 'console.css'), 'utf8');
const js = fs.readFileSync(process.argv[2] || path.join(root, 'console.js'), 'utf8');
assert.match(html, /<script src="\/console\.js" defer><\/script>/);
assert.doesNotMatch(html, /<style\b|\son\w+\s*=|\sstyle\s*=|<script(?! src="\/console\.js")/i);
assert.match(css, /#f5f4f1/i);
assert.match(css, /#18181b/i);

class Element {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.listeners = {};
    this.dataset = {};
    this.className = '';
    this.value = '';
    this.text = '';
    this.checked = false;
    this.hidden = false;
    this.open = false;
  }
  set innerHTML(_) { throw new Error('Unsafe HTML sink'); }
  set outerHTML(_) { throw new Error('Unsafe HTML sink'); }
  insertAdjacentHTML() { throw new Error('Unsafe HTML sink'); }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(child => child.textContent).join(''); }
  appendChild(child) { this.children.push(child); child.parentNode = this; return child; }
  replaceChildren(...children) { this.text = ''; this.children = []; children.forEach(child => this.appendChild(child)); }
  get childNodes() { return this.children; }
  get firstChild() { return this.children[0]; }
  remove() { this.parentNode.children = this.parentNode.children.filter(node => node !== this); }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  removeEventListener(name, fn) { this.listeners[name] = (this.listeners[name] || []).filter(listener => listener !== fn); }
  setAttribute(key, value) { this[key] = value; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  fire(type) {
    return Promise.all((this.listeners[type] || []).map(callback => callback({target: this, preventDefault() {}})));
  }
  click() {
    assert.ok(!this.disabled, 'unexpected disabled control ' + (this.id || this.textContent));
    return this.fire('click');
  }
  get classList() {
    return {toggle: (name, enabled) => {
      const classes = new Set(this.className.split(' ').filter(Boolean));
      if (enabled) classes.add(name); else classes.delete(name);
      this.className = [...classes].join(' ');
    }};
  }
}

const modules = ['images_34', 'images_11', 'long_image', 'video', 'detail', 'sku_images', 'size_chart'];
const id = '123456789001';
const hostile = '<img src=x onerror=alert(1)>';
const statuses = Object.fromEntries(modules.map(key => [key, 'pending']));
const labels = Object.fromEntries(modules.map(key => [key, key === 'size_chart' ? '商品尺寸表' : key]));
const task = {item_id: id, material_dir: '/tmp/material/' + id, note: hostile, statuses, tag: 'pending',
  values: [id, hostile, ...modules.map(() => '待办'), '未运行'], unfinished: true};
const form = {name: '本地方案', run_mode: 'confirm', no_entry: 'skip_note', smart_discount: 'decline',
  modules: Object.fromEntries(modules.map(key => [key, key === 'size_chart'])),
  gap_min: '90', gap_max: '150', batch_gap_min: '120', batch_gap_max: '180',
  items_per_batch: '5', daily_limit: '50', stop_after_consecutive_failures: '3', max_attempts: '2', backoff_seconds: '20, 60'};
const runtime = {running: false, paused: false, stopped: false, wait_state: {active: false, action_label: ''},
  active_selfcheck_confirmation: null, active_item_confirmation: null, latest_attention: null,
  attention_message: '', status_text: '已准备', progress: {total: 0, processed: 0}, cursor: 0, last_run_result: null};
const requests = [];
const events = [];
const shop = {shop_id: 'default', display_name: '默认店铺', bound_shop_name: ''};
const state = {version: '0.7.8', mode_info: {driver: 'fake', identity: {title: '主控台', tasks: hostile, banner: '模拟练习'},
  active_shop_id: shop.shop_id, shop_name: '', shop, shops: [shop]}, space_key: ['fake', 'default', '/fake'],
  csrf_token: 'csrf', settings: {material_root: '', browser: {connection: 'launch'}, notification: {provider: 'wecom'}},
  capabilities: {modules: Object.fromEntries(modules.map(key => [key, key === 'video' ? 'unavailable' : key === 'detail' ? 'authorized' : 'verified']))},
  module_order: modules, module_labels: labels, preset_names: ['预设'], plans: [], tasks: [], runs: [], attention_rows: [],
  plan_form: form, precheck_token: null};
let precheckSerial = 0, runnable = 1;
const scopes = ["all", "unfinished", "failed", "selected"];

function event(type, extra) {
  runtime.cursor++;
  Object.assign(runtime, extra);
  events.push({seq: runtime.cursor, type, text: [hostile], refresh: true});
}

const clone = value => JSON.parse(JSON.stringify(value));
const reply = (value, ok = true) => ({ok, json: async () => clone(value)});

function respond(url, options) {
  const parsed = new URL(url, 'http://local.test');
  const action = parsed.pathname.split('/').at(-1);
  const body = options.body ? JSON.parse(options.body) : null;
  if (!body) {
    if (action === 'state') return reply(parsed.searchParams.has('runtime') ? runtime : {...state, ...runtime});
    if (action === 'events') return reply({events: events.filter(row => row.seq > Number(parsed.searchParams.get('since'))), cursor: runtime.cursor});
    throw new Error('Unexpected GET ' + url);
  }
  assert.deepEqual(body.space_key, state.space_key);
  assert.equal(options.headers['X-Console-Token'], 'csrf');
  requests.push({action, body});
  switch (action) {
    case 'pending_reviews': return reply({item_ids: state.tasks.map(row => row.item_id), space_key: state.space_key});
    case 'pick_path': return reply({supported: false, error: '填写本机路径'});
    case 'scan':
      state.tasks = [task]; state.settings.material_root = body.root;
      return reply({text: '扫描完成'});
    case 'validate_plan': return reply({valid: true, errors: [], warnings: {}});
    case 'mode_switch':
      assert.equal(body.confirmed, body.driver === 'real');
      state.mode_info.driver = body.driver;
      state.space_key = [body.driver, state.mode_info.active_shop_id, '/' + body.driver];
      return reply(state.mode_info);
    case 'shop_create':
      state.mode_info.shops.push({shop_id: 'store-two', display_name: body.display_name});
      return reply(state.mode_info);
    case 'shop_switch':
      state.mode_info.active_shop_id = body.shop_id;
      state.mode_info.shop = state.mode_info.shops.find(row => row.shop_id === body.shop_id);
      state.space_key[1] = body.shop_id;
      return reply(state.mode_info);
    case 'shop_rename':
      state.mode_info.shop.display_name = body.display_name;
      return reply(state.mode_info);
    case 'precheck':
      assert.equal(body.form.modules.size_chart, true);
      state.precheck_token = 'receipt-' + ++precheckSerial;
      return reply({plan: {run_mode: body.form.run_mode}, scope: body.scope, selected_ids: body.selected_ids,
        token: state.precheck_token, summary: {total: 1, runnable, invalid: 1 - runnable, skipped: 0},
        groups: [{item_id: id, status: 'runnable', values: [hostile, '可以跑', ''], children: [{module: 'size_chart', text: '尺寸表', values: ['', '可做', hostile], tag: 'done'}]}]});
    case 'start':
      assert.equal(body.precheck_token, state.precheck_token);
      assert.equal(body.scope, requests.filter(call => call.action === 'precheck').at(-1).body.scope);
      assert.equal(body.scenario, null);
      state.precheck_token = null;
      event('run_accepted', {running: true, status_text: '运行中', progress: {total: 1, processed: 0},
        active_selfcheck_confirmation: {request_id: 'read-only-1', text: hostile}});
      return reply({accepted: true});
    case 'selfcheck_confirm':
      assert.deepEqual([body.request_id, body.confirmed], ['read-only-1', true]);
      event('run_started', {active_selfcheck_confirmation: null});
      return reply({confirmed: true});
    case 'confirm':
      assert.deepEqual([body.request_id, body.decision], ['item-1', 'skip']);
      state.attention_rows = [{item_id: id, guidance: hostile, reason: '待核查', unresolved: true,
        can_save: false, pre_submit: false, source_run_id: 'run-attention', expected_modules: ['size_chart']}];
      event('run_finished', {running: false, stopped: true, active_item_confirmation: null,
        last_run_result: {text: '本批已结束', run_id: 'run-attention'}});
      return reply({decision: 'skip'});
    case 'stop':
      assert.ok(runtime.active_item_confirmation);
      event('run_finished', {running: false, stopped: true, active_item_confirmation: null,
        last_run_result: {text: '本批已停止', run_id: 'run-stopped'}});
      return reply({action: 'stop'});
    case 'export_report':
      assert.equal(body.run_id, 'run-report');
      assert.equal(body.path, null);
      state.runs[0].xlsx_url = '/console/runs/run-report/report.xlsx';
      return reply({path: '/real/runs/run-report/report.xlsx'});
    case 'note':
      assert.equal(body.text, '已核对');
      assert.equal(body.source_run_id, 'run-attention');
      return reply({recorded:true});
    case 'resolve':
      assert.deepEqual([body.item_id, body.source_run_id, body.outcome, body.reason], [id, 'run-attention', state.attention_rows[0].can_save ? 'saved' : 'not_saved', '已核对']);
      state.attention_rows = [];
      return reply({resolved: true});
    case 'review_candidates': return reply({candidates: [{item_id: id}]});
    case 'ocr':
      return reply({item_id: id, preview_png: 'YWJj', rows: [['S', hostile]], headers: ['尺寸', '体重'],
        suspicious_cells: [[0, 1]], processing: {crop_box: null, weight_jin_to_kg: Boolean(body.weight_jin_to_kg)},
        screenshot_sha256: 'file-identity', review_identity: {sha256: null}});
    case 'save_review':
      assert.equal(body.screenshot_sha256, 'file-identity');
      assert.deepEqual(body.review_identity, {sha256: null});
      assert.ok(body.processing.weight_jin_to_kg);
      assert.deepEqual(body.rows, [['S', '45-50']]);
      return reply({path: '/material/尺码表.json'});
    case 'env_check': return reply({text: hostile});
    case 'settings_save':
      Object.assign(state.settings, body.settings);
      return reply({...state.settings, ready_folder_count:1});
    case 'open_organizer':
      assert.equal(body.item_id, id);
      return reply({url: '/#folder=' + id + '&item_id=' + id});
    default: throw new Error('Unexpected action ' + action);
  }
}

function mount() {
  const ids = {};
  for (const match of html.matchAll(/<([a-z][\w-]*)\b[^>]*\bid="([^"]+)"[^>]*>/gi)) {
    const [, tag, id] = match;
    ids[id] = new Element(tag);
    ids[id].id = id;
    ids[id].hidden = /\bhidden\b/.test(match[0]);
  }
  ids['scope-all'].checked = true;
  ids['precheck-filter'].value = 'all';
  ids.scenario.value = 'success';
  const walk = node => [node, ...node.children.flatMap(walk)];
  const all = () => Object.values(ids).flatMap(walk);
  const lookup = id => ids[id] || all().find(node => node.id === id);
  const button = (container, text) => {
    const element = walk(lookup(container)).find(node => node.tagName === 'BUTTON' && node.textContent === text);
    assert.ok(element, 'button ' + text);
    return element;
  };
  const location = {hash: '', assign(url) { this.destination = url; }, replace(url) { this.destination = url; }};
  const context = vm.createContext({
    document: {getElementById: lookup, createElement: tag => new Element(tag)},
    location, navigator:{clipboard:{writeText:async text => { location.copied = text; }}}, window: Object.assign(new Element('window'), {confirm: () => true}), fetch: async (url, options = {}) => respond(url, options),
    setTimeout: () => 0, clearTimeout() {}, setInterval() {},
  });
  vm.runInContext(js, context, {filename: 'console.js'});
  const poll = () => vm.runInContext('poll()', context);
  const refresh = () => vm.runInContext('refresh()', context);
  return {lookup, button, poll, refresh, location, context};
}

async function input(view, id, value, event = 'input') {
  const element = view.lookup(id);
  element.value = value;
  await element.fire(event);
}

async function check(view, id, value = true) {
  const element = view.lookup(id);
  if (id.startsWith('scope-') && value) {
    for (const scope of scopes) view.lookup('scope-' + scope).checked = false;
  }
  element.checked = value;
  await element.fire('change');
}

const flush = () => new Promise(resolve => setImmediate(resolve));

(async () => {
  let view = mount();
  let $ = view.lookup;
  await flush();
  assert.ok($('scope-unfinished').checked);
  for (const action of ['save_review', 'start', 'resolve', 'reset', 'note']) {
    const guarded = vm.runInContext(`(async () => {
      const saved = fetch;
      let finish;
      fetch = () => new Promise(resolve => { finish = resolve; });
      const request = send('${action}', {source_run_id:'test-source'});
      const during = window.listeners.beforeunload.length;
      finish({ok:true, json:async () => ({})});
      await request;
      fetch = saved;
      return during === 1 && window.listeners.beforeunload.length === 0;
    })()`, view.context);
    assert.ok(await guarded, action);
  }
  assert.equal($('task-identity').textContent, hostile);
  assert.ok($('panel-3').hidden);
  await $('pick-root').click();
  assert.match($('notice').textContent, /填写本机路径/);
  await input(view, 'material-root', '/tmp/material');
  assert.ok($('precheck').disabled && $('scan').disabled);
  await $('material-root').fire('blur');
  assert.equal($('empty-actions').hidden, false);
  assert.equal($('empty-text').textContent, '发现 1 个符合「宝贝ID」或「宝贝ID_备注」命名规则的目录');
  assert.match($('adv-stop_after_consecutive_failures').parentNode.textContent, /连续失败多少次后停止本批（需重新检查再开跑）/);
  assert.equal(vm.runInContext("webMessage('熔断 / 停批')", view.context), '停止本批 / 停止本批');
  await $('scan').click();
  assert.ok($('tasks').textContent.includes(hostile));
  await $('next-plan').click();
  assert.ok(!$('panel-2').hidden);
  assert.ok($('start').disabled);

  await $('mode-real').click();
  assert.equal(requests.some(call => call.action === 'mode_switch'), false);
  await view.button('dialog-actions', '确认切换至真实店铺').click();
  assert.ok(!$('real-shop').hidden && $('scenario-area').hidden);
  assert.ok($('scope-unfinished').checked);
  assert.match($('module-grid').textContent, /已实店验证/);
  const badge = $('module-detail').parentNode.children.at(-1);
  assert.equal(badge.textContent, '可运行 · 未实店验证');
  assert.match(badge.title, /建议先逐品确认小批试跑/);
  assert.ok($('module-video').disabled);
  await $('shop-create').click();
  await input(view, 'shop-display-name', hostile);
  await view.button('dialog-actions', '保存').click();
  await input(view, 'shop-select', 'store-two', 'change');
  await $('shop-rename').click();
  await input(view, 'shop-display-name', '第二空间');
  await view.button('dialog-actions', '保存').click();
  assert.equal(state.mode_info.shop.display_name, '第二空间');

  assert.ok($('scope-unfinished').checked);
  await $('next-plan').click();
  await check(view, 'scope-selected');
  await $('precheck').click();
  assert.match($('notice').textContent, /勾选/);
  await $('step-1').click();
  await check(view, 'select-all');
  await $('next-plan').click();
  await $('precheck').click();
  assert.ok($('precheck-groups').textContent.includes(hostile));
  await check(view, 'precheck-seen');
  assert.equal($('start').disabled, false);
  for (const scope of ['unfinished', 'failed', 'all', 'selected']) {
    await check(view, 'scope-' + scope);
    assert.ok($('start').disabled);
    assert.equal($('precheck-seen').checked, false);
    await $('precheck').click();
    const payload = requests.at(-1).body;
    assert.equal(payload.scope, scope);
    assert.deepEqual(payload.selected_ids, scope === 'selected' ? [id] : []);
    await check(view, 'precheck-seen');
    assert.equal($('start').disabled, false);
  }
  await input(view, 'run-mode', 'auto', 'change');
  await $('precheck').click();
  await check(view, 'precheck-seen');
  assert.ok($('start').disabled);
  await check(view, 'confirm-auto');
  assert.ok(!$('start').disabled);
  await check(view, 'scope-all');
  assert.ok($('start-card').hidden && !$('precheck-seen').checked && !$('confirm-auto').checked);
  await input(view, 'run-mode', 'confirm', 'change');
  runnable = 0;
  await $('precheck').click();
  await check(view, 'precheck-seen');
  assert.ok($('start').disabled && !$('precheck-blocked').hidden);
  assert.match($('precheck-blocked').textContent, /没有可运行链接/);
  runnable = 1;
  await input(view, 'adv-gap_min', '91');
  assert.equal($('start').disabled, true);
  await $('precheck').click();
  await check(view, 'precheck-seen');
  assert.equal($('start-card').hidden, false);
  await $('start').click();
  assert.equal($('decision-dialog').open, true);
  assert.equal($('decision-stop').hidden, true);
  const waitingForConfirmation = '等待人工确认，确认后重新计算预计完成时间';
  assert.equal($('run-eta').textContent, waitingForConfirmation);
  assert.equal($('decision-text').textContent, hostile);
  await $('decision-accept').click();
  assert.equal($('decision-dialog').open, false);

  const now = Date.now();
  const etaRange = [now + 100000, now + 110000];
  const eta = etaRange.map(ms => new Date(ms).toLocaleTimeString()).join(' 至 ');
  Object.assign(runtime.progress, {remaining_seconds:[100,110], eta_range_ms:etaRange});
  runtime.wait_state = {active:true, action_label:'链接间隔', remaining_seconds:90, total_seconds:90};
  await view.poll();
  assert.ok($('run-eta').textContent.includes('1 分 40 秒 至 1 分 50 秒'));
  assert.ok($('run-eta').textContent.endsWith(eta));
  runtime.progress.remaining_seconds = [15,25];
  runtime.wait_state.remaining_seconds = 5;
  view = mount();
  $ = view.lookup;
  await flush();
  assert.match($('wait-label').textContent, /5 秒/);
  assert.match($('run-eta').textContent, /15 秒 至 25 秒/);
  assert.ok($('run-eta').textContent.endsWith(eta));
  runtime.paused = true;
  await view.poll();
  assert.equal($('run-eta').textContent, '已暂停，继续后重新计算预计完成时间');
  runtime.paused = false;
  runtime.wait_state = {active:false, action_label:''};
  Object.assign(runtime.progress, {remaining_seconds:[0,10], eta_range_ms:[now, now + 10000]});
  await view.poll();
  assert.match($('run-eta').textContent, /预计剩余 10 秒以内/);
  const overrun = '当前链接处理中，用时已超过初始估算，请耐心等待';
  // A snapshot whose upper bound expired in transit must also hide the local timestamp.
  Object.assign(runtime.progress, {remaining_seconds:[0,1], eta_range_ms:[now - 2000, now - 1000]});
  await view.poll();
  assert.equal($('run-eta').textContent, overrun);
  Object.assign(runtime.progress, {remaining_seconds:[0,0], eta_range_ms:null, overrun:true});
  await view.poll();
  assert.equal($('run-eta').textContent, overrun);
  event('confirmation', {active_item_confirmation: {
    request_id: 'item-1', text: hostile, chart_preview: '尺寸 | 体重\nS | 90-100'}});
  await view.poll();
  assert.equal($('run-eta').textContent, waitingForConfirmation);
  assert.equal(view.context.window.listeners.beforeunload?.length || 0, 0);
  assert.ok(!$('panel-3').hidden);
  assert.match($('decision-chart').textContent, /S \| 90-100/);
  assert.equal($('decision-stop').hidden, false);
  const requestsBeforeEsc = requests.length;
  await $('decision-dialog').fire('cancel');
  assert.equal(requests.length, requestsBeforeEsc);
  assert.equal($('decision-dialog').open, true);
  assert.match($('decision-error').textContent, /安全停止本批/);
  view = mount();
  $ = view.lookup;
  await flush();
  assert.equal($('decision-dialog').open, true);
  await $('decision-reject').click();
  await view.poll();
  assert.equal($('decision-dialog').open, false);
  assert.match($('result-text').textContent, /已结束/);

  await $('attention').click();
  await view.button('dialog-body', '核查').click();
  assert.ok($('dialog-body').textContent.includes(hostile));
  const sample = clone(state.attention_rows[0]);
  for (const [canSave, unknown] of [[false, false], [false, true], [true, false]]) {
    state.attention_rows = [{...sample, can_save:canSave, stage_unknown:unknown}];
    await view.refresh(); await $('attention').click(); await view.button('dialog-body', '核查').click();
    for (const key of ['saved', 'not_saved', 'note']) assert.ok($('answer-' + key).disabled);
    await view.button('dialog-body', '复制 ID').click();
    assert.equal(view.location.copied, id);
    await input(view, 'attention-reason', '已核对');
    assert.equal($('answer-saved').disabled, !canSave || unknown);
    const n = requests.filter(x => x.action === 'reset').length;
    await $('answer-note').click();
    assert.equal(state.attention_rows.length, 1);
    await view.button('dialog-body', '核查').click();
    await input(view, 'attention-reason', '已核对');
    await $(canSave ? 'answer-saved' : 'answer-not_saved').click();
    assert.match($('dialog-body').textContent, /没有待人工/);
    assert.equal(requests.filter(x => x.action === 'reset').length, n);
  }
  state.attention_rows = [{item_id:id, pre_submit:true, source_run_id:'run-original',
    original_scope:'selected', selected_ids:[id], expected_modules:[]}];
  await view.refresh(); await $('attention').click(); await view.button('dialog-body', '核查').click();
  assert.equal($('answer-saved'), undefined);
  await view.button('dialog-actions', '已处理，按原范围重新检查').click();
  assert.ok(!$('panel-2').hidden && !$('precheck-seen').checked);
  assert.deepEqual(requests.at(-1).body.selected_ids, [id]);
  assert.equal(requests.at(-1).action, 'precheck');

  event('confirmation', {running: true, stopped: false, last_run_result: null,
    active_item_confirmation: {request_id: 'item-stop', text: '核对后提交'}});
  await view.poll();
  assert.ok($('decision-dialog').open && !$('decision-stop').hidden);
  await $('decision-stop').click();
  assert.equal(requests.at(-1).action, 'stop');
  assert.equal($('decision-dialog').open, false);
  assert.match($('result-text').textContent, /已停止/);

  state.attention_rows = [];
  state.runs = [{run_id: 'run-report', status: 'completed', xlsx_url: null}];
  event('run_finished', {running: false, stopped: false, latest_attention: null, attention_message: '',
    last_run_result: {text: '本批已结束', run_id: 'run-report', report_error: 'Excel 报告生成失败'}});
  await view.poll();
  assert.ok($('batch-alert').hidden && $('batch-attention').hidden && !$('report-warning').hidden);
  assert.match($('report-warning').textContent, /Excel 报告生成失败/);
  await view.button('result-actions', '导出 Excel').click();
  await view.button('dialog-actions', '导出 Excel').click();
  assert.match($('dialog-body').textContent, /下载 Excel/);
  assert.match($('notice').textContent, /Excel 已导出/);
  await $('dialog-close').click();

  await $('step-1').click();
  await view.button('tasks', '尺码审核').click();
  assert.equal($('review-cell-0-1').value, hostile);
  assert.equal($('review-cell-0-1').parentNode.className, 'suspect');
  await input(view, 'review-cell-0-1', '手工确认值');
  const ocrBefore = requests.filter(call => call.action === 'ocr').length;
  for (let attempt = 0; attempt < 2; attempt++) {
    await check(view, 'review-weight');
    assert.match($('dialog-body').textContent, /未保存的表格编辑/);
    await view.button('dialog-actions', '保留编辑').click();
    assert.equal($('review-cell-0-1').value, '手工确认值');
    assert.equal($('review-weight').checked, false);
  }
  assert.equal(requests.filter(call => call.action === 'ocr').length, ocrBefore);
  await check(view, 'review-weight');
  await view.button('dialog-actions', '继续重算').click();
  await input(view, 'review-cell-0-1', '45-50');
  await view.button('dialog-body', '添加列').click();
  await view.button('dialog-body', '删除末列').click();
  await view.button('dialog-body', '添加行').click();
  await view.button('dialog-body', '删除末行').click();
  await view.button('dialog-actions', '审核通过并保存').click();
  assert.equal($('dialog').open, false);

  await $('settings').click();
  await view.button('dialog-actions', '环境自检').click();
  assert.ok($('dialog-body').textContent.includes(hostile));
  await view.button('dialog-actions', '保存设置').click();
  await view.button('tasks', '整理').click();
  assert.match(view.location.destination, /^\/#folder=/);
  console.log('Studio console DOM workflow passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
