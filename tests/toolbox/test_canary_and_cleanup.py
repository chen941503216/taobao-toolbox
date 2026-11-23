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
    read = AsyncMock(return_value={
        'route': 'inline',
        'colors': ['白', '黑'],
        'images': [{'color': '白', 'key': 'O1CN01WHITE_!!1.jpg'}, {'color': '黑', 'key': None}],
        'color_prop': '花型',
    })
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
        assert report['modules']['sku_images']['rows'] == 2
        assert report['modules']['sku_images']['filled'] == 1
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
        checks = precheck_task(task)
        for m in MODULE_ORDER:
            store.set_module(ITEM, m, 'done' if checks[m].status == 'ready' else 'skipped',
                             fingerprint=checks[m].fingerprint or '')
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
        checks = precheck_task(task)
        for m in MODULE_ORDER:
            store.set_module(ITEM, m, 'done' if checks[m].status == 'ready' else 'skipped',
                             fingerprint=checks[m].fingerprint or '')
        plan = cleanup.plan_sucai_cleanup(store, path, keep_days=0)
        assert set(plan['stale_candidates']) == set(old_batch + [detail_old[0]])
        assert set(plan['groups'][f'{ITEM}_{fp_old}_m11_']) == set(old_batch)
        assert plan['groups'][f'{other_item}_aaaaaa_detail_'] == [detail_old[0]]
        assert plan['protected_summary'] == {'current': 3, 'last_slot_version': 2}
        with pytest.raises(ValueError, match='拒绝核销'):
            cleanup.mark_candidates_purged(store, path, [old_batch[0], current_batch[0]], keep_days=0)
        with pytest.raises(ValueError, match='拒绝核销'):
            cleanup.mark_candidates_purged(store, path, [detail_old[1]], keep_days=0)
        with pytest.raises(ValueError, match='拒绝核销'):
            cleanup.mark_candidates_purged(store, path, [detail_latest[0]], keep_days=0)
        purged = old_batch + [detail_old[0]]
        assert cleanup.mark_candidates_purged(store, path, purged, keep_days=0) == purged
        ledger = load_ledger(path)
        for name in purged:
            assert name not in ledger
        assert current_batch[0] in ledger and detail_latest[0] in ledger


def test_cleanup_protects_live_references_shared_assets_and_unconfirmed_slots(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, 'default_lock_path', lambda: tmp_path / 'cleanup.lock')
    task = Task(ITEM, tmp_path / 'materials')
    images = task.material_dir / '主图1x1'
    images.mkdir(parents=True)
    Image.new('RGB', (80, 80), color=(10, 20, 30)).save(images / '1.jpg')
    fp_a = precheck_task(task)['images_11'].fingerprint
    Image.new('RGB', (80, 80), color=(200, 100, 50)).save(images / '1.jpg')
    fp_b = precheck_task(task)['images_11'].fingerprint
    assert fp_a[:6] != fp_b[:6]

    a_batch = f'{ITEM}_{fp_a[:6]}_m11_01.jpg'
    a_file8 = f'{ITEM}_m11_01_11111111.jpg'
    shared_old = f'{ITEM}_111111_detail_001.jpg'
    shared_fid = f'{ITEM}_222222_detail_001.jpg'
    latest_detail = f'{ITEM}_333333_detail_001.jpg'
    b_batch = f'{ITEM}_{fp_b[:6]}_m11_01.jpg'
    other = '9876543210987'
    partial_old_1 = f'{other}_111111_m11_01.jpg'
    partial_old_2 = f'{other}_111111_m11_02.jpg'
    partial_new_1 = f'{other}_222222_m11_01.jpg'

    path = tmp_path / 'ledger.jsonl'
    shared_url = 'https://img.alicdn.com/imgextra/i1/1/O1CN01SHARED_!!1.jpg'
    append_ledger(dict(type='file', status='ok', name=a_batch, url=shared_url, fileId=9901, ts='2020-01-01'), path)
    append_ledger(dict(type='file', status='ok', name=a_file8, url='https://img.alicdn.com/imgextra/i1/1/O1CN01LIVE8_!!1.jpg', fileId=9902, ts='2020-01-01'), path)
    append_ledger(dict(type='file', status='ok', name=shared_old, url=shared_url, ts='2020-01-01'), path)
    append_ledger(dict(type='file', status='ok', name=shared_fid, fileId=9901, ts='2020-01-01'), path)
    write_file(path, latest_detail)
    append_ledger(dict(type='file', status='ok', name=b_batch, url='https://img.alicdn.com/imgextra/i1/1/O1CN01NEWB_!!1.jpg', fileId=9903, ts='2020-01-01'), path)
    for name in (partial_old_1, partial_old_2, partial_new_1):
        write_file(path, name)

    with StateStore(tmp_path / 'state.db') as store:
        store.upsert_task(task)
        for m in MODULE_ORDER:
            store.set_module(ITEM, m, 'done' if m == 'images_11' else 'skipped',
                             fingerprint=fp_a if m == 'images_11' else '')
        # 本地换成 B 图尚未提交：线上仍在用 fp_a，A 图及共享 file_key/fileId 均受保护；未登记缺槽 partial_old_2 与 latest_detail 受每槽最后版本保护。
        plan = cleanup.plan_sucai_cleanup(store, path, keep_days=0)
        assert set(plan['stale_candidates']) == {partial_old_1}
        assert plan['protected_summary']['live_reference'] == 2
        assert plan['protected_summary']['shared_asset'] == 2
        assert plan['protected_summary']['last_slot_version'] == 3

        # 一旦 B 图在状态库确认 done 且匹配本地 fp_b，旧 fp_a（未与 B 共享文件键）即可释放进候选。
        store.set_module(ITEM, 'images_11', 'done', fingerprint=fp_b)
        plan_after = cleanup.plan_sucai_cleanup(store, path, keep_days=0)
        assert {a_batch, a_file8, shared_old, shared_fid, partial_old_1} == set(plan_after['stale_candidates'])

        # 若模块为 done 但指纹为空（人工核销/旧库未知引用），整模块应被保护。
        store.set_module(ITEM, 'images_11', 'done', fingerprint='')
        plan_unknown = cleanup.plan_sucai_cleanup(store, path, keep_days=0)
        assert a_batch not in plan_unknown['stale_candidates'] and a_file8 not in plan_unknown['stale_candidates']


