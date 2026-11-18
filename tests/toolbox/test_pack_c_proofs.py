"""业务事务隔离、零额外开页、真实适配只读采样；全部使用内存页面。"""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from toolbox.drivers.real import RealDriver
from toolbox.engine import FakeDriver, Fault
from toolbox.models import Precheck
from toolbox.report.baseline import _baseline_data
from .test_engine import build, store, tasks


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,stage,opens,submits', [('auto', 'readback', 2, 1), ('dry', 'dry_verify', 1, 0), ('confirm', 'readback', 2, 1)])
async def test_evidence_between_final_check_and_close_and_exactly_existing_page_count(build, store, tmp_path, mode, stage, opens, submits):
    engine, driver, plan, _ = build(mode=mode, modules=['images_34', 'sku_images', 'size_chart'], callback=lambda _: 'submit')
    outcome = await engine.run_batch(tasks(), plan)
    run_dir = Path(outcome['report_path']).parent
    proof = json.loads((run_dir / 'proofs/1000000000001/after.json').read_text())
    assert proof['stage'] == stage and proof['item_id'] == '1000000000001'
    assert set(proof['modules']) == {'images_34', 'sku_images', 'size_chart'}
    assert driver.count('open') == opens and driver.count('submit') == submits
    actions = [call['action'] for call in driver.calls]
    capture = actions.index('capture_acceptance_proof')
    assert actions[capture-1] == ('readback' if mode != 'dry' else 'verify')
    assert actions[-1] == 'close' and capture < len(actions)-1
    assert (run_dir / 'visual_report.html').is_file() and (run_dir / 'summary.png').is_file()
    assert store.list_run_items(outcome['run_id'])[0]['title'].startswith('模拟商品')
    baseline = json.loads((run_dir / 'baselines/1000000000001/images_34-1.json').read_text())
    assert baseline['data']['title'].startswith('模拟商品')


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['auto', 'dry'])
@pytest.mark.parametrize('failure', ['exception', 'timeout', 'cancelled', 'bad_result', 'write', 'event_log'])
async def test_proof_failure_is_one_nonfatal_warning_never_resubmit_or_change_state(build, store, monkeypatch, mode, failure):
    import toolbox.engine.runner as runner
    engine, driver, plan, _ = build(mode=mode, modules=['images_34'])
    async def capture(*args, **kwargs):
        if failure == 'bad_result':
            return None
        if failure == 'write':
            return {'modules': {}}
        if failure == 'cancelled':
            raise asyncio.CancelledError()
        raise TimeoutError('cookie=proof-secret https://qyapi.weixin.qq.com/send?key=short-key')
    driver.capture_acceptance_proof = capture
    if failure == 'write':
        import toolbox.gui.data_layout as layout
        monkeypatch.setattr(layout, 'atomic_json', Mock(side_effect=OSError('disk')))
    seen = []
    if failure == 'event_log':
        original = store.record_event
        def record(event):
            if event['type'] == 'proof_capture_warning':
                seen.append(event)
                raise OSError('log full')
            return original(event)
        monkeypatch.setattr(store, 'record_event', record)
    if failure == 'timeout':
        original = runner.asyncio.wait_for
        async def immediate(awaitable, timeout):
            return await original(awaitable, timeout=0.001)
        async def slow(*args, **kwargs):
            await asyncio.Event().wait()
        monkeypatch.setattr(runner.asyncio, 'wait_for', immediate)
        driver.capture_acceptance_proof = slow
    result = await engine.run_batch(tasks(), plan)
    assert result['items'][0]['status'] == ('dry' if mode == 'dry' else 'done')
    assert result['status'] == 'completed' and driver.count('submit') == (mode != 'dry')
    assert driver.count('open') == (1 if mode == 'dry' else 2)
    events = store.list_events(result['run_id'])
    warnings = [e for e in events if e['type'] == 'proof_capture_warning'] + seen
    assert len(warnings) == 1 and 'proof-secret' not in str(events) and 'short-key' not in str(events)


@pytest.mark.asyncio
@pytest.mark.parametrize('title_hook', ['missing', 'raises', 'empty'])
async def test_no_title_never_interrupts_readback(build, store, title_hook):
    engine, driver, plan, _ = build(modules=['images_34'])
    if title_hook == 'missing':
        driver.read_title = None
    elif title_hook == 'raises':
        driver.read_title = AsyncMock(side_effect=RuntimeError('title unavailable'))
    else:
        driver.read_title = AsyncMock(return_value='')
    result = await engine.run_batch(tasks(), plan)
    assert result['items'][0]['status'] == 'done' and driver.count('submit') == 1
    assert store.list_run_items(result['run_id'])[0]['title'] == ''


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', [Fault('verify', 'mismatch'), Fault('readback', 'mismatch'), Fault('submit', 'mandatory_fields')])
async def test_failed_or_unconfirmed_item_has_no_acceptance_proof(build, fault):
    engine, driver, plan, _ = build(faults=[fault], modules=['images_34'])
    result = await engine.run_batch(tasks(), plan)
    assert driver.count('capture_acceptance_proof') == 0
    assert not list(Path(result['report_path']).parent.glob('proofs/*/after.json'))


@pytest.mark.asyncio
async def test_optional_hook_absent_and_visual_export_failure_keep_excel_and_notification(build, monkeypatch):
    import toolbox.engine.runner as runner
    engine, driver, plan, _ = build(modules=['images_34'])
    driver.capture_acceptance_proof = None
    engine.notifier = Mock(send=Mock(return_value=None))
    monkeypatch.setattr(runner, 'export_visual_report', Mock(side_effect=OSError('cookie=private')))
    result = await engine.run_batch(tasks(), plan)
    assert result['items'][0]['status'] == 'done' and Path(result['report_path']).exists()
    assert result['visual_report_path'] == ''
    assert engine.notifier.send.call_args.args[0] == 'finished'


