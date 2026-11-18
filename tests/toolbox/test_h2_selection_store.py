"""共享筛选与索引查询：混合任务集、跨日和历史快照全部离线。"""
from datetime import date

import pytest

from toolbox.engine import Engine, FakeDriver
from toolbox.engine.plan import default_plan
from toolbox.gui.service import ToolboxService
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


def mixed(store, root):
    names = ('done', 'done_empty', 'empty', 'module_failed', 'item_failed', 'unknown',
             'attention', 'pending', 'changed', 'invalid')
    tasks = [Task(str(123456789000 + i), root / name, name) for i, name in enumerate(names)]
    plan = default_plan()
    plan['run_mode'] = 'dry'
    for m in MODULE_ORDER:
        plan['modules'][m]['enabled'] = m in ('images_11', 'detail')
    def check(task):
        return {m: Precheck(m, 'invalid' if task.note == 'invalid' else
                           'no_material' if task.note == 'empty' or task.note == 'done_empty' and m == 'detail'
                           else 'ready', fingerprint='current-' + m) for m in MODULE_ORDER}
    for task in tasks:
        store.upsert_task(task)
        if task.note in ('done', 'done_empty', 'changed', 'invalid'):
            for m in ('images_11', 'detail'):
                store.set_module(task.item_id, m, 'done', fingerprint=('old-' if task.note == 'changed' else 'current-') + m)
        elif task.note in ('module_failed', 'attention'):
            store.set_module(task.item_id, 'images_11', 'failed' if task.note == 'module_failed' else 'attention')
    run = store.start_run(plan)
    for name in ('item_failed', 'unknown'):
        task = next(t for t in tasks if t.note == name)
        store.record_item(run, task.item_id, 'failed', submission_started=name == 'unknown',
                          submission_resolved=False, expected_modules=[{'module':'images_11','fingerprint':'old'}])
    return tasks, plan, check


@pytest.mark.parametrize('scope', ['all', 'selected', 'failed', 'unfinished'])
@pytest.mark.asyncio
async def test_precheck_and_engine_select_identical_mixed_targets_and_open_only_runnable(tmp_path, scope):
    async def no_wait(seconds):
        pass
    with StateStore(tmp_path / 'state.sqlite3') as store:
        tasks, plan, check = mixed(store, tmp_path)
        driver = FakeDriver()
        engine = Engine(driver, store, prechecker=check, sleep=no_wait,
                        lock_path=tmp_path / 'run.lock', run_dir=tmp_path / 'runs')
        service = ToolboxService.__new__(ToolboxService)
        service._store, service._engine = store, engine
        service._validate_mode_plan = lambda p: p
        selected = [t.item_id for t in tasks if t.note in ('done_empty', 'unknown', 'pending')]
        before = service._build_precheck(plan, scope, selected)
        expected = {'all': {t.note for t in tasks}, 'selected': {'done_empty','unknown','pending'},
                    'failed': {'module_failed','item_failed','unknown','attention'},
                    'unfinished': {'module_failed','item_failed','unknown','attention','pending','changed','invalid'}}[scope]
        ids = {t.item_id for t in tasks if t.note in expected}
        assert {i['item_id'] for i in before['items']} == ids
        result = await engine.run_batch(plan=plan, scope=scope, selected_ids=selected)
        assert {i['item_id'] for i in result['items']} == ids
        assert {c['item_id'] for c in driver.calls if c['action'] == 'open'} == {
            i['item_id'] for i in before['items'] if i['status'] == 'runnable'}
        assert store.unresolved_submissions()[tasks[5].item_id]['run_id'] != result['run_id']


def test_single_queries_latest_by_run_order_and_archive_semantics(tmp_path):
    with StateStore(tmp_path / 'state.sqlite3') as store:
        tasks, plan, _ = mixed(store, tmp_path)
        a, b = tasks[:2]
        assert store.get_task(a.item_id) == a and store.get_task('999999999') is None
        first, second = store.start_run(plan), store.start_run(plan)
        # 较旧的运行晚写入、时间戳相同，仍以最新一轮为准。
        store.record_item(second, a.item_id, 'done', started_at='2026-11-15T00:00:00+00:00', reason='new')
        store.record_item(first, a.item_id, 'failed', started_at='2026-11-15T00:00:00+00:00')
        store.record_item(first, b.item_id, 'invalid')
        statements = []
        store.connection.set_trace_callback(statements.append)
        latest = store.latest_run_items()
        store.connection.set_trace_callback(None)
        assert len(statements) == 1
        assert latest[a.item_id] == store.get_run_item(second, a.item_id)
        assert latest[a.item_id]['reason'] == 'new'
        assert latest[b.item_id] == store.get_run_item(first, b.item_id)
        assert store.get_run_item(second, b.item_id) is None
        store.remove_tasks([b.item_id])
        assert store.get_task(b.item_id) is None
        assert store.latest_run_items()[b.item_id]['status'] == 'invalid'


def test_daily_count_keeps_actual_open_date_and_uses_partial_index(tmp_path):
    with StateStore(tmp_path / 'state.sqlite3') as store:
        task = Task('123456789012', tmp_path)
        store.upsert_task(task)
        plan = default_plan()
        cases = [
            ('2026-11-14T23:59:59+00:00', '2026-11-15T00:00:01+00:00', True, 'failed'),
            ('2026-11-15T23:59:59+00:00', '2026-11-16T00:00:01+00:00', True, 'done'),
            ('2026-11-15T12:00:00+00:00', None, True, 'running'),
            ('2026-11-15T12:00:00+00:00', None, False, 'skipped'),
            ('2026-11-15T12:00:00+00:00', None, 1, 'done'),
            ('2026-11-15T12:00:00+00:00', None, 'true', 'done'),
            ('2026-11-14T12:00:00+00:00', None, True, 'done'),
        ]
        for started, opened, counted, status in cases:
            run = store.start_run(plan)
            fields = dict(started_at=started, counted=counted)
            if opened is not None:
                fields['opened_at'] = opened
            store.record_item(run, task.item_id, status, **fields)
        assert store.daily_count(date(2026, 11, 14)) == 1
        assert store.daily_count('2026-11-15') == 2
        assert store.daily_count(date(2026, 11, 16)) == 1
        assert store.daily_count('2026-11-17') == 0
        statements = []
        store.connection.set_trace_callback(statements.append)
        store.daily_count('2026-11-15')
        store.connection.set_trace_callback(None)
        assert len(statements) == 1 and 'COUNT(*)' in statements[0]
        query = store.connection.execute('EXPLAIN QUERY PLAN ' + statements[0]).fetchall()
        assert any('run_items_opened_day' in row['detail'] and 'SEARCH' in row['detail'] for row in query)
