"""Plan B pipeline invariants: submit boundary, edit preflight, zero-tab cache, lazy recovery, fault isolation."""
import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from playwright._impl._driver import compute_driver_executable

from toolbox.drivers import real
from toolbox.drivers.image_adapter import (
    IMAGE_CARDS,
    IMAGE_MODULES,
    ImagePublisherAdapter,
    append_ledger,
    image_file_key,
    md5_of,
    validate_image_names,
)
from toolbox.drivers.smart_discount import LABELS as DISCOUNT_LABELS
from toolbox.engine import Engine, real_gate
from toolbox.engine.driver import DriverError, MissingPreuploadedError
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore

from .test_real_images import ITEM, NEW, OLD, Page as BaseImagePage, material, plan as base_plan, uploads
from .test_real_preupload import Session, make_driver, stub_uploader


async def offline_sleep(_seconds):
    await asyncio.sleep(0)


def test_validation_text_js_excludes_detail_inputs_hidden_and_target_cards():
    js = r"""
    const fs = require('fs');
    const payload = JSON.parse(fs.readFileSync(0, 'utf8'));
    class El {
        constructor(data, parent = null) {
            this.nodeType = data.nodeType || 1;
            this.tagName = (data.tag || 'DIV').toUpperCase();
            this.id = data.id || '';
            this.className = data.className || '';
            this.attrs = data.attrs || {};
            this.display = data.display || 'block';
            this.visibility = data.visibility || 'visible';
            this.rectCount = data.rectCount === undefined ? 1 : data.rectCount;
            this.nodeValue = data.nodeValue || '';
            this.parentElement = parent;
            this.children = (data.children || []).map(c => new El(c, this));
        }
        get textContent() {
            if (this.nodeType === 3) return this.nodeValue;
            return this.children.map(c => c.textContent).join('');
        }
        matches(sel) {
            for (const part of sel.split(',').map(s => s.trim()).filter(Boolean)) {
                if (part.startsWith('#') && this.id === part.slice(1)) return true;
                if (part.startsWith('.') && this.className.split(/\s+/).includes(part.slice(1))) return true;
                if (part === '[contenteditable="true"]' && this.attrs.contenteditable === 'true') return true;
                if (part.toUpperCase() === this.tagName) return true;
            }
            return false;
        }
        closest(sel) {
            for (let cur = this; cur; cur = cur.parentElement) {
                if (cur.nodeType === 1 && cur.matches(sel)) return cur;
            }
            return null;
        }
        querySelector(sel) {
            for (const c of this.children) {
                if (c.nodeType === 1 && c.matches(sel)) return c;
                const hit = c.querySelector(sel);
                if (hit) return hit;
            }
            return null;
        }
        getClientRects() { return Array(this.rectCount).fill({}); }
    }
    const body = new El({tag: 'body', children: payload.children});
    const html = new El({tag: 'html', children: [body]});
    html.querySelector = s => s === 'body' ? body : El.prototype.querySelector.call(html, s);
    global.NodeFilter = {SHOW_TEXT: 4};
    global.getComputedStyle = el => ({display: el.display, visibility: el.visibility});
    global.document = {
        documentElement: html,
        createTreeWalker(root) {
            const list = [];
            (function walk(n) {
                for (const c of n.children) {
                    if (c.nodeType === 3) list.push(c);
                    else walk(c);
                }
            })(root);
            let idx = 0;
            return {nextNode: () => idx < list.length ? list[idx++] : null};
        }
    };
    const fn = eval('(' + payload.script + ')');
    process.stdout.write(JSON.stringify(fn(payload.args)));
    """
    tree = [
        {'id': 'sell-field-descRepublicOfSell', 'children': [{'tag': 'p', 'children': [{'nodeType': 3, 'nodeValue': '填写错误包退'}]}]},
        {'children': [{'tag': 'input', 'children': [{'nodeType': 3, 'nodeValue': '必填项未填'}]}]},
        {'display': 'none', 'children': [{'nodeType': 3, 'nodeValue': '隐藏必填项未填'}]},
        {'className': 'sell-component-info-wrapper-wrap', 'children': [
            {'className': 'sell-component-info-wrapper-label', 'children': [{'nodeType': 3, 'nodeValue': '*3:4主图'}]},
            {'children': [{'nodeType': 3, 'nodeValue': '必填项未填'}]},
        ]},
        {'children': [
            {'children': [{'nodeType': 3, 'nodeValue': '品牌'}]},
            {'children': [{'nodeType': 3, 'nodeValue': '必填项未填'}]},
        ]},
    ]
    node, _ = compute_driver_executable()
    res = subprocess.run(
        [node, '-e', js],
        input=json.dumps({
            'script': real.VALIDATION_TEXT_JS,
            'children': tree,
            'args': {'excludeSelectors': ['#sell-field-descRepublicOfSell'], 'excludeCardLabels': ['3:4主图']},
        }),
        text=True, capture_output=True, check=True, timeout=10,
    )
    out = json.loads(res.stdout)
    assert '填写错误包退' not in out
    assert '3:4主图' not in out
    assert '隐藏' not in out
    assert out == '品牌\n必填项未填'