@pytest.mark.asyncio
async def test_source_thumbnail_copied_locally_not_absolute_material_path(build, tmp_path):
    from PIL import Image
    source = tmp_path / 'materials/主图3x4/first.jpg'
    source.parent.mkdir(parents=True)
    Image.new('RGB', (30, 40), 'red').save(source)
    engine, driver, plan, _ = build(modules=['images_34'], checks=lambda task: {'images_34': Precheck('images_34', 'ready', files=[source], fingerprint='new')})
    task = tasks()[0]
    task = type(task)(task.item_id, source.parent.parent)
    result = await engine.run_batch([task], plan)
    path = Path(result['visual_report_path'])
    assert (path.parent / 'proofs' / task.item_id / 'source.png').is_file()
    assert 'proofs/' + task.item_id + '/source.png' in path.read_text()
    assert str(source) not in path.read_text()


@pytest.mark.asyncio
async def test_real_title_is_read_only_and_failure_degrades_empty():
    driver = RealDriver(session=SimpleNamespace())
    driver.page = SimpleNamespace(evaluate=AsyncMock(return_value='当前商品标题'))
    assert await driver.read_title() == '当前商品标题'
    js = driver.page.evaluate.call_args.args[0]
    assert 'input.value' in js and '.click(' not in js and 'scrollIntoView' not in js
    driver.page.evaluate.side_effect = RuntimeError('offline')
    assert await driver.read_title() == ''


@pytest.mark.asyncio
@pytest.mark.parametrize('fallback', [False, True])
async def test_real_capture_uses_only_existing_page_and_known_containers(tmp_path, fallback):
    from PIL import Image
    def png(**kwargs):
        Image.new('RGB', (10, 10), 'white').save(kwargs['path'], format='PNG')
    locator = Mock()
    locator.filter.return_value = locator
    locator.count = AsyncMock(return_value=0 if fallback else 1)
    locator.is_visible = AsyncMock(return_value=True)
    locator.screenshot = AsyncMock(side_effect=png)
    page = SimpleNamespace(locator=Mock(return_value=locator), screenshot=AsyncMock(side_effect=png), evaluate=AsyncMock(return_value={'headers': ['尺寸'], 'rows': [['S']]}))
    session = SimpleNamespace(new_page=AsyncMock())
    driver = RealDriver(session=session)
    driver.page, driver.item_id = page, '1234567890123'
    driver.run_directory = tmp_path
    driver._target = Mock()
    driver.read_title = AsyncMock(return_value='线上标题')
    driver._image_snapshot = AsyncMock(return_value={'sources': ['https://img.alicdn.com/a.jpg?token=secret']})
    driver._sku_adapter = Mock(return_value=SimpleNamespace(read=AsyncMock(return_value={'images': [{'color': '白', 'url': 'https://img.alicdn.com/white.jpg'}], 'model': [{'skuPrice': '10', 'skuStock': '8'}]})))
    driver._video_adapter = Mock(return_value=SimpleNamespace(read=AsyncMock(return_value={'videos': ['123'], 'types': ['宝贝讲解'], 'filled': 1})))
    proof = await driver.capture_acceptance_proof(driver.item_id, ['images_34', 'video', 'sku_images', 'size_chart'], tmp_path / 'proofs' / driver.item_id)
    assert proof['modules']['sku_images']['protection_verified'] is True
    assert proof['modules']['sku_images']['sku_summary'] == [{'skuPrice': '10', 'skuStock': '8'}]
    assert proof['modules']['size_chart']['rows'] == [['S']]
    assert 'secret' not in str(_baseline_data(proof))
    assert len(list((tmp_path / 'proofs' / driver.item_id).glob('*.png'))) == 4
    session.new_page.assert_not_awaited()
    assert page.screenshot.await_count == (4 if fallback else 0)


@pytest.mark.asyncio
async def test_real_capture_partial_sampling_and_screenshot_failures_are_reported(tmp_path):
    driver = RealDriver(session=SimpleNamespace())
    driver.item_id, driver.run_directory = '1234567890123', tmp_path
    driver._target = Mock()
    driver.read_title = AsyncMock(return_value='')
    driver._image_snapshot = AsyncMock(side_effect=OSError('sample'))
    locator = Mock()
    locator.filter.return_value = locator
    locator.count = AsyncMock(return_value=0)
    driver.page = SimpleNamespace(locator=Mock(return_value=locator), screenshot=AsyncMock(side_effect=OSError('shot')))
    proof = await driver.capture_acceptance_proof(driver.item_id, ['images_34'], tmp_path / 'proofs' / driver.item_id)
    assert len(proof['warnings']) == 2 and proof['modules'] == {}


@pytest.mark.asyncio
async def test_invalid_unopened_item_still_retains_task_note_in_report(build, store):
    engine, driver, plan, _ = build(modules=['images_34'], checks=lambda task: {'images_34': Precheck('images_34', 'invalid')})
    task = tasks()[0]
    task = type(task)(task.item_id, task.material_dir, '素材目录对应款号甲')
    result = await engine.run_batch([task], plan)
    assert driver.count('open') == 0
    assert store.list_run_items(result['run_id'])[0]['note'] == task.note
    assert task.note in Path(result['visual_report_path']).read_text()
