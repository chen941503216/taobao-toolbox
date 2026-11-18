"""审核项 1、2、9、10、12 的回归；修复前先验证失败。"""
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from toolbox.engine import Engine, FakeDriver, Fault
from toolbox.engine.plan import default_plan
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.report import report_data
from toolbox.state import StateStore

A, B, C, D = ('1000000000001', '1000000000002', '1000000000003', '1000000000004')

@pytest.fixture
def setup(tmp_path):
    with StateStore(tmp_path / 'state.db') as store:
        def build(faults=None, check=None, driver=None, confirm=None):
            plan = default_plan()
            plan['run_mode'] = 'confirm' if confirm else 'auto'
            for m in MODULE_ORDER:
                plan['modules'][m]['enabled'] = m == 'images_11'
            now = [datetime(2026, 11, 11, 9)]
            async def sleep(seconds):
                now[0] += timedelta(seconds=seconds)
            checker = check or (lambda task: {m: Precheck(m, 'ready', files=[Path('1.jpg'), Path('2.jpg')], fingerprint='a' * 64) for m in MODULE_ORDER})
            driver = driver or FakeDriver(faults=faults)
            engine = Engine(driver, store, prechecker=checker, confirm_callback=confirm,
                            sleep=sleep, clock=lambda: now[0], random_uniform=lambda a,b:a,
                            lock_path=tmp_path/'run.lock', run_dir=tmp_path/'runs')
            return engine, driver, plan
        yield store, build


def tasks(*ids):
    return [Task(i, '.') for i in ids]

@pytest.mark.asyncio
async def test_rework1_unresolved_skip_continues_and_preserves_report(setup):
    store, build = setup
    engine, driver, plan = build([Fault('submit', 'unknown', item_id=A, commit=False)])
    first = await engine.run_batch(tasks(A, B), plan)
    assert first['status'] == 'attention' and driver.count('open', B) == 0
    second = await engine.run_batch(tasks(A, B), plan)
    assert driver.count('submit', A) == 1
    assert driver.count('submit', B) == 1
    held = second['items'][0]
    assert held['status'] == 'attention' and held['attempts'] == 0
    assert '未处理' in held['reason']
    assert store.daily_count('2026-11-11') == 2
    data = report_data(store, second['run_id'])
    assert data['item_counts']['待人工'] == 1
    assert data['items'][0]['counted'] is False

@pytest.mark.asyncio
@pytest.mark.parametrize('outcome,status', [('saved','done'), ('not_saved','pending')])
async def test_rework1_resolve_uses_original_fingerprint_and_audits(setup, outcome, status):
    store, build = setup
    engine, driver, plan = build([Fault('submit','unknown',item_id=A,commit=False)])
    old = await engine.run_batch(tasks(A), plan)
    with pytest.raises(ValueError, match='resolve|对账'):
        engine.reset(A, ['images_11'], '不能绕过')
    with pytest.raises(ValueError, match='原因'):
        engine.resolve(A, outcome, '  ')
    store.set_module(A, 'images_11', 'attention', fingerprint='b'*64)
    engine.resolve(A, outcome, '已在后台逐项核对')
    assert store.get_module(A, 'images_11')['status'] == status
    assert store.get_module(A, 'images_11')['fingerprint'] == 'a'*64
    assert any(e['type'] == 'resolve' and e['reason'] == '已在后台逐项核对' for e in store.list_events())
    assert report_data(store, old['run_id'])['details'][0]['status'] == 'attention'
    engine.reset(A, ['images_11'], '强制重新更换')
    assert store.get_module(A, 'images_11')['status'] == 'pending'
    assert any(e['type'] == 'reset' for e in store.list_events())
    await engine.run_batch(tasks(A), plan)
    assert driver.count('submit', A) == 2

