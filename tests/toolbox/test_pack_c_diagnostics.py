"""诊断白名单、重建脱敏、尺码隐私、符号/硬链接及原子写入。"""
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image, PngImagePlugin
from openpyxl import load_workbook

from toolbox.report.diagnostics import export_diagnostic_bundle
from toolbox.state import StateStore
from toolbox.gui.data_layout import atomic_json
from .test_pack_c_visual import visual_run, ITEM


def contents(bundle):
    with ZipFile(bundle) as archive:
        assert archive.testzip() is None
        return {name: archive.read(name) for name in archive.namelist()}


def readable_bytes(files):
    result = b''.join(files.values())
    for name, value in files.items():
        if name.endswith('.xlsx'):
            with ZipFile(BytesIO(value)) as book:
                result += b''.join(book.read(entry) for entry in book.namelist())
    return result


def enable_pixels(store, run_id):
    # 只改离线夹具的方案快照，构建无尺码模块的独立运行场景。
    run = store.get_run(run_id)
    run['plan']['modules']['size_chart']['enabled'] = False
    with store.connection:
        store.connection.execute('UPDATE runs SET plan=? WHERE run_id=?', (json.dumps(run['plan']), run_id))


def test_complete_structure_rebuilds_report_and_omits_all_secrets_and_private_assets(visual_run, tmp_path):
    store, run_id, run_dir, _ = visual_run
    enable_pixels(store, run_id)
    root = store.path.parent
    for relative in ('browser_profile/Cookies', 'browser_profile/Local Storage/value', 'taobao_state.json', 'settings.json', 'uploads/original.jpg', 'runs/' + run_id + '/preupload-staging/raw.jpg', 'runs/' + run_id + '/proofs/' + ITEM + '/taobao_state.json'):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('PRIVATE-BROWSER-CONTENT')
    for name in ('visual_report.html', 'report.xlsx'):
        (run_dir / name).write_text('RAW-WEBHOOK-CONTENT')
    store.record_event({'type': 'test', 'run_id': run_id, 'cookie': 'COOKIE-SECRET', 'url': 'https://qyapi.weixin.qq.com/send?key=short-key&sign=sign-key', 'message': 'password=PASSWORD-SECRET', 'rows': [['RAW-SIZE-CELLS']], 'screenshot_path': 'https://oapi.dingtalk.com/x?access_token=path-secret'})
    meta = PngImagePlugin.PngInfo()
    meta.add_text('Cookie', 'PNG-METADATA-SECRET')
    Image.new('RGB', (20, 20)).save(run_dir / 'proofs' / ITEM / 'media.png', pnginfo=meta)
    bundle = export_diagnostic_bundle(store, root, tmp_path / 'result.zip')
    files = contents(bundle)
    prefix = 'runs/' + run_id + '/'
    assert {'manifest.json', 'events.json', 'run_summary.json', prefix + 'report.xlsx', prefix + 'visual_report.html', prefix + 'summary.png', prefix + 'proofs/' + ITEM + '/media.png'} <= set(files)
    payload = readable_bytes(files)
    for secret in ('PRIVATE-BROWSER-CONTENT', 'RAW-WEBHOOK-CONTENT', 'COOKIE-SECRET', 'short-key', 'sign-key', 'PASSWORD-SECRET', 'RAW-SIZE-CELLS', 'PNG-METADATA-SECRET', 'path-secret'):
        assert secret.encode() not in payload
    assert not any('browser_profile' in name or name.endswith('after.json') or 'baselines' in name or 'preupload' in name or name.endswith('size_chart.png') for name in files)
    assert json.loads(files['manifest.json'])['mode'] == 'fake'
    with Image.open(BytesIO(files[prefix + 'proofs/' + ITEM + '/media.png'])) as image:
        assert image.info == {}
    book = load_workbook(BytesIO(files[prefix + 'report.xlsx']))
    assert book.sheetnames == ['汇总', '明细', '失败']
    book.close()


