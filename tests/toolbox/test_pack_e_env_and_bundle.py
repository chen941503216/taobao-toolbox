"""包 E 版本、自检、绿色包、文档入口：全离线安全门禁回归。"""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile, ZipInfo

import pytest

import toolbox
from toolbox.version import VERSION
from toolbox import bundle_manifest as bundle
from toolbox.core import env_check as env
from toolbox.report.diagnostics import export_diagnostic_bundle
from toolbox.state import StateStore
from tests.toolbox.test_phase6a_service import service_factory, cmd


ROOT = Path(__file__).resolve().parents[2]


def test_version_cli_and_diagnostic_manifest_agree(tmp_path, capsys):
    from toolbox.cli import main
    assert VERSION == toolbox.__version__ == '0.7.8'
    with pytest.raises(SystemExit) as done:
        main(['--version'])
    assert done.value.code == 0 and VERSION in capsys.readouterr().out
    with StateStore(tmp_path / 'fake/state.sqlite3') as store:
        path = export_diagnostic_bundle(store, store.path.parent, tmp_path / 'empty.zip')
    with ZipFile(path) as archive:
        assert json.loads(archive.read('manifest.json'))['toolbox_version'] == VERSION


@pytest.fixture
def environment(tmp_path, monkeypatch):
    models = tmp_path / 'rapidocr_onnxruntime/models'
    models.mkdir(parents=True)
    for name in ('det.onnx', 'rec.onnx', 'cls.onnx'):
        (models / name).write_bytes(b'LOCAL-MODEL')
    package = models.parent / '__init__.py'
    package.touch()
    modules = {name: SimpleNamespace(__file__=str(package)) for name in env.DEPENDENCIES}
    monkeypatch.setattr(env.importlib, 'import_module', lambda name: modules[name])
    lock = tmp_path / 'locks'
    lock.mkdir()
    monkeypatch.setattr(env, 'default_lock_path', lambda: lock / 'run.lock')
    browser = tmp_path / 'edge.exe'
    browser.touch()
    return modules, browser, lock


def status(report, name):
    return next(row['status'] for row in report['checks'] if row['name'] == name)


def test_env_is_readonly_reports_chinese_prerequisite_and_warn_does_not_fail(environment, tmp_path):
    _, browser, _ = environment
    root = tmp_path / 'not-created'
    report = env.collect_env_checks(root, platform_name='win32', browser_candidates=[browser])
    assert report['ok'] and report['exit_code'] == 0
    assert status(report, 'dependencies') == 'ok' and status(report, 'qianniu_prerequisite') == 'warn'
    assert not root.exists()
    text = env.format_env_report(report)
    assert all(part in text for part in ('离线', '自动上架', '逐店', '不能验证', '运行锁'))