@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['submit','confirm_saved'])
async def test_rework2_mandatory_rejection_continues_then_stays_held(setup, action):
    store, build = setup
    raw = '风格为必填项'
    engine, driver, plan = build([Fault(action,'mandatory_fields',item_id=A,message=raw)])
    first = await engine.run_batch(tasks(A,B), plan)
    assert driver.count('submit', A) == 1 and driver.count('submit', B) == 1
    assert store.get_module(A,'images_11')['platform_text'] == raw
    assert store.list_run_items(first['run_id'])[0]['submission_resolved'] is True
    engine.prechecker = lambda t:{m:Precheck(m,'ready',fingerprint='b'*64) for m in MODULE_ORDER}
    second = await engine.run_batch(tasks(A),plan)
    assert second['items'][0]['attempts'] == 0
    assert driver.count('submit',A) == 1
    assert store.get_module(A,'images_11')['platform_text'] == raw
    engine.resolve(A,'not_saved','平台必填项已人工处理')
    await engine.run_batch(tasks(A),plan)
    assert driver.count('submit',A) == 2

@pytest.mark.asyncio
async def test_rework2_mandatory_and_held_are_item_failures_and_queue_continues(setup):
    store, build = setup
    store.upsert_task(Task(B,'.'))
    store.set_module(B,'images_11','attention',reason='之前已拒收')
    engine, driver, plan = build([Fault('submit','mandatory_fields',item_id=A), Fault('submit','mandatory_fields',item_id=C)])
    plan['pacing']['stop_after_consecutive_failures'] = 2
    result = await engine.run_batch(tasks(A,B,C,D),plan)
    assert result['status'] == 'failed'
    assert driver.count('open', B) == 0 and driver.count('submit', D) == 1
    assert driver.count('submit', C) == 1
    assert all(not row['systemic_failure'] for row in result['items'])

@pytest.mark.asyncio
async def test_rework9_confirm_lists_materials_and_baseline_summary(setup):
    store, build = setup
    evidence = []
    class SummaryDriver(FakeDriver):
        async def read_current(self,module):
            await super().read_current(module)
            return {'image_count':5, 'image_names':['旧图.jpg'], 'cookie':'private', 'custom':{'title':'现状'}}
    engine, driver, plan = build(driver=SummaryDriver(), confirm=lambda data:(evidence.append(data) or 'skip'))
    await engine.run_batch(tasks(A),plan)
    module = evidence[0]['modules'][0]
    assert module['material_files'] == ['1.jpg','2.jpg']
    assert module['material_count'] == 2
    assert module['current_summary']['image_count'] == 5
    assert module['current_summary']['custom'] == {'title':'现状'}
    assert module['current_summary']['cookie'] == '***'
    assert json.loads(Path(module['baseline_path']).read_text(encoding='utf-8'))['data'] == module['current_summary']
    assert '旧图.jpg' not in repr(store.list_events())

@pytest.mark.asyncio
async def test_rework10_delete_rechecks_only_current_module(setup):
    _, build = setup
    class Checker:
        def __init__(self): self.full=0; self.modules=[]
        def __call__(self,task):
            self.full+=1
            return {m:Precheck(m,'ready',fingerprint='a'*64) for m in MODULE_ORDER}
        def check_module(self,task,module):
            self.modules.append(module)
            return Precheck(module,'ready',fingerprint='a'*64)
    checker = Checker()
    engine, _, plan = build(check=checker)
    for m in MODULE_ORDER: plan['modules'][m]['enabled'] = True
    await engine.run_batch(tasks(A),plan)
    assert checker.modules == list(MODULE_ORDER)
    assert checker.full == 3  # 初检、开页前、提交前

@pytest.mark.asyncio
async def test_rework12_unopened_links_never_use_daily_quota(setup):
    store, build = setup
    def check(task):
        status = {A:'invalid', B:'no_material'}.get(task.item_id,'ready')
        return {m:Precheck(m,status,fingerprint='a'*64) for m in MODULE_ORDER}
    engine, driver, plan = build(check=check)
    plan['pacing']['daily_limit'] = 1
    result = await engine.run_batch(tasks(A,B,C,D),plan)
    assert driver.count('submit', C) == 1
    assert driver.count('open',D) == 0
    assert store.daily_count('2026-11-11') == 1
    assert [r['counted'] for r in store.list_run_items(result['run_id'])] == [False,False,True,False]

@pytest.mark.asyncio
async def test_rework12_failed_open_does_not_use_quota(setup):
    store, build = setup
    engine, driver, plan = build([Fault('open','missing_item',item_id=A)])
    plan['pacing']['daily_limit'] = 1
    await engine.run_batch(tasks(A,B),plan)
    assert driver.count('submit',B) == 1
    assert store.daily_count('2026-11-11') == 1