def test_cli_rejects_linked_profile_and_hardlinked_ledger(tmp_path, make_symlink):
    import os
    profiles = ShopProfiles(tmp_path)
    profiles.create('测试', 'one')
    profiles.bind('one', SHOP)
    profiles.create('他店', 'two')
    shop1 = profiles.directory('one')
    shop2 = profiles.directory('two')
    with StateStore(shop1 / 'state.sqlite3'):
        pass
    target_profile = shop2 / 'browser_profile'
    target_profile.mkdir(parents=True)
    make_symlink(shop1 / 'browser_profile', target_profile, target_is_directory=True)
    with pytest.raises(SystemExit) as exc:
        cli.main(['--db', str(shop1 / 'state.sqlite3'), 'canary', ITEM, '--expected-shop-name', SHOP])
    assert exc.value.code == 2

    (shop1 / 'browser_profile').unlink()
    other_ledger = shop2 / 'preupload_ledger.jsonl'
    write_file(other_ledger, f'{ITEM}_m11_01_aaaaaaaa.jpg')
    (shop1 / 'uploads').mkdir(parents=True, exist_ok=True)
    os.link(other_ledger, shop1 / 'uploads/preupload_ledger.jsonl')
    with pytest.raises(SystemExit) as exc2:
        cli.main(['--db', str(shop1 / 'state.sqlite3'), 'cleanup-images', '--expected-shop-name', SHOP])
    assert exc2.value.code == 2


async def test_canary_rejects_missing_card_tiles_and_zero_video_slots(monkeypatch):
    class EmptySlotsPage(Page):
        async def evaluate(self, script, *args):
            if 'drag-item' in script:
                return []
            if 'emptyVideo' in script:
                return {'slots': 0, 'filled': 0}
            return await super().evaluate(script, *args)

    page = EmptySlotsPage()
    session = SimpleNamespace(new_page=AsyncMock(return_value=page))
    monkeypatch.setattr(canary.SkuImageAdapter, 'read', AsyncMock(return_value={
        'route': 'inline', 'colors': ['白'], 'images': ['k'], 'color_prop': 'p-1627207',
    }))
    report = await canary.run_readonly_canary(session, ITEM, expected_shop_name=SHOP, check_sucai=False)
    assert not report['ok']
    assert not report['modules']['images_34']['ok'] and report['modules']['images_34']['slots'] == 0
    assert not report['modules']['video']['ok'] and report['modules']['video']['slots'] == 0


def test_corrupt_ledger_blocks_cleanup_and_mark(tmp_path):
    path = tmp_path / 'ledger.jsonl'
    path.write_text('{"type":"file"')
    with StateStore(tmp_path / 'state.db') as store, pytest.raises(ValueError, match='损坏'):
        cleanup.plan_sucai_cleanup(store, path)


def test_sku_partial_replace_protects_unreplaced_colors_unless_readback_proves(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, 'default_lock_path', lambda: tmp_path / 'cleanup.lock')
    task = Task(ITEM, tmp_path / 'materials')
    sku_dir = task.material_dir / 'SKU图'
    sku_dir.mkdir(parents=True)
    Image.new('RGB', (80, 80), color=(220, 40, 40)).save(sku_dir / '红色.jpg')
    fp_red = precheck_task(task)['sku_images'].fingerprint
    fp_old = '111111' if fp_red[:6] != '111111' else '222222'
    old_black = f'{ITEM}_{fp_old}_sku_01.jpg'
    old_red = f'{ITEM}_{fp_old}_sku_02.jpg'
    old_search = f'{ITEM}_sku_03_abcdef12.jpg'
    new_red = f'{ITEM}_{fp_red[:6]}_sku_01.jpg'

    path = tmp_path / 'ledger.jsonl'
    black_url = 'https://img.alicdn.com/imgextra/i1/1/O1CN01BLACK_!!1.jpg'
    append_ledger(dict(type='file', status='ok', name=old_black, url=black_url, fileId=801, ts='2020-01-01'), path)
    append_ledger(dict(type='file', status='ok', name=old_red, url='https://img.alicdn.com/imgextra/i1/1/O1CN01OLDRED_!!1.jpg', fileId=802, ts='2020-01-01'), path)
    append_ledger(dict(type='file', status='ok', name=old_search, ts='2020-01-01'), path)
    append_ledger(dict(type='file', status='ok', name=new_red, url='https://img.alicdn.com/imgextra/i1/1/O1CN01NEWRED_!!1.jpg', fileId=803, ts='2020-01-01'), path)

    with StateStore(tmp_path / 'state.db') as store:
        store.upsert_task(task)
        for m in MODULE_ORDER:
            store.set_module(ITEM, m, 'done' if m == 'sku_images' else 'skipped',
                             fingerprint=fp_red if m == 'sku_images' else '',
                             source_run_id='run-sku1' if m == 'sku_images' else '')
        # 缺 readback after.json：整个 sku_images 模块历史图保持保护。
        assert cleanup.plan_sucai_cleanup(store, path, keep_days=0)['stale_candidates'] == []

        proof_dir = tmp_path / 'runs/run-sku1/proofs' / ITEM
        proof_dir.mkdir(parents=True)
        after = proof_dir / 'after.json'
        # warnings 非空时不采用，仍保持整模块保护。
        after.write_text(json.dumps({
            'stage': 'readback', 'item_id': ITEM, 'warnings': ['incomplete'],
            'modules': {'sku_images': {'images': [{'color': '红色', 'key': 'O1CN01NEWRED_!!1.jpg'}]}},
        }), encoding='utf-8')
        assert cleanup.plan_sucai_cleanup(store, path, keep_days=0)['stale_candidates'] == []

        # 完整无告警 readback：保留仍在用的黑色旧图和无文件键副本，仅释放已被替代的旧红色图。
        after.write_text(json.dumps({
            'stage': 'readback', 'item_id': ITEM, 'warnings': [],
            'modules': {'sku_images': {'images': [
                {'color': '黑色', 'key': 'O1CN01BLACK_!!1.jpg'},
                {'color': '红色', 'key': 'O1CN01NEWRED_!!1.jpg'},
            ]}},
        }), encoding='utf-8')
        plan = cleanup.plan_sucai_cleanup(store, path, keep_days=0)
        assert plan['stale_candidates'] == [old_red]
        assert old_black not in plan['stale_candidates']
        assert old_search not in plan['stale_candidates']