class ConfirmSubmitPage(BaseImagePage):
    def __init__(self):
        super().__init__()
        self.mandatory_at_submit = ''
        self.click_error = False

    async def evaluate(self, script, arg=None):
        if 'toolbox-validation-text' in script:
            return self.mandatory_at_submit or self.body
        return await super().evaluate(script, arg)

    def get_by_role(self, role, name):
        assert role == 'button'
        outer = self

        class Btn:
            async def scroll_into_view_if_needed(self):
                outer.calls.append(('scroll', name))

            async def click(self):
                if outer.click_error:
                    raise TimeoutError('click timeout')
                outer.calls.append(('click', name))
                outer.proof.update(clicked=True, success=outer.success, error=outer.save_error)
        return Btn()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure_stage', ['mandatory', 'pending_watch', 'click_error'])
async def test_submit_critical_boundary_keeps_unclicked_failures_out_of_unresolved(
        tmp_path, monkeypatch, failure_stage):
    monkeypatch.setattr(real_gate, 'verified_modules', lambda path=None: IMAGE_MODULES)
    page, upload_page, readback_page = ConfirmSubmitPage(), BaseImagePage(), BaseImagePage()
    readback_page.sources['images_11'] = [OLD]
    driver = make_driver(tmp_path, [page, upload_page, readback_page])
    item = material(tmp_path, 'images_11')
    stub_uploader(monkeypatch, {'images_11': [image_file_key(NEW)]})
    uploads(monkeypatch, sources=[NEW])

    if failure_stage == 'pending_watch':
        async def fail_watch(*args):
            raise DriverError('add_failed', '保存监听失败')
        monkeypatch.setattr(real, 'pending_result', fail_watch)
    elif failure_stage == 'click_error':
        page.click_error = True

    async def confirm_cb(summary):
        if failure_stage == 'mandatory':
            page.mandatory_at_submit = '品牌：必填项未填'
        return 'submit'

    checks = {m: item if m == 'images_11' else Precheck(m, 'no_material') for m in MODULE_ORDER}
    with StateStore(tmp_path / 'state.sqlite3') as store:
        engine = Engine(driver, store, prechecker=lambda task: checks, sleep=offline_sleep,
                        confirm_callback=confirm_cb,
                        lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs')
        result = await engine.run_batch([Task(ITEM, tmp_path)], base_plan(['images_11'], 'confirm'))
        row = result['items'][0]
        run_item = store.list_run_items(result['run_id'])[0]
        if failure_stage in ('mandatory', 'pending_watch'):
            assert not store.unresolved_submissions()
            assert not run_item.get('submission_started')
            assert ('click', '提交宝贝信息') not in page.calls
            assert row['status'] == ('attention' if failure_stage == 'mandatory' else 'failed')
        else:
            assert store.unresolved_submissions()
            assert run_item.get('submission_started') is True
            assert row['status'] == 'attention'
            assert row['action'] == 'readback'


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['discount', 'untouched_mandatory', 'sku_color', 'video_slot', 'size_chart'])
async def test_edit_preflight_blocks_before_prepare_materials_on_incompatible_item(tmp_path, monkeypatch, fault):
    class PreflightPage(BaseImagePage):
        def __init__(self):
            super().__init__()
            self.snapshot = {'headers': ['尺寸', '衣长'], 'rows': [['S', '60']]}
            self.eval_body = ''

        async def evaluate(self, script, arg=None):
            if 'toolbox-smart-discount-read' in script:
                if fault == 'discount':
                    return [{'title': '店铺智能优惠', 'options': [
                        {'label': DISCOUNT_LABELS['decline'], 'inputs': [{'checked': True, 'disabled': False}]},
                        {'label': DISCOUNT_LABELS['enable'], 'inputs': [{'checked': False, 'disabled': False}]},
                    ]}]
                return []
            if 'toolbox-validation-text' in script:
                return '品牌：必填项未填' if fault == 'untouched_mandatory' else ''
            if 'sizechart-read-form' in script:
                return self.snapshot
            return await super().evaluate(script, arg)

        def locator(self, selector):
            if selector == 'button.upload-button':
                class Entry:
                    async def wait_for(self, **kw):
                        pass
                return Entry()
            return super().locator(selector)

    page = PreflightPage()
    driver = make_driver(tmp_path, [page])
    prep_calls = []

    async def forbid_prepare(task, materials):
        prep_calls.append(materials)
        raise AssertionError('preflight 失败后不得进入 prepare_materials')

    monkeypatch.setattr(driver, 'prepare_materials', forbid_prepare)

    if fault == 'sku_color':
        class SkuReadStub:
            def __init__(self, *a, **kw):
                pass
            async def read(self):
                return {'colors': ['白色'], 'images': []}
        monkeypatch.setattr(real, 'SkuImageAdapter', SkuReadStub)
        from PIL import Image
        folder = tmp_path / 'SKU图'
        folder.mkdir(exist_ok=True)
        path = folder / '黑色.jpg'
        Image.new('RGB', (32, 32), 'black').save(path, 'JPEG')
        from toolbox.materials.naming import fingerprint_files
        mod = 'sku_images'
        item = Precheck('sku_images', 'ready', files=[path], fingerprint=fingerprint_files([path]), payload={'colors': ['黑色']})
    elif fault == 'video_slot':
        class VideoReadStub:
            def __init__(self, *a, **kw):
                pass
            async def read(self):
                return {'videos': [], 'types': [], 'slots': 0}
        monkeypatch.setattr(real, 'VideoAdapter', VideoReadStub)
        vpath = tmp_path / 'v.mp4'
        vpath.write_bytes(b'\x00\x00\x00\x18ftypmp42' + b'0' * 32)
        monkeypatch.setattr(real, 'prepare_video_material', lambda task, mat: {'item_id': task.item_id, 'source': str(vpath), 'fingerprint': mat.fingerprint, 'name': 'x.mp4', 'md5': 'a', 'size': 10})
        mod = 'video'
        item = Precheck('video', 'ready', files=[vpath], fingerprint='a' * 64)
    elif fault == 'size_chart':
        page.snapshot = {'headers': ['尺寸', '衣长'], 'rows': [['S', '60'], ['M', '62']]}
        mod = 'size_chart'
        item = Precheck('size_chart', 'ready', fingerprint='chart-fp', payload={'headers': ['尺寸', '衣长'], 'rows': [['S', '60']]})
    else:
        mod = 'images_11'
        item = material(tmp_path, 'images_11')

    plan = base_plan([mod])
    if fault == 'discount':
        plan['smart_discount'] = 'enable'
    elif fault == 'video_slot':
        plan['no_entry'] = 'abort_item'
    checks = {m: item if m == mod else Precheck(m, 'no_material') for m in MODULE_ORDER}
    with StateStore(tmp_path / 'state.sqlite3') as store:
        result = await Engine(driver, store, prechecker=lambda task: checks, sleep=offline_sleep,
                              lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs').run_batch(
                                  [Task(ITEM, tmp_path)], plan)
        assert not prep_calls
        assert page.closed
        assert store.daily_count(Engine._now if hasattr(Engine, '_now') else __import__('datetime').datetime.now().date()) == 1 or len(driver.session.opens) == 1
        row = result['items'][0]
        if fault in ('discount', 'untouched_mandatory'):
            assert row['status'] == 'attention'
        else:
            assert row['status'] == 'failed'
            assert row['systemic_failure'] is False


