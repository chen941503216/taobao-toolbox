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


@pytest.mark.asyncio
async def test_resolve_rejects_mismatched_expected_run_id_and_preserves_newer_batch(setup):
    store, build = setup
    engine1, _, plan1 = build([Fault('submit', 'unknown', item_id=A, commit=False)])
    r1 = await engine1.run_batch(tasks(A), plan1)
    engine1.resolve(A, 'not_saved', '先记为未保存退回待办', expected_run_id=r1['run_id'])

    engine2, _, plan2 = build([Fault('submit', 'unknown', item_id=A, commit=False)])
    r2 = await engine2.run_batch(tasks(A), plan2)
    assert r2['run_id'] != r1['run_id'] and A in store.unresolved_submissions()

    with pytest.raises(ValueError, match='待核查批次已变更'):
        engine2.resolve(A, 'saved', '误从旧窗口提交结论', expected_run_id=r1['run_id'])
    assert store.unresolved_submissions()[A]['run_id'] == r2['run_id']

    engine2.resolve(A, 'saved', '核对确认批次2已生效', expected_run_id=r2['run_id'])
    assert A not in store.unresolved_submissions()


@pytest.mark.asyncio
async def test_partial_reset_after_mandatory_rejection_preserves_full_batch_modules_in_target_and_reader(setup):
    from toolbox.gui.reader import GuiReader
    store, build = setup
    engine, _, plan = build([Fault('submit', 'mandatory_fields', item_id=A, message='缺必填属性')])
    plan['modules']['video']['enabled'] = True
    rejected = await engine.run_batch(tasks(A), plan)

    # 先只重置其中一个模块，另一个模块仍处于 attention
    engine.reset(A, ['video'], '先单独重置视频')
    assert store.get_module(A, 'video')['status'] == 'pending'
    assert store.get_module(A, 'images_11')['status'] == 'attention'

    target = store.resolve_target(A)
    assert target is not None
    assert target['run_id'] == rejected['run_id']
    assert target['module_names'] == ['images_11', 'video']
    assert target['can_save'] is True

    reader = GuiReader(store.path)
    try:
        snap = reader.snapshot()
        assert snap['resolve_targets'][A] == target
    finally:
        reader.close()

    engine.resolve(A, 'saved', '已核对原批次全部模块生效', expected_run_id=target['run_id'])
    assert store.get_module(A, 'images_11')['status'] == 'done'
    assert store.get_module(A, 'video')['status'] == 'done'


@pytest.mark.asyncio
async def test_resolve_target_rejects_missing_fingerprints_and_unattributed_mixed_modules(setup):
    store, build = setup
    engine, _, _ = build()
    store.upsert_task(Task(A, '.'))
    run_id = store.start_run(default_plan())
    store.record_item(
        run_id, A, 'attention', submission_started=True, submission_resolved=False,
        expected_modules=[{'module': 'images_11'}],
    )
    store.set_module(A, 'images_11', 'attention', reason='无指纹记录')
    target_no_fp = store.resolve_target(A)
    assert target_no_fp is not None
    assert target_no_fp['can_save'] is False
    with pytest.raises(ValueError, match='期望指纹'):
        engine.resolve(A, 'saved', '不能放行无指纹', expected_run_id=run_id)
    engine.resolve(A, 'not_saved', '缺指纹仅可退回未保存', expected_run_id=run_id)

    # 同一链接既有 run-a 待人工模块又有无 source_run_id 的待人工模块时，不能归入 run-a
    store.upsert_task(Task(B, '.'))
    store.set_module(B, 'images_11', 'attention', reason='批次A拒收', source_run_id=run_id)
    store.set_module(B, 'video', 'attention', reason='无来源手动待人工')
    mixed_target = store.resolve_target(B)
    assert mixed_target is not None
    assert mixed_target['run_id'] is None
    assert mixed_target['can_save'] is False

    # 历史混合 expected_modules 数组（带指纹字典 + 纯模块名字符串）必须保留全部模块并禁用 saved
    store.upsert_task(Task(C, '.'))
    mixed_run = store.start_run(default_plan())
    store.record_item(
        mixed_run, C, 'attention', submission_started=True, submission_resolved=False,
        expected_modules=[{'module': 'images_11', 'fingerprint': 'a' * 64}, 'detail'],
    )
    store.set_module(C, 'images_11', 'attention', reason='回读待确认', source_run_id=mixed_run, fingerprint='a' * 64)
    store.set_module(C, 'detail', 'attention', reason='回读待确认', source_run_id=mixed_run, fingerprint='b' * 64)
    mixed_arr_target = store.resolve_target(C)
    assert mixed_arr_target['module_names'] == ['images_11', 'detail']
    assert mixed_arr_target['can_save'] is False
    with pytest.raises(ValueError, match='期望指纹'):
        engine.resolve(C, 'saved', '混合格式缺少全部指纹', expected_run_id=mixed_run)
    resolved_res = engine.resolve(C, 'not_saved', '按两模块一并退回未保存', expected_run_id=mixed_run)
    assert set(resolved_res['modules']) == {'images_11', 'detail'}
    assert store.get_module(C, 'images_11')['status'] == 'pending'
    assert store.get_module(C, 'detail')['status'] == 'pending'