def test_multicopy_name_protects_earlier_referenced_copy_from_purge(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, 'default_lock_path', lambda: tmp_path / 'cleanup.lock')
    other = '9876543210987'
    name = f'{ITEM}_m11_01_11111111.jpg'
    latest_other = f'{ITEM}_m11_01_22222222.jpg'
    path = tmp_path / 'ledger.jsonl'
    used_url = 'https://img.alicdn.com/imgextra/i1/1/O1CN01SHAREDCOPY_!!1.jpg'
    # 同名先传旧副本（被他品留底引用），后重传新副本（不同 O1CN）；按文件名核销必须拦截。
    append_ledger(dict(type='file', status='ok', name=name, url=used_url, fileId=701, ts='2020-01-01'), path)
    append_ledger(dict(type='file', status='ok', name=name, url='https://img.alicdn.com/imgextra/i1/1/O1CN01NEWER_!!1.jpg', fileId=702, ts='2020-01-01'), path)
    append_ledger(dict(type='file', status='ok', name=latest_other, url='https://img.alicdn.com/imgextra/i1/1/O1CN01LATEST_!!1.jpg', fileId=703, ts='2020-01-01'), path)

    base = tmp_path / f'runs/r1/baselines/{other}'
    base.mkdir(parents=True)
    (base / 'images_11-1.json').write_text(json.dumps({'data': {'urls': [used_url]}}), encoding='utf-8')

    with StateStore(tmp_path / 'state.db') as store:
        plan = cleanup.plan_sucai_cleanup(store, path, keep_days=0)
        assert name not in plan['stale_candidates']
        assert plan['protected_summary']['shared_asset'] == 1
        with pytest.raises(ValueError, match='拒绝核销'):
            cleanup.mark_candidates_purged(store, path, [name], keep_days=0)


def test_state_file_link_rejected_while_chromium_lock_allowed(tmp_path, make_symlink):
    import os
    from toolbox.core.browser import BrowserSession, BrowserSettings
    profiles = ShopProfiles(tmp_path)
    profiles.create('测试', 'one')
    profiles.bind('one', SHOP)
    profiles.create('他店', 'two')
    shop1 = profiles.directory('one')
    shop2 = profiles.directory('two')
    with StateStore(shop1 / 'state.sqlite3'):
        pass
    profile1 = shop1 / 'browser_profile'
    profile1.mkdir(parents=True)
    # Chromium 自身 SingletonLock 符号链接须照常放行。
    make_symlink(profile1 / 'SingletonLock', tmp_path / 'lock-target')
    foreign = shop2 / 'stolen_state.json'
    foreign.parent.mkdir(parents=True, exist_ok=True)
    foreign.write_text('{"cookies":[{"name":"sid"}]}', encoding='utf-8')
    make_symlink(profile1 / 'taobao_state.json', foreign)
    with pytest.raises(SystemExit) as exc:
        cli.main(['--db', str(shop1 / 'state.sqlite3'), 'canary', ITEM, '--expected-shop-name', SHOP])
    assert exc.value.code == 2

    (profile1 / 'taobao_state.json').unlink()
    os.link(foreign, profile1 / 'taobao_state.json')
    session = BrowserSession(BrowserSettings(), data_root=shop1)
    with pytest.raises(DriverError, match='硬链接'):
        session._validate_state_file()

    (profile1 / 'taobao_state.json').unlink()
    (profile1 / 'taobao_state.json').write_text('{"cookies":[]}', encoding='utf-8')
    session._validate_state_file()
    cli._validate_database(cli.parser().parse_args([
        '--db', str(shop1 / 'state.sqlite3'), 'canary', ITEM, '--expected-shop-name', SHOP,
    ]))


def test_cleanup_existing_output_aborts_before_marking_purged(tmp_path):
    root = tmp_path / 'real/shops/demo'
    db = root / 'state.sqlite3'
    with StateStore(db):
        pass
    ledger = root / 'uploads/preupload_ledger.jsonl'
    first = ITEM + '_dt_01_aaaaaaaa.png'
    write_file(ledger, first)
    write_file(ledger, ITEM + '_dt_01_bbbbbbbb.png')
    before = ledger.read_bytes()
    out = tmp_path / 'existing.json'
    out.write_text('keep', encoding='utf-8')
    assert cli.main(['--db', str(db), 'cleanup-images', '--expected-shop-name', SHOP,
                     '--mark-purged', first, '--output', str(out)]) == 2
    assert ledger.read_bytes() == before
    assert out.read_text(encoding='utf-8') == 'keep'