def test_missing_browser_and_cli_exit_code(environment, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(env, 'data_dir', lambda: tmp_path / 'data')
    report = env.collect_env_checks(browser_candidates=[])
    assert status(report, 'system_browser') == 'error' and report['exit_code'] == 1
    assert '安装' in env.format_env_report(report)
    monkeypatch.setattr(env, 'collect_env_checks', lambda: report)
    assert env.main() == 1
    assert '系统浏览器' in capsys.readouterr().out
    from toolbox.cli import main
    assert main(['env-check']) == 1


@pytest.mark.parametrize('failure', ['import', 'model'])
def test_missing_dependency_or_weights_is_error_without_inference(environment, tmp_path, monkeypatch, failure):
    modules, browser, _ = environment
    if failure == 'import':
        original = env.importlib.import_module
        def load(name):
            if name == 'PIL': raise ImportError('missing')
            return original(name)
        monkeypatch.setattr(env.importlib, 'import_module', load)
    else:
        for path in Path(modules['rapidocr_onnxruntime'].__file__).parent.rglob('*.onnx'): path.unlink()
    report = env.collect_env_checks(tmp_path, browser_candidates=[browser])
    assert status(report, 'dependencies') == 'error' and not report['ok']


@pytest.mark.parametrize('where', ['data', 'lock'])
def test_env_rejects_unwritable_directory(environment, tmp_path, monkeypatch, where):
    _, browser, lock = environment
    data = tmp_path / 'data'
    data.mkdir()
    target = data if where == 'data' else lock
    access = env.os.access
    monkeypatch.setattr(env.os, 'access', lambda p, mode: False if Path(p) == target else access(p, mode))
    report = env.collect_env_checks(data, browser_candidates=[browser])
    assert status(report, 'data_and_lock_paths') == 'error'
    assert '不可写' in env.format_env_report(report)


@pytest.mark.parametrize('where', ['data', 'lock'])
def test_env_rejects_symlink_directory(environment, tmp_path, monkeypatch, make_symlink, where):
    _, browser, lock = environment
    linked = tmp_path / 'link'
    make_symlink(linked, lock, target_is_directory=True)
    if where == 'lock': monkeypatch.setattr(env, 'default_lock_path', lambda: linked / 'run.lock')
    report = env.collect_env_checks(linked if where == 'data' else tmp_path, browser_candidates=[browser])
    assert status(report, 'data_and_lock_paths') == 'error'
    assert '符号链接' in env.format_env_report(report)


@pytest.mark.parametrize('version,expected', [((3, 8), 'error'), ((3, 9), 'warn'), ((3, 11), 'ok'), ((3, 12), 'warn')])
def test_python_runtime_boundary(environment, tmp_path, monkeypatch, version, expected):
    monkeypatch.setattr(env.sys, 'version_info', version)
    assert status(env.collect_env_checks(tmp_path, browser_candidates=[environment[1]]), 'python_runtime') == expected


def test_platform_browser_candidates_cover_all_windows_roots_and_mac(environment, tmp_path, monkeypatch):
    for key in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        monkeypatch.setenv(key, str(tmp_path / key))
    paths = env._browser_paths('win32')
    assert len(paths) == 6
    for key in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        assert sum(p.is_relative_to(tmp_path / key) for p in paths) == 2
    assert any('Google Chrome.app/Contents/MacOS' in p.as_posix() for p in env._browser_paths('darwin'))
    assert any('Microsoft Edge.app' in str(p) for p in env._browser_paths('darwin'))


def test_service_env_check_readonly_no_browser_or_state_changes(service_factory, monkeypatch):
    service = service_factory()
    report = dict(ok=True, exit_code=0, checks=[dict(name='qianniu_prerequisite', status='warn', message='自动上架')])
    collect = Mock(return_value=report)
    monkeypatch.setattr(env, 'collect_env_checks', collect)
    before = cmd(service, 'settings_get')
    result = cmd(service, 'env_check')
    collect.assert_called_once_with(service.root_path)
    assert result['ok'] and '自动上架' in result['text']
    assert cmd(service, 'settings_get') == before and service._session is None


@pytest.fixture
def source_repo(tmp_path):
    root = tmp_path / 'repo'
    for name in bundle.REQUIRED_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('runtime source ' + name)
    (root / 'toolbox/extra.py').touch()
    return root


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / 'python311'
    names = ('python.exe', 'pythonw.exe', 'python311.dll', 'DLLs/_tkinter.pyd',
             'Lib/tkinter/__init__.py', 'tcl/tcl8.6/init.tcl', 'tcl/tk8.6/tk.tcl')
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'OFFLINE-FAKE-RUNTIME')
    for name in ('PIL', 'openpyxl', 'playwright', 'rapidocr_onnxruntime'):
        folder = root / 'Lib/site-packages' / name
        folder.mkdir(parents=True)
        (folder / '__init__.py').touch()
    for name in ('det', 'rec', 'cls'):
        (root / ('Lib/site-packages/rapidocr_onnxruntime/' + name + '.onnx')).touch()
    return root


@pytest.mark.parametrize('relative', ['.git/config', '.venv/secret.py', 'data/real/shops/default/state.sqlite3',
    'toolbox/runs/cookie.json', 'toolbox/reports/a.txt', 'toolbox/baselines/a.json', 'toolbox/uploads/a.jpg',
    'toolbox/browser_profile/Cookies', 'scripts/preupload_ledger.jsonl', 'scripts/state.sqlite3-wal',
    'toolbox/settings.json', 'toolbox/__pycache__/x.pyc', 'toolbox/.pytest_cache/a.txt',
    'toolbox/tests/test_x.py', 'toolbox/.order.json', 'toolbox/.originals/a.txt'])
def test_collect_excludes_private_assets_and_retains_required_runtime(source_repo, relative):
    path = source_repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('PRIVATE')
    selected = {p.as_posix() for p in bundle.collect_bundle_files(source_repo)}
    assert relative not in selected
    assert set(bundle.REQUIRED_FILES) <= selected
    assert not any(bundle.forbidden(p) for p in selected)


@pytest.mark.parametrize('link_type', ['file', 'directory', 'hard'])
def test_source_links_refused_even_inside_whitelist(source_repo, tmp_path, make_symlink, link_type):
    external = tmp_path / 'external'
    path = source_repo / 'toolbox/linked.py'
    if link_type == 'directory':
        external.mkdir()
        (external / 'secret.py').write_text('PRIVATE')
        make_symlink(path, external, target_is_directory=True)
    else:
        external.write_text('PRIVATE')
        if link_type == 'hard': os.link(external, path)
        else: make_symlink(path, external)
    with pytest.raises(ValueError, match='链接'):
        bundle.collect_bundle_files(source_repo)


