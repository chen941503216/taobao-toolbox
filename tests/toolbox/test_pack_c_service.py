"""服务后台导出、空间锁、注入 opener 和无原生窗口的 GUI 命令测试。"""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from toolbox.gui.app import ToolboxApp
from .test_phase6a_service import service_factory, cmd, add, begin, plan, real
from .test_phase6a_gui import Var


def test_service_opens_local_html_via_injected_opener_and_exports_diagnostics(service_factory, tmp_path):
    opener = Mock()
    service = service_factory(browser_opener=opener)
    add(service, tmp_path)
    result = begin(service, plan('dry')).result(timeout=10)
    opened = cmd(service, 'open_visual_report', run_id=result['run_id'])
    assert opened['path'] == result['visual_report_path']
    from pathlib import Path
    opener.assert_called_once_with(Path(opened['path']).as_uri())

    opener.reset_mock()
    item_id = result['items'][0]['item_id']
    assert f'id="item-{item_id}"' in Path(opened['path']).read_text(encoding='utf-8')
    res_anchored = cmd(service, 'open_visual_report', run_id=result['run_id'], item_id=item_id)
    assert res_anchored['anchored'] is True
    opener.assert_called_once_with(Path(opened['path']).as_uri() + '#item-' + item_id)

    # 历史旧版画报没有 id="item-..." 锚点时，不拼接无效 fragment 且明确返回 anchored=False
    opener.reset_mock()
    legacy_path = service.data_path / 'runs' / result['run_id'] / 'visual_report.html'
    legacy_path.write_text('<html><body><article>旧版画报</article></body></html>', encoding='utf-8')
    res_legacy = cmd(service, 'open_visual_report', run_id=result['run_id'], item_id=item_id)
    assert res_legacy['anchored'] is False and res_legacy['item_id'] == item_id
    opener.assert_called_once_with(legacy_path.as_uri())

    with pytest.raises(ValueError, match='宝贝编号不合法'):
        cmd(service, 'open_visual_report', run_id=result['run_id'], item_id='../bad')

    bundle = cmd(service, 'export_diagnostics', path=str(tmp_path / 'service.zip'))
    assert Path(bundle['path']).is_file()


def test_no_run_diagnostic_and_visual_error(service_factory, tmp_path):
    service = service_factory(browser_opener=Mock())
    assert cmd(service, 'export_diagnostics', path=str(tmp_path / 'empty.zip'))['path'].endswith('.zip')
    with pytest.raises(ValueError, match='还没有'):
        cmd(service, 'open_visual_report')


@pytest.mark.parametrize('kind', ['outside', 'other_mode', 'profile', 'extension', 'symlink'])
def test_visual_open_boundary_never_calls_opener(service_factory, tmp_path, make_symlink, kind):
    opener = Mock()
    service = service_factory(browser_opener=opener)
    paths = {'outside': tmp_path / 'outside.html', 'other_mode': tmp_path / 'data/real/shops/default/runs/x.html',
             'profile': service.data_path / 'browser_profile/x.html', 'extension': service.data_path / 'runs/x.xlsx',
             'symlink': service.data_path / 'runs/x.html'}
    path = paths[kind]
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == 'symlink':
        source = tmp_path / 'outside.html'
        source.write_text('outside')
        make_symlink(path, source)
    else:
        path.write_text('test')
    with pytest.raises(ValueError):
        cmd(service, 'open_visual_report', path=str(path))
    opener.assert_not_called()


def test_export_runs_off_event_loop_keeps_pause_stop_responsive_and_locks_switch(service_factory, tmp_path, monkeypatch):
    import toolbox.report.diagnostics as diagnostics
    original = diagnostics.export_diagnostic_bundle
    entered, release = threading.Event(), threading.Event()
    threads = []
    def exporting(*args, **kwargs):
        threads.append(threading.current_thread().name)
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(diagnostics, 'export_diagnostic_bundle', exporting)
    service = service_factory()
    pending = service.submit('export_diagnostics', path=str(tmp_path / 'background.zip'))
    try:
        assert entered.wait(5)
        assert cmd(service, 'pause')['action'] == 'pause'
        assert cmd(service, 'stop')['action'] == 'stop'
        assert cmd(service, 'settings_get')['driver'] == 'fake'
        with pytest.raises(RuntimeError, match='正在运行'):
            cmd(service, 'mode_switch', driver='real', confirmed=True)
    finally:
        release.set()
    pending.result(timeout=10)
    assert threads and threads[0] != 'toolbox-engine'
    assert service._diagnostic_jobs == 0


def test_export_exception_releases_idle_lock(service_factory, tmp_path, monkeypatch):
    import toolbox.report.diagnostics as diagnostics
    monkeypatch.setattr(diagnostics, 'export_diagnostic_bundle', Mock(side_effect=OSError('write failed')))
    service = service_factory()
    with pytest.raises(OSError):
        cmd(service, 'export_diagnostics', path=str(tmp_path / 'bad.zip'))
    assert service._diagnostic_jobs == 0
    add(service, tmp_path)


def test_gui_commands_use_fake_file_dialog_and_cancellation_does_not_export(monkeypatch):
    import toolbox.gui.app as module
    app = ToolboxApp.__new__(ToolboxApp)
    app._send, app._idle = Mock(), Mock(return_value=True)
    app.root, app.status = object(), Var('')
    app.run_var = Var('run-test')
    app.open_visual_report()
    assert app._send.call_args.args[0] == 'open_visual_report'
    assert app._send.call_args.kwargs == {'run_id': 'run-test'}
    monkeypatch.setattr(module.filedialog, 'asksaveasfilename', Mock(return_value='/chosen/诊断.zip'))
    app.export_diagnostics()
    assert app._send.call_args.args[0] == 'export_diagnostics'
    assert app._send.call_args.kwargs == {'path': '/chosen/诊断.zip', 'run_id': 'run-test'}
    app._send.reset_mock()
    module.filedialog.asksaveasfilename.return_value = ''
    app.export_diagnostics()
    app._send.assert_not_called()
    app._idle.return_value = False
    app.export_diagnostics()
    app._send.assert_not_called()