def test_sku_manual_resolve_saved_never_uses_older_run_readback(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, 'default_lock_path', lambda: tmp_path / 'cleanup.lock')
    task = Task(ITEM, tmp_path / 'materials')
    sku_dir = task.material_dir / 'SKU图'
    sku_dir.mkdir(parents=True)

    Image.new('RGB', (80, 80), color=(220, 40, 40)).save(sku_dir / '红色.jpg')
    fp_red = precheck_task(task)['sku_images'].fingerprint
    (sku_dir / '红色.jpg').unlink()
    Image.new('RGB', (80, 80), color=(20, 20, 20)).save(sku_dir / '黑色.jpg')
    fp_black = precheck_task(task)['sku_images'].fingerprint
    (sku_dir / '黑色.jpg').unlink()
    Image.new('RGB', (80, 80), color=(220, 40, 40)).save(sku_dir / '红色.jpg')
    assert precheck_task(task)['sku_images'].fingerprint == fp_red

    red_name = f'{ITEM}_{fp_red[:6]}_sku_01.jpg'
    black_name = f'{ITEM}_{fp_black[:6]}_sku_01.jpg'
    old_white = f'{ITEM}_111111_sku_01.jpg'
    ledger = tmp_path / 'ledger.jsonl'
    append_ledger(dict(type='file', status='ok', name=old_white, url='https://img.alicdn.com/imgextra/i1/1/O1CN01WHITE_!!1.jpg', fileId=901, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=red_name, url='https://img.alicdn.com/imgextra/i1/1/O1CN01RED1_!!1.jpg', fileId=902, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=black_name, url='https://img.alicdn.com/imgextra/i1/1/O1CN01BLACK2_!!1.jpg', fileId=903, ts='2020-01-01'), ledger)

    def write_after(run_id, entries):
        proof_dir = tmp_path / f'runs/{run_id}/proofs/{ITEM}'
        proof_dir.mkdir(parents=True, exist_ok=True)
        (proof_dir / 'after.json').write_text(json.dumps({
            'stage': 'readback', 'item_id': ITEM, 'warnings': [],
            'modules': {'sku_images': {'images': entries}},
        }), encoding='utf-8')

    write_after('run-1', [{'color': '白色', 'key': 'O1CN01WHITE_!!1.jpg'}, {'color': '红色', 'key': 'O1CN01RED1_!!1.jpg'}])
    write_after('run-2', [{'color': '红色', 'key': 'O1CN01RED1_!!1.jpg'}, {'color': '黑色', 'key': 'O1CN01BLACK2_!!1.jpg'}])

    with StateStore(tmp_path / 'state.db') as store:
        store.upsert_task(task)
        for rid in ('run-1', 'run-2', 'run-3'):
            store.connection.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?)",
                (rid, '2026-11-23T00:00:00+08:00', '2026-11-23T00:01:00+08:00', 'finished', '{}', '{"driver":"real"}'),
            )
        store.set_module(ITEM, 'sku_images', 'done', run_id='run-1', fingerprint=fp_red,
                         source_run_id='run-1', action='readback')
        store.set_module(ITEM, 'sku_images', 'done', run_id='run-2', fingerprint=fp_black,
                         source_run_id='run-2', action='readback')
        store.set_module(ITEM, 'sku_images', 'attention', run_id='run-3', fingerprint=fp_red,
                         source_run_id='run-3', action='readback')
        store.apply_manual_action(
            ITEM, [{'module': 'sku_images', 'fingerprint': fp_red}],
            'resolve', '后台核对已保存', outcome='saved', source_run_id='run-3',
        )
        assert store.get_module(ITEM, 'sku_images')['source_run_id'] == 'run-3'
        plan = cleanup.plan_sucai_cleanup(store, ledger, keep_days=0)
        assert black_name not in plan['stale_candidates']
        assert old_white not in plan['stale_candidates']

        # 兼容历史遗留无 source_run_id 的 resolve 行：绝不回退匹配旧批次 run-1。
        store.connection.execute(
            "UPDATE modules SET fields=? WHERE item_id=? AND module='sku_images'",
            ('{"action":"resolve","reason":"legacy"}', ITEM),
        )
        plan_legacy = cleanup.plan_sucai_cleanup(store, ledger, keep_days=0)
        assert black_name not in plan_legacy['stale_candidates']
        assert old_white not in plan_legacy['stale_candidates']


def test_fake_run_blocked_on_real_db_and_simulated_proof_rejected(tmp_path, monkeypatch):
    import asyncio
    from toolbox.engine import Engine, FakeDriver
    from toolbox.engine.plan import default_plan

    monkeypatch.setattr(cleanup, 'default_lock_path', lambda: tmp_path / 'cleanup.lock')
    shop_db = tmp_path / 'real/shops/one/state.sqlite3'
    with pytest.raises(SystemExit) as exc:
        cli.main(['--db', str(shop_db), 'run', '--mode', 'dry'])
    assert exc.value.code == 2
    assert not shop_db.exists()

    mixed_db = tmp_path / 'mixed/state.sqlite3'
    with StateStore(mixed_db) as store:
        store.connection.execute(
            "INSERT INTO runs VALUES(?,?,?,?,?,?)",
            ('run-real-0', '2026-11-23T00:00:00+08:00', '2026-11-23T00:01:00+08:00', 'completed', '{}', '{"driver":"real"}'),
        )
        store.connection.commit()
    assert cli.main(['--db', str(mixed_db), 'run', '--mode', 'dry']) == 2

    task = Task(ITEM, tmp_path / 'materials')
    sku_dir = task.material_dir / 'SKU图'
    sku_dir.mkdir(parents=True)
    Image.new('RGB', (80, 80), color=(220, 40, 40)).save(sku_dir / '红色.jpg')
    fp_red = precheck_task(task)['sku_images'].fingerprint
    fp_old = '111111' if fp_red[:6] != '111111' else '222222'
    old_black = f'{ITEM}_{fp_old}_sku_01.jpg'
    old_red = f'{ITEM}_{fp_old}_sku_02.jpg'
    new_red = f'{ITEM}_{fp_red[:6]}_sku_01.jpg'
    ledger = tmp_path / 'ledger.jsonl'
    append_ledger(dict(type='file', status='ok', name=old_black, url='https://img.alicdn.com/imgextra/i1/1/O1CN01BLACK_!!1.jpg', fileId=801, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=old_red, url='https://img.alicdn.com/imgextra/i1/1/O1CN01OLDRED_!!1.jpg', fileId=802, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=new_red, url='https://img.alicdn.com/imgextra/i1/1/O1CN01NEWRED_!!1.jpg', fileId=803, ts='2020-01-01'), ledger)

    plan = default_plan()
    plan['run_mode'] = 'auto'
    plan['modules']['sku_images']['enabled'] = True
    with StateStore(tmp_path / 'sim/state.sqlite3') as store:
        store.upsert_task(task)
        engine = Engine(FakeDriver(), store, lock_path=tmp_path / 'run.lock', run_dir=tmp_path / 'sim/runs')
        outcome = asyncio.run(engine.run_batch(plan=plan))
        fake_run_id = outcome['run_id']
        assert cleanup.plan_sucai_cleanup(store, ledger, keep_days=0)['stale_candidates'] == []

        # 即使人工篡改 runs.fields 为 real，带 simulated 或假 URL 的 after.json 也必须被拒绝。
        with store.connection:
            store.connection.execute(
                "UPDATE runs SET fields=? WHERE run_id=?",
                ('{"driver":"real"}', fake_run_id),
            )
        assert cleanup.plan_sucai_cleanup(store, ledger, keep_days=0)['stale_candidates'] == []