def test_complete_build_manifest_runtime_pruning_and_tamper_detection(source_repo, runtime, tmp_path):
    for name in ('Lib/site-packages/pytest/__init__.py', 'Lib/site-packages/_pytest/main.py',
                 'Lib/site-packages/PIL/__pycache__/cache.pyc', 'Lib/site-packages/PIL/direct_url.json',
                 'Lib/test/test.py', 'unknown-secret.txt'):
        path = runtime / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('PRIVATE-TEST-CACHE')
    target = tmp_path / 'bundle'
    bundle.build_bundle(source_repo, target, runtime)
    assert bundle.verify_bundle_directory(target)['ok']
    assert not any('PRIVATE-TEST-CACHE' in p.read_text(errors='ignore') for p in target.rglob('*') if p.is_file())
    info = json.loads((target / 'BUILD_INFO.json').read_text())
    assert info['toolbox_version'] == VERSION and info['python_version'] == '3.11'
    assert 'toolbox/organizer/static/app.js' in info['files']
    with pytest.raises(ValueError, match='已存在'):
        bundle.build_bundle(source_repo, target, runtime)
    (target / 'toolbox/extra.py').write_text('tampered')
    with pytest.raises(ValueError, match='完整性'):
        bundle.verify_bundle_directory(target)


@pytest.mark.parametrize('missing', ['toolbox/core/env_check.py', 'toolbox/organizer/static/app.css',
    'sizechart-tool/template/崔婶儿尺码表模板.xls', '启动工具箱.bat', 'BUILD_INFO.json',
    'runtime/python/pythonw.exe', 'runtime/python/Lib/site-packages/rapidocr_onnxruntime/det.onnx'])
def test_verify_detects_missing_critical_assets(source_repo, runtime, tmp_path, missing):
    target = bundle.build_bundle(source_repo, tmp_path / 'bundle', runtime)
    (target / missing).unlink()
    with pytest.raises(ValueError, match='缺少'):
        bundle.verify_bundle_directory(target)


@pytest.mark.parametrize('relative', ['state.sqlite3', 'runtime/python/state.sqlite3-shm', 'toolbox/settings.json',
    'runtime/python/browser_profile/Cookies', '.git/HEAD', 'runs/a.txt', 'extra-private.txt',
    'runtime/python/Lib/site-packages/a.jsonl'])
def test_verify_rejects_contaminated_bundle(source_repo, runtime, tmp_path, relative):
    target = bundle.build_bundle(source_repo, tmp_path / 'bundle', runtime)
    path = target / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    with pytest.raises(ValueError):
        bundle.verify_bundle_directory(target)


def test_embed_pth_repaired_and_zip_slip_rejected_without_leftovers(source_repo, runtime, tmp_path):
    archive = tmp_path / 'python.zip'
    with ZipFile(archive, 'w') as z:
        z.writestr('python311._pth', 'python311.zip\n#import site')
    target = bundle.build_bundle(source_repo, tmp_path / 'good', runtime, embed_zip=archive)
    assert {'import site', '../..', 'Lib/site-packages'} <= set((target / 'runtime/python/python311._pth').read_text().splitlines())
    for name in ('../escaped.txt', '/absolute', 'C:/escape', 'folder\\escape', 'settings.json'):
        # ZipInfo 在 Windows 构造时会规范化反斜杠；保留原始成员名模拟真实外部 ZIP。
        entry = ZipInfo('placeholder')
        entry.filename = name
        with ZipFile(archive, 'w') as z: z.writestr(entry, 'PRIVATE')
        with pytest.raises(ValueError):
            bundle.build_bundle(source_repo, tmp_path / 'bad', runtime, embed_zip=archive)
        assert not (tmp_path / 'bad').exists() and not (tmp_path / 'escaped.txt').exists()


def test_runtime_missing_weights_or_venv_rejected_and_build_cleaned(source_repo, runtime, tmp_path):
    (runtime / 'Lib/site-packages/rapidocr_onnxruntime/det.onnx').unlink()
    with pytest.raises(ValueError, match='模型'):
        bundle.build_bundle(source_repo, tmp_path / 'bad', runtime)
    assert not (tmp_path / 'bad').exists()
    (runtime / 'pyvenv.cfg').touch()
    with pytest.raises(ValueError, match='独立'):
        bundle.build_bundle(source_repo, tmp_path / 'venv', runtime)
    assert not (tmp_path / 'venv').exists()


def test_runtime_links_and_bundle_links_rejected(source_repo, runtime, tmp_path, make_symlink):
    target = bundle.build_bundle(source_repo, tmp_path / 'good', runtime)
    external = tmp_path / 'secret'
    external.write_text('PRIVATE')
    make_symlink(target / 'runtime/python/linked', external)
    with pytest.raises(ValueError): bundle.verify_bundle_directory(target)
    make_symlink(runtime / 'Lib/site-packages/linked.py', external)
    with pytest.raises(ValueError): bundle.build_bundle(source_repo, tmp_path / 'bad', runtime)
    assert not (tmp_path / 'bad').exists()