@pytest.mark.asyncio
async def test_unknown_stage_attention_persists_across_skip_runs_and_blocks_reset_save_and_rerun(setup):
    from toolbox.engine.selection import select_tasks
    from toolbox.gui.presentation import attention_rows
    from toolbox.gui.reader import GuiReader

    store, build = setup
    engine, driver, plan = build()
    store.upsert_task(Task(A, '.'))
    store.upsert_task(Task(B, '.'))
    for item_id in (A, B):
        store.set_module(item_id, 'images_11', 'done', fingerprint='a' * 64)

    # A 只有历史阶段未明告警且无待人工模块；B 有阶段未明告警 + 恰好匹配旧拒绝批次完整指纹的待人工模块
    old_rejected_b = store.start_run(default_plan())
    store.record_item(
        old_rejected_b, B, 'attention', submission_started=True, submission_resolved=True,
        expected_modules=[{'module': 'images_11', 'fingerprint': 'a' * 64}],
    )
    unk_run = store.start_run(default_plan())
    store.record_item(unk_run, A, 'attention', error_type='captcha', reason='历史缺阶段告警A')
    store.record_item(unk_run, B, 'attention', error_type='captcha', reason='历史缺阶段告警B')
    store.set_module(B, 'images_11', 'attention', reason='旧拒收模块', source_run_id=old_rejected_b, fingerprint='a' * 64)

    # 未核销前，A（哪怕无待人工模块且已完成模块齐全）也必须在 unfinished 筛选中被挂起且不得开页
    pre_sel = select_tasks(store, tasks(A, B), plan, engine.prechecker, scope='unfinished')
    assert [s.task.item_id for s in pre_sel] == [A, B]
    assert all(s.held and s.status == 'skipped' for s in pre_sel)
    with pytest.raises(ValueError, match='阶段未明'):
        store.remove_tasks([A])

    # 连续跑下一批产生 _skip_attention 占位记录后，持久化门禁与界面 stage_unknown 仍保留，且禁止 reset 与 saved
    skip_run = await engine.run_batch(tasks(A, B), plan)
    assert driver.count('open', A) == 0 and driver.count('open', B) == 0
    assert set(store.unknown_stage_attentions()) == {A, B}
    target_b = store.resolve_target(B)
    assert target_b['stage_unknown'] is True and target_b['can_save'] is False and target_b['run_id'] == unk_run
    with pytest.raises(ValueError, match='阶段未明'):
        engine.reset(B, ['images_11'], '试图绕过重置')
    with pytest.raises(ValueError, match='不能登记 saved'):
        engine.resolve(B, 'saved', '试图按旧指纹保存', expected_run_id=unk_run)

    reader = GuiReader(store.path)
    try:
        snap = reader.snapshot()
        assert set(snap['unknown_stage']) == {A, B}
        rows = {
            r['item_id']: r for r in attention_rows(
                snap['tasks'], snap['modules'], snap['latest'], snap['unresolved'],
                resolve_targets=snap['resolve_targets'], unknown_stage=snap['unknown_stage'],
            )
        }
        assert rows[A]['stage_unknown'] is True and rows[A]['source_run_id'] == unk_run
        assert rows[B]['stage_unknown'] is True and rows[B]['can_save'] is False
    finally:
        reader.close()

    # 明确按原 unk_run 核销「未保存」后，才真正解除门禁并恢复正常运行
    engine.resolve(A, 'not_saved', '千牛核对确认未生效', expected_run_id=unk_run)
    engine.resolve(B, 'not_saved', '千牛核对确认未生效', expected_run_id=unk_run)
    assert store.unknown_stage_attentions() == {}
    after_res = await engine.run_batch(tasks(B), plan)
    assert driver.count('open', B) == 2  # 编辑与回读各开一次
    assert skip_run['run_id'] != after_res['run_id']