def test_unchanged_material_rerun_preserves_valid_sku_readback(tmp_path, monkeypatch):
    import asyncio
    from toolbox.engine import Engine, FakeDriver
    from toolbox.engine.plan import default_plan

    monkeypatch.setattr(cleanup, 'default_lock_path', lambda: tmp_path / 'cleanup.lock')

    class StubRealDriver(FakeDriver):
        is_fake = False
        implemented_modules = frozenset(('sku_images',))
        shop_name = SHOP

    task1 = Task(ITEM, tmp_path / 'materials1')
    sku1 = task1.material_dir / 'SKU图'
    sku1.mkdir(parents=True)
    Image.new('RGB', (80, 80), color=(220, 40, 40)).save(sku1 / '红色.jpg')
    fp_red = precheck_task(task1)['sku_images'].fingerprint
    fp_old = '111111' if fp_red[:6] != '111111' else '222222'
    old_black = f'{ITEM}_{fp_old}_sku_01.jpg'
    old_red = f'{ITEM}_{fp_old}_sku_02.jpg'
    new_red = f'{ITEM}_{fp_red[:6]}_sku_01.jpg'

    task2 = Task('9876543210987', tmp_path / 'materials2')
    task2.material_dir.mkdir(parents=True)

    ledger = tmp_path / 'ledger.jsonl'
    append_ledger(dict(type='file', status='ok', name=old_black, url='https://img.alicdn.com/imgextra/i1/1/O1CN01BLACK_!!1.jpg', fileId=811, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=old_red, url='https://img.alicdn.com/imgextra/i1/1/O1CN01OLDRED_!!1.jpg', fileId=812, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=new_red, url='https://img.alicdn.com/imgextra/i1/1/O1CN01NEWRED_!!1.jpg', fileId=813, ts='2020-01-01'), ledger)

    proof_dir = tmp_path / 'runs/run-real-1/proofs' / ITEM
    proof_dir.mkdir(parents=True)
    (proof_dir / 'after.json').write_text(json.dumps({
        'stage': 'readback', 'item_id': ITEM, 'warnings': [],
        'modules': {'sku_images': {'images': [
            {'color': '黑色', 'key': 'O1CN01BLACK_!!1.jpg'},
            {'color': '红色', 'key': 'O1CN01NEWRED_!!1.jpg'},
        ]}},
    }), encoding='utf-8')

    plan = default_plan()
    plan['run_mode'] = 'auto'
    for m in MODULE_ORDER:
        plan['modules'][m]['enabled'] = (m == 'sku_images')

    with StateStore(tmp_path / 'state.db') as store:
        store.upsert_task(task1)
        store.upsert_task(task2)
        with store.connection:
            store.connection.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?)",
                ('run-real-1', '2026-11-23T00:00:00+08:00', '2026-11-23T00:01:00+08:00',
                 'completed', '{}', '{"driver":"real"}'),
            )
        for m in MODULE_ORDER:
            store.set_module(
                ITEM, m, 'done' if m == 'sku_images' else 'skipped',
                **({'run_id': 'run-real-1', 'fingerprint': fp_red, 'source_run_id': 'run-real-1', 'action': 'readback'}
                   if m == 'sku_images' else {}),
            )

        # 重跑无变化：ITEM 被引擎跳过，record_item 把 run-real-1 的快照复制到 run-2。
        engine = Engine(StubRealDriver(), store, lock_path=tmp_path / 'run.lock',
                        run_dir=tmp_path / 'runs')
        res = asyncio.run(engine.run_batch(plan=plan))
        assert res['items'][0]['item_id'] == ITEM and res['items'][0]['status'] == 'skipped'

        cleanup_plan = cleanup.plan_sucai_cleanup(store, ledger, keep_days=0)
        assert cleanup_plan['stale_candidates'] == [old_red]
        assert old_black not in cleanup_plan['stale_candidates']