@pytest.mark.asyncio
async def test_resolve_pre_submit_attention_does_not_reuse_older_success(setup):
    store, build = setup
    engine, driver, plan = build()
    plan['modules']['video']['enabled'] = True
    await engine.run_batch(tasks(A), plan)
    engine.prechecker = lambda t:{m:Precheck(m,'ready',fingerprint=('b' if m=='images_11' else 'a')*64) for m in MODULE_ORDER}
    driver.faults.append(Fault('read_current','captcha',module='images_11'))
    await engine.run_batch(tasks(A),plan)
    assert store.get_module(A,'images_11')['status'] == 'pending'
    with pytest.raises(ValueError, match='没有未解决提交意图或待人工模块'):
        engine.resolve(A,'saved','这次尚未提交')
    with pytest.raises(ValueError, match='没有未解决提交意图或待人工模块'):
        engine.resolve(A,'not_saved','这次尚未提交')
    assert store.get_module(A,'video')['status'] == 'done'
    assert store.get_module(A,'video')['fingerprint'] == 'a'*64
    await engine.run_batch(tasks(A),plan)
    assert store.get_module(A,'images_11')['status'] == 'done'
    assert store.get_module(A,'images_11')['fingerprint'] == 'b'*64
    assert driver.count('delete',A,'video') == 1

@pytest.mark.asyncio
async def test_pre_submit_close_error_stops_before_other_links(setup):
    _, build = setup
    engine, driver, plan = build([Fault('add','add_failed',item_id=A), Fault('close','timeout',item_id=A)])
    result = await engine.run_batch(tasks(A,B),plan)
    assert driver.count('submit',A) == 0
    assert driver.count('open',B) == driver.count('submit',B) == 0
    assert result['status'] == 'attention' and result['items'][0]['stop_batch']

@pytest.mark.asyncio
async def test_reset_done_requires_reason_and_preserves_unselected_modules(setup):
    store, build = setup
    engine, _, plan = build()
    plan['modules']['video']['enabled'] = True
    await engine.run_batch(tasks(A),plan)
    with pytest.raises(ValueError,match='原因'):
        engine.reset(A,['images_11'],' ')
    engine.reset(A,['images_11'],'指定强制重跑')
    assert store.get_module(A,'images_11')['status'] == 'pending'
    assert store.get_module(A,'video')['status'] == 'done'

@pytest.mark.asyncio
async def test_held_disabled_module_does_not_block_enabled_modules(setup):
    store, build = setup
    store.upsert_task(Task(A,'.'))
    store.set_module(A,'video','attention',reason='未启用的历史问题')
    engine, driver, plan = build()
    await engine.run_batch(tasks(A),plan)
    assert driver.count('submit',A) == 1
    assert store.get_module(A,'video')['status'] == 'attention'

@pytest.mark.asyncio
async def test_manual_resolution_is_atomic_with_event_write(setup):
    store, build = setup
    engine, _, plan = build([Fault('submit','unknown',item_id=A,commit=False)])
    await engine.run_batch(tasks(A),plan)
    store.connection.execute("CREATE TRIGGER fail_manual BEFORE INSERT ON events WHEN NEW.action='resolve' BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError,match='audit unavailable'):
        engine.resolve(A,'saved','人工确认')
    assert store.get_module(A,'images_11')['status'] == 'attention'
    assert A in store.unresolved_submissions()

@pytest.mark.asyncio
async def test_unprocessed_attention_is_explicit_in_exported_excel(setup):
    _, build = setup
    engine, _, plan = build([Fault('submit','unknown',item_id=A,commit=False)])
    await engine.run_batch(tasks(A),plan)
    second = await engine.run_batch(tasks(A),plan)
    from openpyxl import load_workbook
    book = load_workbook(second['report_path'], read_only=True)
    try:
        rows = list(book['失败'].values)
        held = [r for r in rows if r[0] == A and r[1] == '链接级检查']
        assert len(held) == 1 and '未处理' in held[0][3] and held[0][9] == 0
    finally:
        book.close()