@pytest.mark.asyncio
async def test_skip_attention_interrupted_on_emit_preserves_unknown_stage_gate(setup):
    import asyncio
    from toolbox.engine.selection import select_tasks

    store, build = setup
    engine, _, plan = build()
    store.upsert_task(Task(A, '.'))
    store.set_module(A, 'images_11', 'done', fingerprint='a' * 64)
    unk_run = store.start_run(default_plan())
    store.record_item(unk_run, A, 'attention', error_type='captcha', reason='历史缺阶段告警')

    def cancel_on_skip(event):
        if event.get('type') == 'item_skipped' and event.get('item_id') == A:
            raise asyncio.CancelledError()

    engine.event_callback = cancel_on_skip
    with pytest.raises(asyncio.CancelledError):
        await engine.run_batch(tasks(A), plan)

    assert A in store.unknown_stage_attentions()
    target = store.resolve_target(A)
    assert target is not None and target['stage_unknown'] is True and target['run_id'] == unk_run
    sel = select_tasks(store, tasks(A), plan, engine.prechecker, scope='unfinished')
    assert [s.task.item_id for s in sel] == [A]
    assert sel[0].held and sel[0].status == 'skipped'


@pytest.mark.asyncio
async def test_direct_resolve_unknown_stage_without_skip_run_clears_presentation_and_filter(setup):
    from toolbox.gui.presentation import attention_rows, filter_tasks, task_row
    from toolbox.gui.reader import GuiReader

    store, build = setup
    engine, _, _ = build()
    store.upsert_task(Task(A, '.'))
    store.set_module(A, 'images_11', 'done', fingerprint='a' * 64)
    unk_run = store.start_run(default_plan())
    store.record_item(unk_run, A, 'attention', error_type='captcha', reason='无待人工模块的缺阶段告警')

    engine.resolve(A, 'not_saved', '直接按原批次核销未保存', expected_run_id=unk_run)
    assert store.unknown_stage_attentions() == {}
    assert store.resolve_target(A) is None

    reader = GuiReader(store.path)
    try:
        snap = reader.snapshot()
        assert snap['unknown_stage'] == {}
        assert snap['resolve_targets'] == {}
        assert attention_rows(
            snap['tasks'], snap['modules'], snap['latest'], snap['unresolved'],
            resolve_targets=snap['resolve_targets'], unknown_stage=snap['unknown_stage'],
        ) == []
        assert filter_tasks(
            snap['tasks'], snap['modules'], snap['latest'], mode='attention',
            unresolved=snap['unresolved'], unknown_stage=snap['unknown_stage'],
        ) == []
        latest_a = next(row for row in snap['latest'] if row['item_id'] == A)
        assert task_row(snap['tasks'][0], snap['modules'], latest_a, stage_unknown=(A in snap['unknown_stage']))['tag'] != 'attention'
    finally:
        reader.close()