def test_custom_run_dir_reads_sku_proofs_and_reconciles_mark_purged(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, 'default_lock_path', lambda: tmp_path / 'cleanup.lock')
    profiles = ShopProfiles(tmp_path)
    profiles.create('测试', 'one')
    profiles.bind('one', SHOP)
    shop_dir = profiles.directory('one')
    db = shop_dir / 'state.sqlite3'

    task = Task(ITEM, tmp_path / 'materials')
    sku_dir = task.material_dir / 'SKU图'
    sku_dir.mkdir(parents=True)
    Image.new('RGB', (80, 80), color=(220, 40, 40)).save(sku_dir / '红色.jpg')
    fp_red = precheck_task(task)['sku_images'].fingerprint
    fp_old = '111111' if fp_red[:6] != '111111' else '222222'
    old_black = f'{ITEM}_{fp_old}_sku_01.jpg'
    old_red = f'{ITEM}_{fp_old}_sku_02.jpg'
    new_red = f'{ITEM}_{fp_red[:6]}_sku_01.jpg'

    custom_runs = shop_dir / 'custom_runs'
    ledger = custom_runs / 'real/preupload_ledger.jsonl'
    append_ledger(dict(type='file', status='ok', name=old_black, url='https://img.alicdn.com/imgextra/i1/1/O1CN01BLACK_!!1.jpg', fileId=821, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=old_red, url='https://img.alicdn.com/imgextra/i1/1/O1CN01OLDRED_!!1.jpg', fileId=822, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=new_red, url='https://img.alicdn.com/imgextra/i1/1/O1CN01NEWRED_!!1.jpg', fileId=823, ts='2020-01-01'), ledger)

    proof_dir = custom_runs / 'run-sku1/proofs' / ITEM
    proof_dir.mkdir(parents=True)
    (proof_dir / 'after.json').write_text(json.dumps({
        'stage': 'readback', 'item_id': ITEM, 'warnings': [],
        'modules': {'sku_images': {'images': [
            {'color': '黑色', 'key': 'O1CN01BLACK_!!1.jpg'},
            {'color': '红色', 'key': 'O1CN01NEWRED_!!1.jpg'},
        ]}},
    }), encoding='utf-8')

    with StateStore(db) as store:
        store.upsert_task(task)
        with store.connection:
            store.connection.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?)",
                ('run-sku1', '2026-11-23T00:00:00+08:00', '2026-11-23T00:01:00+08:00',
                 'completed', '{}', '{"driver":"real"}'),
            )
        for m in MODULE_ORDER:
            store.set_module(
                ITEM, m, 'done' if m == 'sku_images' else 'skipped',
                **({'run_id': 'run-sku1', 'fingerprint': fp_red, 'source_run_id': 'run-sku1', 'action': 'readback'}
                   if m == 'sku_images' else {}),
            )

    outside = tmp_path / 'outside'
    outside.mkdir()
    with pytest.raises(SystemExit) as exc:
        cli.main(['--db', str(db), 'cleanup-images', '--expected-shop-name', SHOP,
                  '--run-dir', str(outside), '--keep-days', '0'])
    assert exc.value.code == 2

    assert cli.main(['--db', str(db), 'cleanup-images', '--expected-shop-name', SHOP,
                     '--run-dir', str(custom_runs), '--keep-days', '0', '--mark-purged', old_red, '--json']) == 0
    remaining = load_ledger(ledger)
    assert old_red not in remaining and old_black in remaining and new_red in remaining


def test_case_variant_and_hardlinked_real_db_reject_fake_run_and_real_reruns_fake_done(tmp_path, monkeypatch):
    import asyncio
    import os
    from toolbox.core.paths import is_real_workspace_db
    from toolbox.engine import Engine, FakeDriver
    from toolbox.engine.plan import default_plan

    profiles = ShopProfiles(tmp_path)
    profiles.create('测试', 'one')
    profiles.bind('one', SHOP)
    shop_dir = profiles.directory('one')
    shop_db = shop_dir / 'state.sqlite3'

    task = Task(ITEM, tmp_path / 'materials')
    m11 = task.material_dir / '主图1x1'
    m11.mkdir(parents=True)
    Image.new('RGB', (80, 80), color=(30, 60, 90)).save(m11 / '1.jpg')

    with StateStore(shop_db) as store:
        store.upsert_task(task)

    assert is_real_workspace_db(tmp_path / 'REAL/SHOPS/one/state.sqlite3')
    assert is_real_workspace_db(tmp_path / 'Real/state.sqlite3')
    assert not is_real_workspace_db(tmp_path / 'fake/state.sqlite3')

    # macOS APFS/HFS+ 或 Windows NTFS 不区分大小写时，大写别名路径必须直接被 CLI 和引擎拦截。
    upper_db = tmp_path / 'REAL/SHOPS/one/state.sqlite3'
    if upper_db.exists():
        with pytest.raises(SystemExit) as exc:
            cli.main(['--db', str(upper_db), 'run', '--mode', 'auto', '--confirm-auto'])
        assert exc.value.code == 2
        with StateStore(upper_db) as store:
            with pytest.raises(ValueError, match='真实店铺状态库'):
                asyncio.run(Engine(FakeDriver(), store, lock_path=tmp_path / 'r.lock', run_dir=tmp_path / 'runs').run_batch())

    # 硬链接伪装路径指向真实店铺库，同样在写入前拦截。
    alias_db = tmp_path / 'fake_alias.sqlite3'
    os.link(shop_db, alias_db)
    with pytest.raises(SystemExit) as exc2:
        cli.main(['--db', str(alias_db), 'run', '--mode', 'auto', '--confirm-auto'])
    assert exc2.value.code == 2

    # 省略 --db 时使用默认 data_dir()/fake/state.sqlite3；若已硬链接到真实店铺库也必须被 CLI 和引擎拦截。
    default_fake_dir = tmp_path / 'fake'
    default_fake_dir.mkdir()
    os.link(shop_db, default_fake_dir / 'state.sqlite3')
    monkeypatch.setattr(cli, 'data_dir', lambda: tmp_path)
    with pytest.raises(SystemExit) as exc3:
        cli.main(['run', '--mode', 'auto', '--confirm-auto'])
    assert exc3.value.code == 2
    with StateStore(default_fake_dir / 'state.sqlite3') as fake_store:
        with pytest.raises(ValueError, match='硬链接'):
            asyncio.run(Engine(FakeDriver(), fake_store, lock_path=tmp_path / 'r_def.lock',
                               run_dir=tmp_path / 'r_def_runs').run_batch())
        assert fake_store.list_runs() == []

    # 即使历史非真实路径数据库存在假驱动 done 记录，真实驱动重跑也不得将假结果当作已完成跳过。
    class StubRealDriver(FakeDriver):
        is_fake = False
        implemented_modules = frozenset(('images_11',))
        shop_name = SHOP

    plan = default_plan()
    plan['run_mode'] = 'auto'
    for m in MODULE_ORDER:
        plan['modules'][m]['enabled'] = (m == 'images_11')

    with StateStore(tmp_path / 'mixed_nonreal/state.sqlite3') as store:
        store.upsert_task(task)
        fake_driver = FakeDriver()
        fake_res = asyncio.run(Engine(fake_driver, store, lock_path=tmp_path / 'f.lock',
                                      run_dir=tmp_path / 'f_runs').run_batch(plan=plan))
        assert fake_res['items'][0]['status'] == 'done'
        assert store.get_module(ITEM, 'images_11')['status'] == 'done'

        real_driver = StubRealDriver()
        real_res = asyncio.run(Engine(real_driver, store, lock_path=tmp_path / 'r2.lock',
                                      run_dir=tmp_path / 'r_runs').run_batch(plan=plan))
        assert real_res['items'][0]['status'] == 'done'
        assert real_driver.count('open') == 2 and real_driver.count('submit') == 1