@pytest.mark.asyncio
async def test_strong_ledger_hit_opens_zero_preupload_tabs(tmp_path):
    driver = make_driver(tmp_path, [])
    item = material(tmp_path, 'images_11')
    name = validate_image_names(ITEM, 'images_11', item)[0]
    key = image_file_key(NEW)
    append_ledger({'type': 'file', 'status': 'ok', 'name': name, 'md5': md5_of(item.files[0]), 'url': NEW, 'via': 'response'}, driver.preupload_ledger_path)
    await driver.prepare_materials(Task(ITEM, tmp_path), {'images_11': item})
    assert driver.session.opens == []
    assert driver._preuploaded_keys == {'images_11': [key]}


@pytest.mark.asyncio
@pytest.mark.parametrize('second_miss', [False, True])
async def test_lazy_missing_preuploaded_recovery_runs_once_in_same_attempt(tmp_path, monkeypatch, second_miss):
    page1, upload_page1, recover_upload_page, page2 = BaseImagePage(), BaseImagePage(), BaseImagePage(), BaseImagePage()
    driver = make_driver(tmp_path, [page1, upload_page1, recover_upload_page, page2])
    item = material(tmp_path, 'images_11')
    expected_name = validate_image_names(ITEM, 'images_11', item)[0]
    stub_uploader(monkeypatch, {'images_11': [image_file_key(NEW)]})
    recovery_calls = []

    async def fake_prepare(self, page, item_id, materials, *, force_names=None):
        recovery_calls.append(list(force_names) if force_names else None)
        for mod_name, mat in materials.items():
            for name, src in zip(validate_image_names(item_id, mod_name, mat), mat.files):
                append_ledger({'type': 'file', 'status': 'ok', 'name': name, 'md5': md5_of(src), 'url': NEW, 'via': 'response'}, self.ledger_path)
        return {'images_11': [image_file_key(NEW)]}

    monkeypatch.setattr(real.ImagePreuploader, 'prepare', fake_prepare)
    attempts = [0]

    async def fake_upload(self):
        attempts[0] += 1
        if attempts[0] == 1 or second_miss:
            raise MissingPreuploadedError('images_11', [expected_name])
        self.page.sources['images_11'] = [NEW]
        return 1

    monkeypatch.setattr(ImagePublisherAdapter, 'upload', fake_upload)
    events = []
    checks = {m: item if m == 'images_11' else Precheck(m, 'no_material') for m in MODULE_ORDER}
    with StateStore(tmp_path / 'state.sqlite3') as store:
        result = await Engine(driver, store, prechecker=lambda task: checks, sleep=offline_sleep,
                              event_callback=events.append,
                              lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs').run_batch(
                                  [Task(ITEM, tmp_path)], base_plan(['images_11'], 'dry'))
        row = result['items'][0]
        assert row['attempts'] == 1
        assert page1.closed and page2.closed
        if second_miss:
            assert row['status'] == 'failed'
        else:
            assert row['status'] == 'dry'
        assert recovery_calls == [None, [expected_name]]
        assert len(driver.session.opens) == 4
        assert any(ev['type'] == 'material_recovery' for ev in events)