@pytest.mark.asyncio
async def test_run_batch_skips_historical_expected_modules_formats_without_crash_or_reset_hint(setup):
    from toolbox.engine.selection import select_tasks

    store, build = setup
    engine, driver, plan = build()
    for item_id in (A, B, C, D):
        store.upsert_task(Task(item_id, '.'))

    run_a = store.start_run(default_plan())
    store.record_item(
        run_a, A, 'attention', submission_started=True, submission_resolved=False,
        expected_modules=[{'module': 'images_11', 'fingerprint': 'abc'}, 'detail'],
    )
    run_b = store.start_run(default_plan())
    store.record_item(
        run_b, B, 'attention', submission_started=True, submission_resolved=False,
        expected_modules={'images_11': 'fp_b'},
    )
    run_c = store.start_run(default_plan())
    store.record_item(
        run_c, C, 'attention', submission_started=True, submission_resolved=False,
        expected_modules=[{'module': 'images_11'}],
    )

    sel = {s.task.item_id: s for s in select_tasks(store, tasks(A, B, C, D), plan, engine.prechecker)}
    for item_id in (A, B, C):
        assert sel[item_id].held and sel[item_id].status == 'skipped'
        assert '不能直接重置' in sel[item_id].reason and '或重置' not in sel[item_id].reason

    with pytest.raises(ValueError) as exc_info:
        engine.resolve(C, 'saved', '不能放行无指纹', expected_run_id=run_c)
    assert '期望指纹' in str(exc_info.value)
    assert '禁止直接重置' in str(exc_info.value) and '或 reset' not in str(exc_info.value)

    res = await engine.run_batch(tasks(A, B, C, D), plan)
    by_id = {row['item_id']: row for row in res['items']}
    assert by_id[A]['status'] == 'attention' and by_id[A]['attempts'] == 0
    assert by_id[B]['status'] == 'attention' and by_id[B]['attempts'] == 0
    assert by_id[C]['status'] == 'attention' and by_id[C]['attempts'] == 0
    assert by_id[D]['status'] == 'done' and driver.count('submit', D) == 1

    assert store.get_module(A, 'images_11')['status'] == 'attention'
    assert store.get_module(A, 'images_11')['source_run_id'] == run_a
    assert store.get_module(A, 'detail')['status'] == 'attention'
    assert store.get_module(A, 'detail')['source_run_id'] == run_a
    assert store.get_module(B, 'images_11')['status'] == 'attention'
    assert store.get_module(B, 'images_11')['fingerprint'] == 'fp_b'
    assert store.get_module(B, 'images_11')['source_run_id'] == run_b
    assert store.get_module(C, 'images_11')['status'] == 'attention'
    assert store.get_module(C, 'images_11')['source_run_id'] == run_c

    assert store.resolve_target(A)['can_save'] is False
    assert store.resolve_target(B)['can_save'] is True
    assert store.resolve_target(C)['can_save'] is False


@pytest.mark.asyncio
async def test_legacy_interrupted_skip_placeholder_preserves_unknown_stage_gate_and_real_run_still_clears(setup):
    from toolbox.engine.selection import select_tasks

    store, build = setup
    engine, _, plan = build()
    store.upsert_task(Task(A, '.', note='重要说明'))
    store.upsert_task(Task(B, '.'))
    store.set_module(A, 'images_11', 'attention', reason='旧模块挂起', fingerprint='a' * 64)
    store.set_module(B, 'images_11', 'done', fingerprint='b' * 64)

    unk_run_a = store.start_run(default_plan())
    store.record_item(unk_run_a, A, 'attention', error_type='captcha', reason='历史缺阶段告警')
    # 模拟旧版 _skip_attention() 落库后、_finish_item() 前中断留下的裸占位记录（缺少 unprocessed 字段）
    legacy_skip_run = store.start_run(default_plan())
    store.record_item(legacy_skip_run, A, 'attention', started_at='2026-11-11T09:05:00', counted=False, note='重要说明')

    assert A in store.unknown_stage_attentions()
    assert store.unknown_stage_attentions()[A]['run_id'] == unk_run_a
    target_a = store.resolve_target(A)
    assert target_a is not None
    assert target_a['stage_unknown'] is True
    assert target_a['can_save'] is False
    assert target_a['run_id'] == unk_run_a

    with pytest.raises(ValueError, match='阶段未明'):
        engine.reset(A, ['images_11'], '试图绕过阶段未明')

    sel_a = select_tasks(store, tasks(A), plan, engine.prechecker, scope='unfinished')
    assert [s.task.item_id for s in sel_a] == [A]
    assert sel_a[0].held and sel_a[0].status == 'skipped'

    # 真实完成的后续运行记录仍正常清除 B 的 stage_unknown 挂起
    unk_run_b = store.start_run(default_plan())
    store.record_item(unk_run_b, B, 'attention', error_type='captcha', reason='B历史缺阶段')
    real_done_run = store.start_run(default_plan())
    store.record_item(real_done_run, B, 'done', started_at='2026-11-11T09:06:00', finished_at='2026-11-11T09:07:00', counted=False, attempts=1, reason='后续完成')
    assert B not in store.unknown_stage_attentions()