def test_desktop_preflight_and_selfcheck_ignore_historical_fake_done(tmp_path, capsys):
    from toolbox.engine.plan import default_plan
    from toolbox.gui.presentation import filter_tasks, task_row
    from toolbox.gui.reader import GuiReader
    from toolbox.gui.service import ToolboxService
    from tests.toolbox.test_phase6a_service import RealStub, Session, cmd

    data_root = tmp_path / 'gui_data'
    shop_db = data_root / 'real/shops/default/state.sqlite3'
    task = Task(ITEM, tmp_path / 'materials')
    m11 = task.material_dir / '主图1x1'
    m11.mkdir(parents=True)
    Image.new('RGB', (80, 80), color=(30, 60, 90)).save(m11 / '1.jpg')
    fp = precheck_task(task)['images_11'].fingerprint

    # 预置一条历史遗留假驱动 done 状态，其余模块无素材。
    with StateStore(shop_db) as store:
        store.upsert_task(task)
        with store.connection:
            store.connection.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?)",
                ('run-fake-old', '2026-11-23T00:00:00+08:00', '2026-11-23T00:01:00+08:00',
                 'completed', '{}', '{"driver":"fake"}'),
            )
        for m in MODULE_ORDER:
            if m == 'images_11':
                store.set_module(ITEM, m, 'done', run_id='run-fake-old',
                                 fingerprint=fp, source_run_id='run-fake-old', action='readback')
            else:
                store.set_module(ITEM, m, 'no_material')
        store.record_item('run-fake-old', ITEM, 'done', reason='所有参与模块回读一致')

    reader = GuiReader(shop_db)
    try:
        snap = reader.snapshot()
        assert filter_tasks(
            snap['tasks'], snap['modules'], snap['latest'],
            mode='unfinished', unresolved=snap['unresolved'],
            unknown_stage=snap['unknown_stage'],
            ignored_run_ids=snap['ignored_run_ids'],
        ) == [task]
        row = task_row(task, snap['modules'], snap['latest'][0], ignored_run_ids=snap['ignored_run_ids'])
        assert row['statuses']['images_11'] == 'pending' and row['tag'] == 'pending'
        assert row['values'][-1].startswith('历史模拟（真实待跑）· ')
        detail = reader.detail(ITEM)
        assert next(m for m in detail['modules'] if m['module'] == 'images_11')['status'] == 'pending'
    finally:
        reader.close()

    assert cli.main(['--db', str(shop_db), 'status']) == 0
    assert '1:1 主图：待办' in capsys.readouterr().out

    plan = default_plan()
    plan['run_mode'] = 'dry'
    for m in MODULE_ORDER:
        plan['modules'][m]['enabled'] = (m == 'images_11')

    import asyncio as _asyncio
    async def noop_sleep(_):
        await _asyncio.sleep(0)

    service = ToolboxService(
        data_root,
        session_factory=Session,
        real_driver_factory=RealStub,
        engine_options={'lock_path': tmp_path / 'gui.lock', 'sleep': noop_sleep, 'random_uniform': lambda a, b: a},
    )
    try:
        service.ready.result(timeout=10)
        cmd(service, 'mode_switch', driver='real', confirmed=True)
        pre_unfin = cmd(service, 'precheck', plan=plan, scope='unfinished')
        pre_all = cmd(service, 'precheck', plan=plan, scope='all')
        assert pre_unfin['items'] == [{'item_id': ITEM, 'status': 'runnable', 'reason': '可以运行'}]
        assert pre_all['items'] == [{'item_id': ITEM, 'status': 'runnable', 'reason': '可以运行'}]
        assert next(m for m in pre_all['modules'] if m['item_id'] == ITEM and m['module'] == 'images_11')['status'] == 'pending'

        fut = service.submit('start', plan=plan, scope='all', precheck_token=pre_all['token'])
        events = []
        while True:
            ev = service.events.get(timeout=10)
            events.append(ev)
            if ev['type'] == 'selfcheck_confirmation':
                assert [m['module'] for m in ev['evidence']['modules']] == ['images_11']
                cmd(service, 'selfcheck_confirm', request_id=ev['request_id'], confirmed=False)
                break
            if ev['type'] in ('attention', 'run_finished'):
                raise AssertionError(f'unexpected event before selfcheck_confirmation: {events}')
        res = fut.result(timeout=10)
        assert res['status'] == 'stopped'
    finally:
        service.close().result(timeout=10)