def test_raw_size_data_kept_locally_but_not_in_zip_or_screenshots(visual_run, tmp_path):
    store, run_id, run_dir, after = visual_run
    after['modules']['size_chart']['rows'] = [['S', 'RAW-SIZE-PRIVATE-998877']]
    atomic_json(run_dir / 'proofs' / ITEM / 'after.json', after)
    bundle = export_diagnostic_bundle(store, store.path.parent, tmp_path / 'private.zip')
    files = contents(bundle)
    assert b'RAW-SIZE-PRIVATE-998877' not in readable_bytes(files)
    assert not any('/proofs/' in name or '/shots/' in name for name in files)
    assert json.loads(files['manifest.json'])['screenshots_omitted_for_size_privacy'] is True
    assert 'RAW-SIZE-PRIVATE-998877' in (run_dir / 'proofs' / ITEM / 'after.json').read_text()


def test_empty_space_export_has_environment_and_empty_state(tmp_path):
    root = tmp_path / 'fake'
    with StateStore(root / 'state.sqlite3') as store:
        bundle = export_diagnostic_bundle(store, root, tmp_path / 'empty.zip')
    files = contents(bundle)
    assert set(files) == {'manifest.json', 'events.json', 'run_summary.json'}
    manifest = json.loads(files['manifest.json'])
    assert manifest['run_id'] is None and manifest['python_version'] and manifest['operating_system']
    assert json.loads(files['events.json']) == []
    assert json.loads(files['run_summary.json'])['run'] is None


@pytest.mark.parametrize('count', [0, 1, 3])
def test_recent_event_limit_and_default_latest_run(visual_run, tmp_path, count):
    store, run_id, directory, _ = visual_run
    for index in range(5):
        store.record_event({'type': 'test', 'run_id': run_id, 'message': 'event ' + str(index)})
    files = contents(export_diagnostic_bundle(store, store.path.parent, tmp_path / 'limit.zip', max_recent_events=count))
    events = json.loads(files['events.json'])
    assert len(events) == count
    assert not events or events[-1]['message'] == 'event 4'
    assert json.loads(files['manifest.json'])['run_id'] == run_id


def test_explicit_run_filters_other_runs_and_archived_tasks(visual_run, tmp_path):
    store, run_id, directory, _ = visual_run
    later = store.start_run(store.get_run(run_id)['plan'])
    store.record_event({'type': 'test', 'run_id': later, 'message': 'OTHER-RUN'})
    files = contents(export_diagnostic_bundle(store, store.path.parent, tmp_path / 'chosen.zip', run_id=run_id))
    assert b'OTHER-RUN' not in readable_bytes(files)
    assert json.loads(files['manifest.json'])['run_id'] == run_id


@pytest.mark.parametrize('relative', ['proofs', 'shots', 'proofs/' + ITEM, 'shots/' + ITEM, 'proofs/' + ITEM + '/media.png', 'report.xlsx', 'visual_report.html', 'summary.png'])
def test_input_symlinks_are_rejected_not_followed(visual_run, tmp_path, make_symlink, relative):
    import shutil
    store, run_id, directory, _ = visual_run
    path = directory / relative
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    external = tmp_path / 'external'
    is_dir = relative in ('proofs', 'shots', 'proofs/' + ITEM, 'shots/' + ITEM)
    if is_dir:
        external.mkdir(exist_ok=True)
    else:
        external.write_bytes(b'OUTSIDE-SECRET')
    make_symlink(path, external, target_is_directory=is_dir)
    with pytest.raises(ValueError, match='符号链接'):
        export_diagnostic_bundle(store, store.path.parent, tmp_path / 'linked.zip')
    assert not (tmp_path / 'linked.zip').exists()


@pytest.mark.parametrize('name', ['browser_profile/out.zip', 'other/browser_profile/out.zip', 'state.sqlite3', 'state.sqlite3-wal', 'settings.json', 'Cookies', 'taobao_state.json', 'out.html'])
def test_output_cannot_target_profiles_credentials_or_critical_files(tmp_path, name):
    with StateStore(tmp_path / 'fake/state.sqlite3') as store:
        with pytest.raises(ValueError):
            export_diagnostic_bundle(store, store.path.parent, tmp_path / name)


def test_output_symlink_and_symlink_parent_refused(tmp_path, make_symlink):
    outside = tmp_path / 'external.zip'
    outside.write_text('original')
    linked = tmp_path / 'linked.zip'
    make_symlink(linked, outside)
    folder = tmp_path / 'linked-dir'
    make_symlink(folder, tmp_path / 'fake', target_is_directory=True)
    with StateStore(tmp_path / 'fake/state.sqlite3') as store:
        for target in (linked, folder / 'out.zip'):
            with pytest.raises(ValueError, match='符号链接'):
                export_diagnostic_bundle(store, store.path.parent, target)
    assert outside.read_text() == 'original'


