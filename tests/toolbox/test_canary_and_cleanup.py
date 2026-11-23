"""巡检不改页面，清理工具只写人工核销台账。"""
import ast
from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image

from toolbox import cli
from toolbox.drivers import canary, sucai_cleanup as cleanup
from toolbox.drivers.image_adapter import append_ledger, load_ledger
from toolbox.drivers.page_ops import CAPTCHA_JS
from toolbox.engine.driver import DriverError
from toolbox.gui.shop_profiles import ShopProfiles
from toolbox.materials import precheck_task
from toolbox.models import MODULE_ORDER, Task
from toolbox.state import StateStore


ITEM = '1234567890123'
SHOP = '示例店铺'


def test_canary_has_no_mutating_actions_or_scripts():
    tree = ast.parse(Path(canary.__file__).read_text(encoding='utf8'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr not in {'click', 'fill', 'type', 'press', 'set_input_files', 'submit',
                                          'delete', 'dismiss_guides', '_open_drawer', 'ensure_login'}
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert not any(fragment in node.value for fragment in
                           ('.click(', '.remove(', '.setAttribute(', '.value =', '.value='))


class Page:
    def __init__(self, trouble=''):
        self.trouble = trouble
        self.url = ''
        self.frames = [self]
        self.close = AsyncMock()
        self.wait_for_load_state = AsyncMock()
        self.wait_for_timeout = AsyncMock()
        self.title = AsyncMock(return_value='')
        self.element = MagicMock()
        self.element.first = self.element
        self.element.locator.return_value = self.element
        self.element.count = AsyncMock(return_value=1)
        self.element.inner_text = AsyncMock(return_value='另一店' if trouble == 'shop' else SHOP)
        self.element.wait_for = AsyncMock()
        self.locator = MagicMock(return_value=self.element)
        self.get_by_text = self.locator

    async def goto(self, url, **kwargs):
        self.url = {'login': 'https://login.taobao.com', 'id': url.replace(ITEM, '999999999')}.get(self.trouble, url)

    async def evaluate(self, script, *args):
        if script == CAPTCHA_JS:
            return self.trouble == 'risk'
        if 'document.body.innerText' in script:
            return ''
        if 'window.Json' in script:
            return self.trouble != 'model'
        if script == canary.FORM_READER:
            return {'rows': [[]]}
        if 'material-video-item' in script or 'emptyVideo' in script:
            return {'slots': 1, 'filled': 0}
        if 'toolbox-smart-discount-read' in script:
            return []
        if 'drag-item' in script:
            return ['https://example.invalid/img', None]
        raise AssertionError(script)


@pytest.mark.parametrize('trouble,kind', [('', None), ('shop', 'account_mismatch'),
    ('login', 'login_expired'), ('risk', 'captcha'), ('id', 'target_mismatch'), ('model', None)])
async def test_canary_health_and_early_stop(monkeypatch, trouble, kind):
    page, library = Page(trouble), Page()
    session = SimpleNamespace(new_page=AsyncMock(side_effect=[page, library]))
    read = AsyncMock(return_value={'route': 'inline', 'colors': ['白'], 'images': ['key'], 'color_prop': '花型'})
    monkeypatch.setattr(canary.SkuImageAdapter, 'read', read)
    report = await canary.run_readonly_canary(session, ITEM, expected_shop_name=SHOP)
    page.close.assert_awaited_once()
    assert report['ok'] == (not trouble)
    if kind:
        assert report['kind'] == kind
        read.assert_not_awaited()
        assert session.new_page.await_count == 1
    else:
        assert set(report['modules']) == set(MODULE_ORDER) | {'smart_discount'}
        assert all(report['sucai'].values())
        assert report['modules']['sku_images']['property'] == '花型'
        read.assert_awaited_once_with(readonly=True)
        library.close.assert_awaited_once()
    assert ITEM in canary.format_canary_report(report)


def write_file(path, name, ts='2020-01-01', status='ok'):
    append_ledger(dict(type='file', status=status, name=name, ts=ts), path)


def test_cleanup_current_slot_retention_purge_and_reupload(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, 'default_lock_path', lambda: tmp_path / 'cleanup.lock')
    task = Task(ITEM, tmp_path / 'materials')
    images = task.material_dir / '主图1x1'
    images.mkdir(parents=True)
    Image.new('RGB', (80, 80)).save(images / '1.jpg')
    current = precheck_task(task)['images_11'].payload['names'][0]
    path = tmp_path / 'ledger.jsonl'
    old = ITEM + '_m11_01_11111111.JPG'
    last = ITEM + '_dt_01_bbbbbbbb.jpg'
    superseded = ITEM + '_dt_01_aaaaaaaa.jpg'
    recent = ITEM + '_m11_01_22222222.jpg'
    unknown_time = ITEM + '_m11_01_33333333.jpg'
    for name in (current, old, last, superseded, last, 'legacy.jpg'):
        write_file(path, name)
    write_file(path, recent, '2026-11-22')
    write_file(path, unknown_time, 'unknown')
    with StateStore(tmp_path / 'state.db') as store:
        store.upsert_task(task)
        assert not cleanup.plan_sucai_cleanup(store, path)['stale_candidates']
        for m in MODULE_ORDER:
            store.set_module(ITEM, m, 'done')
        plan = cleanup.plan_sucai_cleanup(store, path, now_dt=datetime(2026, 11, 23))
        assert set(plan['stale_candidates']) == {old, superseded}
        assert plan['groups'][ITEM + '_dt_'] == [superseded]
        assert plan['protected_summary'] == dict(current=1, last_slot_version=1, retention=2, unknown_name=1)
        before = path.read_bytes()
        with pytest.raises(ValueError, match='拒绝核销'):
            cleanup.mark_candidates_purged(store, path, [old, current], keep_days=0)
        assert path.read_bytes() == before
        assert cleanup.mark_candidates_purged(store, path, [old], keep_days=0) == [old]
        assert old not in load_ledger(path)
        write_file(path, old)
        assert old in load_ledger(path)
        with pytest.raises(DriverError, match='不能位于 scripts/'):
            cleanup.plan_sucai_cleanup(store, Path(__file__).resolve().parents[2] / 'scripts' / 'ignored.jsonl')
        (images / '1.jpg').write_bytes(b'invalid')
        assert not cleanup.plan_sucai_cleanup(store, path, keep_days=0)['stale_candidates']


@pytest.mark.parametrize('reason', ['pending', 'running', 'attention', 'missing', 'unresolved_submit'])
def test_entire_item_guard(tmp_path, reason, monkeypatch):
    p = tmp_path / 'ledger.jsonl'
    for digest in ('aaaaaaaa', 'bbbbbbbb'):
        write_file(p, f'{ITEM}_sku_01_{digest}.png')
    with StateStore(tmp_path / 'state.db') as store:
        store.upsert_task(Task(ITEM, tmp_path if reason != 'missing' else tmp_path / 'gone'))
        for module in MODULE_ORDER:
            store.set_module(ITEM, module, 'done')
        if reason == 'unresolved_submit':
            monkeypatch.setattr(store, 'unresolved_submissions', lambda: {ITEM: {}})
        elif reason == 'running':
            store.connection.execute("UPDATE modules SET status='running' WHERE item_id=?", (ITEM,))
        elif reason != 'missing':
            store.set_module(ITEM, 'sku_images', reason)
        assert cleanup.plan_sucai_cleanup(store, p, keep_days=0)['protected_summary'] == {'protected_item': 2}


@pytest.mark.parametrize('command', [['canary', ITEM], ['cleanup-images']])
def test_cli_checks_store_before_opening_browser(tmp_path, command):
    profiles = ShopProfiles(tmp_path)
    profiles.create('测试', 'one')
    profiles.bind('one', SHOP)
    path = str(profiles.directory('one') / 'state.sqlite3')
    for argv in (command, ['--db', path] + command,
                 ['--db', path] + command + ['--expected-shop-name', '错店'],
                 ['--db', str(tmp_path / 'fake/state.sqlite3')] + command + ['--expected-shop-name', SHOP]):
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert exc.value.code == 2


def test_offline_cli_uses_gui_ledger_and_exports_new_file(tmp_path, capsys):
    root = tmp_path / 'real/shops/demo'
    db = root / 'state.sqlite3'
    with StateStore(db):
        pass
    ledger = root / 'uploads/preupload_ledger.jsonl'
    first = ITEM + '_dt_01_aaaaaaaa.png'
    write_file(ledger, first)
    write_file(ledger, ITEM + '_dt_01_bbbbbbbb.png')
    report = tmp_path / 'report.json'
    argv = ['--db', str(db), 'cleanup-images', '--expected-shop-name', SHOP, '--json']
    assert cli.main(argv + ['--output', str(report)]) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(report.read_text())
    assert json.loads(report.read_text())['stale_candidates'] == [first]


@pytest.mark.parametrize('filename,expected_prefix', [
    (ITEM + '_m11_01_aaaaaaaa.jpg', ITEM + '_m11_'),
    (ITEM + '_c77523_m11_01.jpg', ITEM + '_c77523_m11_'),
])
@pytest.mark.parametrize('wrong_shop', [False, True])
async def test_verify_online_reads_only_bound_folder_and_search(monkeypatch, filename, expected_prefix, wrong_shop):
    page = Page('shop' if wrong_shop else '')
    page.main_frame = page
    page.get_by_text = MagicMock(return_value=page.element)
    page.element.is_visible = AsyncMock(return_value=True)
    page.element.nth.return_value = page.element
    page.element.get_by_text.return_value = page.element
    up = MagicMock()
    up.open_home = AsyncMock()
    up.click = AsyncMock()
    up.search_names = AsyncMock()
    evidence = MagicMock()
    evidence.__enter__.return_value.total = AsyncMock(return_value=1)
    monkeypatch.setattr(cleanup, '_SucaiUploader', lambda *a: up)
    monkeypatch.setattr(cleanup, 'QueryEvidence', lambda *a: evidence)
    session = SimpleNamespace(new_page=AsyncMock(return_value=page))
    if wrong_shop:
        with pytest.raises(DriverError, match='店铺'):
            await cleanup.verify_cleanup_online(session, [filename], expected_shop_name=SHOP)
        up.click.assert_not_awaited()
        up.search_names.assert_not_awaited()
    else:
        report = await cleanup.verify_cleanup_online(session, [filename], expected_shop_name=SHOP)
        assert report == {filename: {'visible_copies': 1, 'status': 'visible'}}
        up.click.assert_not_awaited()
        page.get_by_text.assert_any_call('自动上架', exact=True)
        page.element.get_by_text.assert_any_call(filename, exact=True)
        up.search_names.assert_awaited_once_with(expected_prefix, close_dialogs=False)
        up.upload_round.assert_not_called()
    up.detach.assert_called_once()
    page.close.assert_awaited_once()


async def test_check_shop_polls_until_non_empty():
    page = Page()
    page.element.inner_text = AsyncMock(side_effect=['', '  ', SHOP])
    assert await canary.check_shop(page, SHOP, timeout_ms=2000) == SHOP
    assert page.wait_for_timeout.await_count == 2


def test_cleanup_supports_6hex_batch_shrunk_slot_detail3_and_unregistered(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, 'default_lock_path', lambda: tmp_path / 'cleanup.lock')
    task = Task(ITEM, tmp_path / 'materials')
    images = task.material_dir / '主图1x1'
    images.mkdir(parents=True)
    for i in range(1, 4):
        Image.new('RGB', (80, 80), color=i * 40).save(images / f'{i}.jpg')
    fp_now = precheck_task(task)['images_11'].fingerprint[:6]
    fp_old = '111111' if fp_now != '111111' else '222222'
    other_item = '9876543210987'
    path = tmp_path / 'ledger.jsonl'
    current_batch = [f'{ITEM}_{fp_now}_m11_{i:02d}.jpg' for i in range(1, 4)]
    old_batch = [f'{ITEM}_{fp_old}_m11_{i:02d}.jpg' for i in range(1, 6)]
    detail_old = [f'{other_item}_aaaaaa_detail_{i:03d}.jpg' for i in range(1, 3)]
    detail_latest = [f'{other_item}_bbbbbb_detail_{i:03d}.jpg' for i in range(1, 2)]
    for name in old_batch + current_batch + detail_old + detail_latest:
        write_file(path, name)
    with StateStore(tmp_path / 'state.db') as store:
        store.upsert_task(task)
        for m in MODULE_ORDER:
            store.set_module(ITEM, m, 'done')
        plan = cleanup.plan_sucai_cleanup(store, path, keep_days=0)
        assert set(plan['stale_candidates']) == set(old_batch + detail_old)
        assert set(plan['groups'][f'{ITEM}_{fp_old}_m11_']) == set(old_batch)
        assert set(plan['groups'][f'{other_item}_aaaaaa_detail_']) == set(detail_old)
        assert plan['protected_summary'] == {'current': 3, 'last_slot_version': 1}
        with pytest.raises(ValueError, match='拒绝核销'):
            cleanup.mark_candidates_purged(store, path, [old_batch[0], current_batch[0]], keep_days=0)
        with pytest.raises(ValueError, match='拒绝核销'):
            cleanup.mark_candidates_purged(store, path, [detail_latest[0]], keep_days=0)
        purged = old_batch + [detail_old[0]]
        assert cleanup.mark_candidates_purged(store, path, purged, keep_days=0) == purged
        ledger = load_ledger(path)
        for name in purged:
            assert name not in ledger
        assert current_batch[0] in ledger and detail_latest[0] in ledger


def test_corrupt_ledger_blocks_cleanup_and_mark(tmp_path):
    path = tmp_path / 'ledger.jsonl'
    path.write_text('{"type":"file"')
    with StateStore(tmp_path / 'state.db') as store, pytest.raises(ValueError, match='损坏'):
        cleanup.plan_sucai_cleanup(store, path)