def test_direct_shop_real_ledger_dir_reads_parent_baselines_and_sku_proofs(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, 'default_lock_path', lambda: tmp_path / 'cleanup.lock')
    profiles = ShopProfiles(tmp_path)
    profiles.create('测试', 'one')
    profiles.bind('one', SHOP)
    shop_dir = profiles.directory('one')
    db = shop_dir / 'state.sqlite3'

    task = Task(ITEM, tmp_path / 'materials')
    sku_dir = task.material_dir / 'SKU图'
    sku_dir.mkdir(parents=True)
    Image.new('RGB', (80, 80), color=(220, 40, 40)).save(sku_dir / '红色.jpg')
    fp_red = precheck_task(task)['sku_images'].fingerprint
    fp_old = '111111' if fp_red[:6] != '111111' else '222222'
    old_black = f'{ITEM}_{fp_old}_sku_01.jpg'
    old_red = f'{ITEM}_{fp_old}_sku_02.jpg'
    new_red = f'{ITEM}_{fp_red[:6]}_sku_01.jpg'
    other_item = '9876543210987'
    live_m11 = f'{other_item}_111111_m11_01.jpg'
    old_m11_superseded = f'{other_item}_000000_m11_01.jpg'

    # 模拟 `run --driver real --run-dir <shop_dir>` 布局：台账在 <shop_dir>/real，留底与证明在 <shop_dir>/<run_id>/
    ledger = shop_dir / 'real/preupload_ledger.jsonl'
    append_ledger(dict(type='file', status='ok', name=old_black, url='https://img.alicdn.com/imgextra/i1/1/O1CN01BLACK_!!1.jpg', fileId=831, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=old_red, url='https://img.alicdn.com/imgextra/i1/1/O1CN01OLDRED_!!1.jpg', fileId=832, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=new_red, url='https://img.alicdn.com/imgextra/i1/1/O1CN01NEWRED_!!1.jpg', fileId=833, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=old_m11_superseded, url='https://img.alicdn.com/imgextra/i1/1/O1CN01OLDM11_!!1.jpg', fileId=834, ts='2020-01-01'), ledger)
    append_ledger(dict(type='file', status='ok', name=live_m11, url='https://img.alicdn.com/imgextra/i1/1/O1CN01LIVEM11_!!1.jpg', fileId=835, ts='2020-01-01'), ledger)

    # 预传后未提交（0 submits）的失败留底写在 <shop_dir>/run-failed-0/baselines/
    base_dir = shop_dir / 'run-failed-0/baselines' / other_item
    base_dir.mkdir(parents=True)
    (base_dir / 'images_11-1.json').write_text(json.dumps({
        'data': {'sources': ['https://img.alicdn.com/imgextra/i1/1/O1CN01OLDM11_!!1.jpg']},
    }), encoding='utf-8')

    proof_dir = shop_dir / 'run-sku1/proofs' / ITEM
    proof_dir.mkdir(parents=True)
    (proof_dir / 'after.json').write_text(json.dumps({
        'stage': 'readback', 'item_id': ITEM, 'warnings': [],
        'modules': {'sku_images': {'images': [
            {'color': '黑色', 'key': 'O1CN01BLACK_!!1.jpg'},
            {'color': '红色', 'key': 'O1CN01NEWRED_!!1.jpg'},
        ]}},
    }), encoding='utf-8')

    with StateStore(db) as store:
        store.upsert_task(task)
        with store.connection:
            store.connection.execute(
                "INSERT INTO runs VALUES(?,?,?,?,?,?)",
                ('run-sku1', '2026-11-23T00:00:00+08:00', '2026-11-23T00:01:00+08:00',
                 'completed', '{}', '{"driver":"real"}'),
            )
        for m in MODULE_ORDER:
            store.set_module(
                ITEM, m, 'done' if m == 'sku_images' else 'skipped',
                **({'run_id': 'run-sku1', 'fingerprint': fp_red, 'source_run_id': 'run-sku1', 'action': 'readback'}
                   if m == 'sku_images' else {}),
            )

    # 直接指定 <shop_dir>/real 作为 --run-dir 时，仍须读到父目录 <shop_dir>/<run_id> 下的 baselines 与 proofs。
    assert cli.main(['--db', str(db), 'cleanup-images', '--expected-shop-name', SHOP,
                     '--run-dir', str(shop_dir / 'real'), '--keep-days', '0', '--mark-purged', old_red, '--json']) == 0
    remaining = load_ledger(ledger)
    assert old_red not in remaining
    assert old_black in remaining and new_red in remaining
    assert old_m11_superseded in remaining and live_m11 in remaining

    assert cli.main(['--db', str(db), 'cleanup-images', '--expected-shop-name', SHOP,
                     '--run-dir', str(shop_dir / 'real'), '--keep-days', '0', '--mark-purged', old_m11_superseded]) == 2

    # 深层目录（如 <shop>/operations/2026/11/archive/run-example/baselines）不论传 archive 还是 archive/real 都须受保护。
    deep_archive = shop_dir / 'operations/2026/11/archive'
    deep_ledger = deep_archive / 'real/preupload_ledger.jsonl'
    deep_old = f'{other_item}_aaaaaa_m11_01.jpg'
    deep_new = f'{other_item}_bbbbbb_m11_01.jpg'
    deep_old_url = 'https://img.alicdn.com/imgextra/i1/1/O1CN01DEEPOLD_!!1.jpg'
    append_ledger(dict(type='file', status='ok', name=deep_old, url=deep_old_url, fileId=841, ts='2020-01-01'), deep_ledger)
    append_ledger(dict(type='file', status='ok', name=deep_new, url='https://img.alicdn.com/imgextra/i1/1/O1CN01DEEPNEW_!!1.jpg', fileId=842, ts='2020-01-01'), deep_ledger)
    deep_base = deep_archive / 'run-example/baselines' / other_item
    deep_base.mkdir(parents=True)
    (deep_base / 'images_11-1.json').write_text(json.dumps({'data': {'sources': [deep_old_url]}}), encoding='utf-8')

    for rd in (deep_archive, deep_archive / 'real'):
        assert cli.main(['--db', str(db), 'cleanup-images', '--expected-shop-name', SHOP,
                         '--run-dir', str(rd), '--keep-days', '0', '--mark-purged', deep_old]) == 2
        with StateStore(db, readonly=True) as store:
            assert deep_old not in cleanup.plan_sucai_cleanup(store, deep_ledger, keep_days=0, run_dir=rd)['stale_candidates']