def test_hardlinks_rejected_and_store_cannot_point_to_other_space(visual_run, tmp_path):
    import os
    store, run_id, directory, _ = visual_run
    target = tmp_path / 'hard.zip'
    original = tmp_path / 'original.zip'
    original.write_text('original')
    os.link(original, target)
    with pytest.raises(ValueError, match='硬链接'):
        export_diagnostic_bundle(store, store.path.parent, target)
    with pytest.raises(ValueError):
        export_diagnostic_bundle(store, tmp_path / 'other', tmp_path / 'other.zip')
    assert original.read_text() == 'original'


def test_zip_atomic_replace_only_after_complete_and_cleans_temp_on_failure(visual_run, tmp_path, monkeypatch):
    import toolbox.report.artifacts as artifacts
    store, run_id, directory, _ = visual_run
    target = tmp_path / 'atomic.zip'
    target.write_bytes(b'OLD-COMPLETE')
    original = artifacts.os.replace
    observed = []
    def replace(source, destination):
        if Path(destination) == target:
            assert target.read_bytes() == b'OLD-COMPLETE'
            with ZipFile(source) as archive:
                assert archive.testzip() is None and 'manifest.json' in archive.namelist()
            observed.append(True)
        return original(source, destination)
    monkeypatch.setattr(artifacts.os, 'replace', replace)
    export_diagnostic_bundle(store, store.path.parent, target)
    assert observed == [True]
    old = target.read_bytes()
    import toolbox.report.diagnostics as diagnostics
    monkeypatch.setattr(diagnostics, 'render_visual_report', lambda _: (_ for _ in ()).throw(OSError('disk full')))
    with pytest.raises(OSError):
        export_diagnostic_bundle(store, store.path.parent, target)
    assert target.read_bytes() == old
    assert list(target.parent.glob('.atomic.zip-*')) == []


@pytest.mark.parametrize('count', [-1, True, 10001, '500'])
def test_bad_event_limit_and_missing_run_fail_before_export(tmp_path, count):
    with StateStore(tmp_path / 'fake/state.sqlite3') as store:
        with pytest.raises(ValueError):
            export_diagnostic_bundle(store, store.path.parent, tmp_path / 'out.zip', max_recent_events=count)
        with pytest.raises(ValueError, match='找不到'):
            export_diagnostic_bundle(store, store.path.parent, tmp_path / 'out.zip', run_id='missing')
    assert not (tmp_path / 'out.zip').exists()


def test_real_space_without_runs_manifest_has_selected_profile_identity(tmp_path):
    from toolbox.gui.shop_profiles import ShopProfiles
    profiles = ShopProfiles(tmp_path)
    profiles.ensure_default()
    profiles.create('乙空间', 'shop-b')
    profiles.bind('shop-b', '淘宝乙店')
    root = profiles.directory('shop-b')
    with StateStore(root / 'state.sqlite3') as store:
        files = contents(export_diagnostic_bundle(store, root, tmp_path / 'real-empty.zip'))
    manifest = json.loads(files['manifest.json'])
    assert (manifest['mode'], manifest['shop_id'], manifest['display_name'], manifest['bound_shop_name']) == ('real', 'shop-b', '乙空间', '淘宝乙店')


def test_broken_atomic_replace_leaves_prior_zip_intact_and_no_temporary(visual_run, tmp_path, monkeypatch):
    import toolbox.report.artifacts as artifacts
    store, _, _, _ = visual_run
    path = tmp_path / 'unchanged.zip'
    path.write_bytes(b'OLD')
    replace = artifacts.os.replace
    def fail(source, target):
        if Path(target) == path:
            raise OSError('replace failed')
        return replace(source, target)
    monkeypatch.setattr(artifacts.os, 'replace', fail)
    with pytest.raises(OSError):
        export_diagnostic_bundle(store, store.path.parent, path)
    assert path.read_bytes() == b'OLD' and not list(tmp_path.glob('.unchanged.zip-*'))