@pytest.mark.asyncio
async def test_item_failure_isolation_does_not_trip_consecutive_systemic_stop(tmp_path):
    class FaultDriver:
        is_fake = True
        async def validate_materials(self, task, materials):
            pass
        def preparation_uses_page(self, materials):
            return True
        async def prepare_materials(self, task, materials):
            if task.item_id != '1000000000003':
                raise DriverError('deterministic', '图片平台拒收 PICTURE_NOT_SAFE', module='images_11', item_failure=True)
        async def open(self, item_id):
            pass
        async def check_page(self):
            pass
        async def read_current(self, module):
            return {'count': 1}
        async def delete(self, module):
            pass
        async def add(self, module, material):
            pass
        async def verify(self, module, material):
            return True
        async def close(self):
            pass

    plan = base_plan(['images_11'], 'dry')
    plan['pacing'].update(gap_seconds=[0, 0], batch_gap_seconds=[0, 0], stop_after_consecutive_failures=2)
    tasks = [Task('100000000000' + str(i), tmp_path) for i in (1, 2, 3)]

    def prechecker(task):
        mat = Precheck('images_11', 'ready', fingerprint='fp-' + task.item_id, files=[])
        return {m: mat if m == 'images_11' else Precheck(m, 'no_material') for m in MODULE_ORDER}

    with StateStore(tmp_path / 'state.sqlite3') as store:
        result = await Engine(FaultDriver(), store, prechecker=prechecker, sleep=offline_sleep,
                              lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs').run_batch(tasks, plan)
    assert [it['status'] for it in result['items']] == ['failed', 'failed', 'dry']
    assert [it['systemic_failure'] for it in result['items']] == [False, False, False]


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['fields', 'prepare', 'resumed', 'paused_material', 'paused_page',
                                   'manual_resume', 'manual_stop', 'lost_stop', 'wrong_stop', 'thread'])