@pytest.mark.asyncio
async def test_whitespace_expected_fingerprint_normalizes_empty_and_preserves_prior_module_fingerprint(setup):
    from toolbox.models import parse_expected_modules

    assert parse_expected_modules({'images_11': '   '}) == ([{'module': 'images_11', 'fingerprint': ''}], False)
    assert parse_expected_modules([{'module': 'images_11', 'fingerprint': '   '}]) == ([{'module': 'images_11', 'fingerprint': ''}], False)

    store, build = setup
    engine, _, plan = build()
    store.upsert_task(Task(A, '.'))
    store.upsert_task(Task(B, '.'))
    store.set_module(A, 'images_11', 'pending', fingerprint='e' * 64)
    store.set_module(B, 'images_11', 'pending', fingerprint='f' * 64)

    run_a = store.start_run(default_plan())
    store.record_item(
        run_a, A, 'attention', submission_started=True, submission_resolved=False,
        expected_modules=[{'module': 'images_11', 'fingerprint': '   '}],
    )
    run_b = store.start_run(default_plan())
    store.record_item(
        run_b, B, 'attention', submission_started=True, submission_resolved=False,
        expected_modules={'images_11': '   '},
    )

    await engine.run_batch(tasks(A, B), plan)
    mod_a = store.get_module(A, 'images_11')
    mod_b = store.get_module(B, 'images_11')
    assert mod_a['status'] == 'attention' and mod_a['fingerprint'] == 'e' * 64
    assert mod_b['status'] == 'attention' and mod_b['fingerprint'] == 'f' * 64
    assert store.resolve_target(A)['can_save'] is False
    assert store.resolve_target(B)['can_save'] is False


@pytest.mark.asyncio
async def test_pre_submit_mandatory_fields_records_submission_started_false_and_preserves_runnable(setup):
    from toolbox.engine.driver import DriverError
    from toolbox.engine.selection import select_tasks
    from toolbox.gui.presentation import attention_rows

    store, build = setup
    engine, driver, plan = build()
    emitted = []
    engine.event_callback = lambda ev: emitted.append(ev)

    async def fail_mandatory():
        raise DriverError('mandatory_fields', '风格为必填项')

    driver.verify_submission_fields = fail_mandatory
    res = await engine.run_batch(tasks(A), plan)
    assert res['status'] == 'failed' and res['items'][0]['status'] == 'attention'
    assert driver.count('submit', A) == 0

    att_events = [ev for ev in emitted if ev.get('type') == 'attention']
    assert len(att_events) == 1
    assert att_events[0]['error_type'] == 'mandatory_fields'
    assert att_events[0]['submission_started'] is False

    latest_a = store.latest_run_items()[A]
    assert latest_a['status'] == 'attention'
    assert latest_a['error_type'] == 'mandatory_fields'
    assert latest_a['submission_started'] is False
    assert store.unresolved_submissions() == {}
    assert store.unknown_stage_attentions() == {}

    sel = select_tasks(store, tasks(A), plan, engine.prechecker)
    assert len(sel) == 1 and sel[0].held is False and sel[0].status == 'runnable'

    rows = attention_rows(store.list_tasks(), store.list_modules(), [latest_a], unresolved={})
    assert len(rows) == 1
    assert rows[0]['pre_submit'] is True
    assert rows[0]['error_type'] == 'mandatory_fields'
    assert '风格为必填项' in rows[0]['platform_text']
    assert '必填项' in rows[0]['guidance']