def test_batch_and_powershell_entrypoints_use_portable_runtime_and_checks():
    launch = (ROOT / '启动工具箱.bat').read_text()
    check = (ROOT / '环境自检.bat').read_text()
    build = (ROOT / 'tools/build_windows_bundle.ps1').read_text()
    assert launch.index('runtime\\python\\pythonw.exe') < launch.index('.venv\\Scripts\\pythonw.exe')
    for text in (launch, check):
        assert 'chcp 65001' in text and 'toolbox.core.env_check' in text and 'pause' in text
    assert '-m toolbox.gui' in launch and '-B' in launch
    assert 'toolbox.bundle_manifest' in build and 'verify' in build and 'BUILD_INFO.json' in build
    for flag in ('$OutputDir', '$PythonDir', '$EmbedZip', '$Version', '$SitePackagesDir'):
        assert flag in build
    assert 'Compress-Archive' in build and '$LASTEXITCODE' in build


def test_all_live_document_relative_links_exist():
    from urllib.parse import unquote
    for relative in ['README.md', 'CHANGELOG.md', 'AGENTS.md', 'docs/archive/autolist/跑批说明.md'] + [str(p.relative_to(ROOT)) for p in (ROOT / 'docs/toolbox').glob('*.md')]:
        path = ROOT / relative
        text = path.read_text()
        for link in re.findall(r'\]\(([^)]+)\)', text):
            if '://' in link or link.startswith('#'): continue
            target = unquote(link.split('#', 1)[0])
            assert (path.parent / target).exists(), (relative, link)


def test_bundled_docs_avoid_non_bundled_and_autolist_archive_links():
    from urllib.parse import unquote
    bundled = {p.as_posix() for p in bundle.collect_bundle_files(ROOT)}
    bundled_md = sorted(p for p in bundled if p.endswith('.md'))
    assert set(bundled_md) == {'README.md', 'CHANGELOG.md', 'docs/toolbox/使用说明.md', 'docs/toolbox/规划书-v3.md'}
    for relative in bundled_md:
        path = ROOT / relative
        for link in re.findall(r'\]\(([^)]+)\)', path.read_text(encoding='utf-8')):
            if '://' in link or link.startswith('#'):
                continue
            target = (path.parent / unquote(link.split('#', 1)[0])).resolve().relative_to(ROOT.resolve()).as_posix()
            assert target in bundled, (relative, link, target)
    assert 'docs/archive/autolist/' not in '\n'.join(re.findall(r'\]\(([^)]+)\)', (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8')))


def test_runtime_output_cannot_recursively_include_itself(source_repo, runtime):
    with pytest.raises(ValueError, match='源目录'):
        bundle.build_bundle(source_repo, runtime / 'Lib/output', runtime)
    assert not (runtime / 'Lib/output').exists()


def test_bundle_hardlinks_and_unknown_root_paths_rejected(source_repo, runtime, tmp_path):
    target = bundle.build_bundle(source_repo, tmp_path / 'good', runtime)
    os.link(target / 'README.md', target / 'toolbox/link.md')
    with pytest.raises(ValueError, match='链接'):
        bundle.verify_bundle_directory(target)


def test_gui_env_action_uses_service_result_without_ui_side_effects(monkeypatch):
    from toolbox.gui.app import ToolboxApp
    from toolbox.gui import app
    calls = []
    ui = SimpleNamespace(root=object())
    ui._send = lambda command, callback: (calls.append(command), callback({'text': '体检结果'}))
    show = Mock()
    monkeypatch.setattr(app.messagebox, 'showinfo', show)
    ToolboxApp.run_env_check(ui)
    assert calls == ['env_check']
    show.assert_called_once_with('运行环境自检', '体检结果', parent=ui.root)


def test_real_repository_bundle_keeps_only_sizechart_kernel_and_active_docs():
    files = {p.as_posix() for p in bundle.collect_bundle_files(ROOT)}
    assert set(bundle.REQUIRED_FILES) <= files
    sizechart = {p for p in files if p.startswith('sizechart-tool/')}
    assert sizechart and all(p.startswith(('sizechart-tool/sizechart/', 'sizechart-tool/uploader/',
                                          'sizechart-tool/template/')) for p in sizechart)
    assert not any(p.endswith(('/browser.py','/taobao_flow.py')) for p in sizechart)
    assert not any(p.startswith('docs/archive/') for p in files)
    live = list((ROOT / 'docs/toolbox').glob('*.md'))
    assert {p.name for p in live} == {'使用说明.md','图文操作指南.md','规划书.md','规划书-v3.md','真实页面探查记录.md','交接-剩余工作.md'}
    assert sum(p.stat().st_size for p in live) < 200_000