async def test_submission_boundary_with_stop_pause_and_manual_save(tmp_path, monkeypatch, phase):
    import asyncio
    import threading
    from toolbox.engine.selection import select_tasks

    monkeypatch.setattr(real_gate, 'verified_modules', lambda path=None: IMAGE_MODULES)
    page, upload_page, readback_page = ConfirmSubmitPage(), BaseImagePage(), BaseImagePage()
    driver = make_driver(tmp_path, [page, upload_page, readback_page])
    item = material(tmp_path, 'images_11')
    check_map = {m: item if m == 'images_11' else Precheck(m, 'no_material') for m in MODULE_ORDER}
    stub_uploader(monkeypatch, {'images_11': [image_file_key(NEW)]})
    uploads(monkeypatch, sources=[NEW])
    task, config = Task(ITEM, tmp_path), base_plan(['images_11'], 'confirm')
    config['retry']['max_attempts'] = 2
    runner, entered, handled = None, False, False
    original_fields, original_prepare = driver.verify_submission_fields, driver.prepare_submit
    calls = []

    async def fields():
        await original_fields()
        if phase == 'fields' and page.sources['images_11'] == [NEW]:
            runner.stop()

    async def prepare():
        nonlocal entered
        await original_prepare()
        calls.append(page.proof['token'])
        if not entered:
            entered = True
            if phase == 'prepare':
                runner.stop()
            elif phase not in ('thread', 'fields'):
                runner.pause()

    async def paced(_seconds):
        nonlocal handled
        if entered and runner._paused.is_set() and not handled:
            handled = True
            if phase.startswith('manual'):
                page.proof['clicked'] = True
            elif phase == 'lost_stop':
                page.proof = None
            elif phase == 'wrong_stop':
                page.proof['token'] = 'unknown-token'
            elif phase == 'paused_material':
                check_map['images_11'] = Precheck('images_11', 'ready', fingerprint='changed', files=item.files)
            elif phase == 'paused_page':
                page.sources['images_11'] = [OLD]
            if phase.endswith('_stop'):
                runner.stop()
            else:
                runner.resume()
        await asyncio.sleep(0)

    async def events(event):
        if event['type'] == 'resumed' and phase == 'resumed':
            await asyncio.sleep(0)
            runner.stop()

    with StateStore(tmp_path / 'state.sqlite3') as store:
        runner = Engine(driver, store, prechecker=lambda task: dict(check_map), sleep=paced,
                        event_callback=events, confirm_callback=lambda _: 'submit',
                        lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs')
        monkeypatch.setattr(driver, 'verify_submission_fields', fields)
        monkeypatch.setattr(driver, 'prepare_submit', prepare)
        worker = None
        if phase == 'thread':
            started, finished = threading.Event(), threading.Event()
            original_record = store.record_item
            def stop():
                started.set()
                runner.stop()
                finished.set()
            def record(*args, **kwargs):
                nonlocal worker
                if kwargs.get('submission_started') is True and worker is None:
                    worker = threading.Thread(target=stop)
                    worker.start()
                    assert started.wait(timeout=2)
                    assert not finished.is_set() and not runner._stopped.is_set()
                    assert ('click', '提交宝贝信息') not in page.calls
                return original_record(*args, **kwargs)
            monkeypatch.setattr(store, 'record_item', record)
        result = await runner.run_batch([task], config)
        row = store.get_run_item(result['run_id'], ITEM)
        if worker is not None:
            worker.join(2)
            assert finished.is_set()
        held = phase in ('thread', 'manual_resume', 'manual_stop', 'lost_stop', 'wrong_stop')
        clicks = page.calls.count(('click', '提交宝贝信息'))
        assert clicks == int(phase == 'thread')
        assert bool(row.get('submission_started')) == held
        assert select_tasks(store, [task], config, runner.prechecker)[0].held == held
        if phase in ('manual_resume', 'manual_stop', 'lost_stop', 'wrong_stop'):
            assert len(calls) == 1
            assert row['status'] == 'attention'
            if phase.startswith('manual'):
                assert page.proof['clicked'] and page.proof['token'] == calls[0]
        if phase in ('fields', 'prepare', 'resumed', 'manual_stop', 'lost_stop', 'wrong_stop'):
            assert result['status'] == 'stopped'
        if phase in ('paused_material', 'paused_page'):
            assert row['status'] == 'failed'


@pytest.mark.asyncio
async def test_preupload_recovery_budget_is_shared_across_outer_retry(tmp_path):
    from toolbox.engine.fake import FakeDriver

    class Driver(FakeDriver):
        supports_edit_preflight = True

        def __init__(self):
            super().__init__()
            self.add_calls = 0
            self.recovery = []
        async def preflight_item(self, task, materials, plan):
            return materials, {}

        async def add(self, module, material):
            self.add_calls += 1
            if self.add_calls == 2:
                raise DriverError('timeout', '本次选择器结果超时', module=module)
            raise MissingPreuploadedError(module, ['confirmed-missing.jpg'])
        async def recover_missing_materials(self, task, materials, names):
            self.recovery.append(list(names))

    driver = Driver()
    item = material(tmp_path, 'images_11')
    checks = {m: item if m == 'images_11' else Precheck(m, 'no_material') for m in MODULE_ORDER}
    plan = base_plan(['images_11'], 'dry')
    plan['retry']['max_attempts'] = 2
    with StateStore(tmp_path / 'state.sqlite3') as store:
        engine = Engine(driver, store, prechecker=lambda _: checks, sleep=offline_sleep,
                        lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs')
        result = await engine.run_batch([Task(ITEM, tmp_path)], plan)
        assert result['items'][0]['attempts'] == 2
        assert result['items'][0]['status'] == 'failed'
        assert not store.unresolved_submissions()
    assert driver.add_calls == 3 and driver.recovery == [['confirmed-missing.jpg']]
    assert driver.count('submit') == 0
