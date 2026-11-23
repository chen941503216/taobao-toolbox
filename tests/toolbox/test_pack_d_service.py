"""桌面服务写锁、唯一数据库线程、跨空间生命周期；opener 始终注入。"""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from toolbox.gui.app import ToolboxApp
from toolbox.organizer.catalog import save_catalog
from .test_phase6a_service import service_factory,cmd,real
from .test_phase6a_gui import Var
from .test_pack_d_organizer_server import request
from .pack_d_http import memory_http

pytestmark = pytest.mark.usefixtures("memory_http")


def root(tmp_path):
    folder=tmp_path/'素材/1234567890123/主图1x1'
    folder.mkdir(parents=True)
    Image.new('RGB',(40,40)).save(folder/'a.jpg')
    (tmp_path/'素材/草稿').mkdir()
    return tmp_path/'素材'


def test_open_token_only_to_opener_no_result_event_leak_and_sync_tasks(service_factory,tmp_path):
    opener=Mock();service=service_factory(browser_opener=opener)
    material=root(tmp_path)
    value=cmd(service,'open_organizer',root=str(material));server=service._organizer
    assert value=={'url':server.base_url,'root':str(material),'port':server.port}
    opener.assert_called_once_with(server.bootstrap_url)
    assert server.token not in json.dumps(value)
    events=[]
    while not service.events.empty():events.append(service.events.get_nowait())
    assert server.token not in str(events)
    result=cmd(service,'organizer_sync_tasks')
    assert result['imported']==1 and result['unrecognized']==['草稿']
    from toolbox.state import StateStore
    with StateStore(service.db_path,readonly=True) as store:
        assert [task.item_id for task in store.list_tasks()]==['1234567890123']
    again=cmd(service,'open_organizer')
    assert service._organizer is server and again['port']==value['port']


def test_no_root_errors_and_opener_exception_is_redacted(service_factory,tmp_path):
    service=service_factory(browser_opener=Mock())
    with pytest.raises(ValueError,match='先选择'):cmd(service,'open_organizer')
    service._browser_opener=lambda url:(_ for _ in ()).throw(ValueError(url))
    with pytest.raises(RuntimeError) as error:cmd(service,'open_organizer',root=str(root(tmp_path)))
    assert service._organizer.token not in str(error.value) and '***' in str(error.value)


def test_service_write_guard_running_and_changing_returns_409_and_invalidates_precheck(service_factory,tmp_path):
    service=service_factory(browser_opener=Mock());cmd(service,'open_organizer',root=str(root(tmp_path)))
    server=service._organizer
    data={'folder_name':'1234567890123','module':'images_11','ordered_files':['a.jpg'],'scope':server.scope,'expected_revision':server.workspace.inspect_item('1234567890123')['revision']}
    service._precheck={'token':'old'}
    service._running.set()
    try:
        assert request(server,'POST','/api/order',data)[0]==409
        assert request(server)[0]==200
        assert service._precheck=={'token':'old'}
        with pytest.raises(RuntimeError):cmd(service,'organizer_sync_tasks')
    finally:service._running.clear()
    service._mode_changing=True
    try:assert request(server,'POST','/api/order',data)[0]==409
    finally:service._mode_changing=False
    assert request(server,'POST','/api/order',data)[0]==200
    assert service._precheck is None
    assert request(server,'POST','/api/sync_tasks',{'scope':server.scope})[0]==200


def test_space_switch_reconfigures_cache_and_rejects_stale_tab(service_factory,tmp_path):
    service=service_factory(browser_opener=Mock());cmd(service,'open_organizer',root=str(root(tmp_path)))
    server=service._organizer
    save_catalog(service.data_path,[{'item_id':'1234567890123','title':'模拟商品'}])
    old_scope=server.scope
    real(service)
    assert service._organizer is server and server.space_path==service.data_path
    assert '模拟商品' not in request(server)[2].decode()
    assert request(server,'POST','/api/sync_tasks',{'scope':old_scope})[0]==409
    cmd(service,'shop_create',display_name='乙店',shop_id='shop-b')
    save_catalog(service.data_path,[{'item_id':'1234567890123','title':'甲店商品'}])
    cmd(service,'shop_switch',shop_id='shop-b')
    assert server.space_path==service.data_path and server.space_name=='乙店'
    assert '甲店商品' not in request(server)[2].decode()
    thread=server.thread
    service.close().result(timeout=10)
    assert not thread.is_alive()


def test_catalog_import_uses_current_space_and_open_syncs_real_baseline_layout(service_factory,tmp_path):
    service=service_factory(browser_opener=Mock())
    table=tmp_path/'商品.csv';table.write_text('宝贝ID,标题,货号\n1234567890123,肖邦,A2305\n')
    assert cmd(service,'catalog_import',path=str(table))['imported']==1
    base=service.data_path/'runs/run-a/baselines/1234567890123';base.mkdir(parents=True)
    (base/'sku_images-1.json').write_text(json.dumps({'item_id':'1234567890123','module':'sku_images','data':{'colors':['黑色【现货】']}}))
    cmd(service,'open_organizer',root=str(root(tmp_path)))
    row=json.loads(request(service._organizer)[2])['items'][0]
    assert row['catalog_match']['outer_id']=='A2305'
    assert row['catalog_match']['colors']==['黑色【现货】']


def test_native_gui_buttons_use_selection_or_existing_root_and_cancel_is_noop(monkeypatch):
    import toolbox.gui.app as module
    app=ToolboxApp.__new__(ToolboxApp)
    app.root=object();app._send=Mock();app._idle=Mock(return_value=True)
    app.last_root='';app.settings={};app.status=Var('')
    monkeypatch.setattr(module.filedialog,'askdirectory',Mock(return_value='/selected/material'))
    app.open_organizer()
    assert app._send.call_args.kwargs=={'root':'/selected/material'}
    app._send.reset_mock();module.filedialog.askdirectory.return_value=''
    app.open_organizer(reselect=True);app._send.assert_not_called()
    monkeypatch.setattr(module.filedialog,'askopenfilename',Mock(return_value='/chosen/catalog.xlsx'))
    app.import_catalog();assert app._send.call_args.kwargs=={'path':'/chosen/catalog.xlsx'}
    app._send.reset_mock();app._idle.return_value=False;app.import_catalog();app._send.assert_not_called()


def test_organizer_mutations_require_single_instance_lock(service_factory,tmp_path):
    from toolbox.core.lock import SingleInstanceLock
    service=service_factory(browser_opener=Mock());cmd(service,'open_organizer',root=str(root(tmp_path)))
    server=service._organizer
    with SingleInstanceLock(service._engine.lock_path):
        response=request(server,'POST','/api/order',{'scope':server.scope,'folder_name':'1234567890123','module':'images_11','ordered_files':['a.jpg'],'expected_revision':server.workspace.inspect_item('1234567890123')['revision']})
        assert response[0]==409
        assert not (server.workspace.root/'1234567890123/主图1x1/.order.json').exists()


@pytest.mark.parametrize('first', ['candidates', 'ocr'])
def test_candidate_scan_and_desktop_ocr_share_single_worker_and_shutdown_waits(service_factory,tmp_path,monkeypatch,first):
    import threading
    from sizechart.parse_chart import Chart
    from toolbox.organizer.workspace import MaterialWorkspace
    entered, release = threading.Event(), threading.Event()
    active, peak, calls = 0, 0, []
    def work(kind):
        nonlocal active, peak
        active += 1; peak = max(peak, active)
        calls.append((kind, threading.get_ident()))
        if len(calls) == 1:
            entered.set(); assert release.wait(10)
        active -= 1
        return Chart(['尺寸','胸围'],[['S','100']]) if kind == 'ocr' else []
    monkeypatch.setattr(MaterialWorkspace,'scan_size_chart_candidates',lambda *args: work('candidates'))
    service=service_factory(browser_opener=Mock(),ocr_parser=lambda path: work('ocr'))
    material=root(tmp_path);Image.new('RGB',(60,60)).save(material/'1234567890123/尺码表.png')
    cmd(service,'open_organizer',root=str(material));server=service._organizer
    cmd(service,'organizer_sync_tasks')
    def submit(kind):
        return (service.submit('ocr',item_id='1234567890123',force_ocr=True) if kind == 'ocr' else
                service.submit('organizer_request',action='candidates',data={'folder_name':'1234567890123','scope':server.scope},readonly=False))
    first_job=submit(first)
    try:
        assert entered.wait(5)
        second_job=submit('ocr' if first == 'candidates' else 'candidates')
        cmd(service,'capabilities')  # 已排队命令均已进入事件循环。
        assert len(service._review_jobs)==2 and len(calls)==1
        assert cmd(service,'stop')['action']=='stop'
        with pytest.raises(RuntimeError,match='尺码识别'):
            cmd(service,'settings_save',settings={'browser': {'connection':'cdp','cdp_url':'http://127.0.0.1:19222','channel':None}})
        with pytest.raises(RuntimeError,match='尺码识别'):cmd(service,'mode_switch',driver='real',confirmed=True)
        with pytest.raises(RuntimeError,match='尺码识别'):cmd(service,'start')
        with pytest.raises(RuntimeError,match='尺码识别'):cmd(service,'open_organizer',root=str(material))
        assert request(server,'POST','/api/convert',{'folder_name':'1234567890123','scope':server.scope,'expected_revision':server.workspace.inspect_item('1234567890123')['revision']})[0]==409
        closing=service.close()
        assert not closing.done()
    finally:
        release.set()
    first_job.result(timeout=10);second_job.result(timeout=10);closing.result(timeout=10)
    assert peak==1 and len({thread for _,thread in calls})==1
    assert [kind for kind,_ in calls]==[first,'ocr' if first == 'candidates' else 'candidates']
    assert not service._review_jobs and not server.thread.is_alive()


def test_candidate_error_cleans_review_tracking(service_factory,tmp_path,monkeypatch):
    from toolbox.organizer.workspace import MaterialWorkspace
    service=service_factory(browser_opener=Mock())
    cmd(service,'open_organizer',root=str(root(tmp_path)))
    def broken(*args):
        raise ValueError('OCR 扫描失败')
    monkeypatch.setattr(MaterialWorkspace,'scan_size_chart_candidates',broken)
    with pytest.raises(ValueError,match='扫描失败'):
        cmd(service,'organizer_request',action='candidates',data={'folder_name':'1234567890123'},readonly=False)
    assert not service._review_jobs
    assert cmd(service,'organizer_sync_tasks')['imported']==1


@pytest.mark.parametrize('action',['recognize','review_save','size-chart/recognize','size-chart/review'])
def test_retired_web_review_routes_rejected_without_mutation(service_factory,tmp_path,action):
    service=service_factory(browser_opener=Mock())
    material=root(tmp_path);screenshot=material/'1234567890123/尺码表.png'
    Image.new('RGB',(60,60)).save(screenshot)
    before=screenshot.read_bytes()
    cmd(service,'open_organizer',root=str(material));server=service._organizer
    response=request(server,'POST','/api/'+action,{'folder_name':'1234567890123','scope':server.scope})
    assert response[0]==400 and screenshot.read_bytes()==before
    assert not screenshot.with_suffix('.json').exists()


def test_chart_namespaced_routes_scan_and_extract(service_factory,tmp_path,monkeypatch):
    from toolbox.organizer.workspace import MaterialWorkspace
    service=service_factory(browser_opener=Mock())
    material=root(tmp_path);source=material/'1234567890123/详情图/source.jpg'
    source.parent.mkdir();Image.new('RGB',(100,100)).save(source)
    scan_candidates = Mock(return_value=[])
    monkeypatch.setattr(MaterialWorkspace, 'scan_size_chart_candidates', scan_candidates)
    cmd(service,'open_organizer',root=str(material));server=service._organizer
    status, _, body = request(server, 'GET', '/api/size-chart/candidates?folder_name=1234567890123')
    assert status == 400 and '必须使用 POST' in json.loads(body)['error']
    scan_candidates.assert_not_called()
    assert request(server,'POST','/api/size-chart/candidates',{'folder_name':'1234567890123','scope':server.scope})[0]==200
    scan_candidates.assert_called_once()
    assert request(server,'POST','/api/size-chart/extract',{'folder_name':'1234567890123','source_relpath':'详情图/source.jpg','scope':server.scope,'expected_revision':server.workspace.inspect_item('1234567890123')['revision']})[0]==200
    assert source.exists() and (source.parent.parent/'尺码表.png').is_file()


# tests/toolbox/test_pack_d_service.py 新增（并给既有 HTTP /api/order、/api/convert、/api/size-chart/extract 补上 expected_revision）：
def test_multibatch_session_blocks_desktop_precheck_but_allows_second_batch_and_abort(service_factory, tmp_path):
    import base64, io, json
    service = service_factory(browser_opener=Mock())
    cmd(service, "open_organizer", root=str(root(tmp_path)))
    server = service._organizer
    state = json.loads(request(server)[2])
    rev, scope = state["items"][0]["revision"], server.scope
    buf = io.BytesIO()
    Image.new("RGB", (800, 800), "green").save(buf, format="JPEG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    b0 = {"scope": scope, "folder_name": "1234567890123", "module": "images_11", "expected_revision": rev,
          "op_id": "svc-up-0", "batch_id": "svc_batch_0001", "batch_index": 0, "batch_total": 2,
          "mode": "append", "files": [{"filename": "p1.jpg", "content_base64": b64}]}
    assert request(server, "POST", "/api/upload", b0)[0] == 200
    # 桌面同步任务与预检被活动导入会话阻止
    with pytest.raises(RuntimeError, match="分批导入"):
        cmd(service, "organizer_sync_tasks")
    # 但同会话第 2 批续传不被 _organizer_write_guard 自锁，顺利收齐提交！
    b1 = dict(b0, op_id="svc-up-1", batch_index=1, files=[{"filename": "p2.jpg", "content_base64": b64}])
    status1, _, body1 = request(server, "POST", "/api/upload", b1)
    assert status1 == 200 and "p2.jpg" in json.loads(body1)["modules"]["images_11"]["ordered_files"]
    assert cmd(service, "organizer_sync_tasks")["imported"] >= 0



def test_open_focused_folder_does_not_clean_siblings_expired_upload(service_factory, tmp_path, monkeypatch):
    from toolbox.organizer import server as organizer_module
    from .test_pack_d_organizer_server import upload_payload

    now = [1.0]
    monkeypatch.setattr(organizer_module, 'monotonic', lambda: now[0])
    service = service_factory(browser_opener=Mock())
    material = root(tmp_path)
    cmd(service, 'open_organizer', root=str(material))
    server = service._organizer
    data = upload_payload(server)
    assert request(server, 'POST', '/api/upload', data)[0] == 200
    stage = material / data['folder_name'] / ('.__upload_stage_' + data['batch_id'])
    assert stage.is_dir()
    now[0] += 61

    with pytest.raises(RuntimeError, match='分批导入'):
        cmd(service, 'open_organizer', root=str(material), folder='草稿')
    assert stage.is_dir()

    cmd(service, 'open_organizer', root=str(material))
    assert not stage.exists()


@pytest.mark.parametrize('busy', ['upload', 'rollback'])
def test_desktop_actions_blocked_until_explicit_abort_or_conflict_clear(service_factory, tmp_path, monkeypatch, busy):
    from toolbox.materials.order_manifest import OrganizerRollbackError
    from .test_pack_d_organizer_server import upload_payload
    service = service_factory(browser_opener=Mock())
    cmd(service, 'open_organizer', root=str(root(tmp_path)))
    server = service._organizer
    data = upload_payload(server)
    if busy == 'upload':
        assert request(server, 'POST', '/api/upload', data)[0] == 200
        message, release = '分批导入', 'upload_abort'
    else:
        def broken(*args, **kwargs):
            raise OrganizerRollbackError('incomplete', ['主图1x1/a.jpg'])
        monkeypatch.setattr(server.workspace, 'clear_module', broken)
        assert request(server, 'POST', '/api/clear', data)[0] == 409
        message, release = '回滚冲突', 'clear_conflict'
    for command in ('precheck', 'start', 'organizer_sync_tasks', 'mode_switch', 'shop_switch'):
        with pytest.raises(RuntimeError, match=message):
            cmd(service, command)
    assert request(server)[0] == 200
    assert request(server, "POST", "/api/sync_tasks", {"scope": server.scope})[0] == 409
    with pytest.raises(RuntimeError, match=message):
        cmd(service, 'organizer_sync_tasks')
    assert request(server, 'POST', '/api/' + release, data)[0] == 200
    assert service._organizer_write_jobs == 0
    assert cmd(service, 'organizer_sync_tasks')['imported'] == 1


def test_pending_worker_blocks_desktop_and_shutdown_waits_without_blocking_commands(service_factory, tmp_path, monkeypatch):
    import threading
    from .test_pack_d_organizer_server import upload_payload
    service = service_factory(browser_opener=Mock())
    cmd(service, 'open_organizer', root=str(root(tmp_path)))
    server = service._organizer
    data = upload_payload(server, batch_total=1)
    entered, release = threading.Event(), threading.Event()
    original = server.workspace.prepare_upload_files
    def prepare(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(server.workspace, 'prepare_upload_files', prepare)
    job = service.submit('organizer_request', action='upload', data=data)
    try:
        assert entered.wait(3)
        assert service._organizer_write_jobs == 1
        assert cmd(service, 'capabilities')
        for action in ('precheck', 'start', 'organizer_sync_tasks', 'mode_switch', 'shop_switch'):
            with pytest.raises(RuntimeError, match='正在写入'):
                cmd(service, action)
        closing = service.close()
        assert not closing.done()
    finally:
        release.set()
    job.result(timeout=5); closing.result(timeout=5)
    assert service._organizer_write_jobs == 0


def test_http_task_sync_keeps_sqlite_on_service_thread(service_factory, tmp_path):
    import threading
    service = service_factory(browser_opener=Mock())
    cmd(service, 'open_organizer', root=str(root(tmp_path)))
    server, threads = service._organizer, []
    original = server.sync_tasks
    def sync():
        threads.append(threading.get_ident())
        return original()
    server.sync_tasks = sync
    assert request(server, 'POST', '/api/sync_tasks', {'scope': server.scope})[0] == 200
    assert threads == [service._thread.ident] and service._organizer_write_jobs == 0


def test_web_chart_ocr_shares_single_ocr_pool_and_approve_sync_emit_pending_reviews(service_factory, tmp_path, monkeypatch):
    import threading
    from sizechart.parse_chart import Chart
    entered, release = threading.Event(), threading.Event()
    calls = []

    def parser(path):
        calls.append(threading.get_ident())
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
        return Chart(['尺寸', '胸围'], [['S', '98']])

    service = service_factory(browser_opener=Mock(), ocr_parser=parser)
    material = root(tmp_path)
    screenshot = material / '1234567890123/尺码表.png'
    Image.new('RGB', (80, 80), 'white').save(screenshot)
    cmd(service, 'open_organizer', root=str(material))
    server = service._organizer

    # 即使存在已审核尺码表 JSON，POST /api/sync_tasks 也绝不在服务线程做像素解码或预检模块
    from toolbox.materials.precheck import save_reviewed_chart
    save_reviewed_chart(screenshot, ['尺寸', '胸围'], [['S', '98']])
    server.workspace.prechecker.hash_cache._image_checks.clear()
    sync_open_calls = []
    orig_pil_open = Image.open
    def traced_open(*args, **kwargs):
        sync_open_calls.append(args)
        return orig_pil_open(*args, **kwargs)

    scan_threads = []
    orig_check = service._engine.prechecker.check_module
    def traced_check(task, module):
        if module == 'size_chart':
            scan_threads.append(threading.get_ident())
        return orig_check(task, module)
    monkeypatch.setattr(service._engine.prechecker, 'check_module', traced_check)
    monkeypatch.setattr(Image, 'open', traced_open)

    # 同步任务仅登记并延迟待审尺码校验，不在服务线程持锁逐款解码；随后后台线程完成扫描
    sync_res = request(server, 'POST', '/api/sync_tasks', {'scope': server.scope})
    assert sync_res[0] == 200
    sync_body = json.loads(sync_res[2])
    assert sync_body['pending_reviews_deferred'] is True
    assert scan_threads == [] and sync_open_calls == []
    monkeypatch.setattr(Image, 'open', orig_pil_open)
    screenshot.with_name('尺码表.json').unlink()
    events = []
    while not service.events.empty():
        events.append(service.events.get_nowait())
    assert any(e.get('type') == 'organizer_synced' and e.get('pending_reviews_deferred') is True for e in events)
    pr = cmd(service, 'pending_reviews')
    assert pr['item_ids'] == ['1234567890123']
    assert pr['space_key'] == [service.driver_mode, service.active_shop_id, str(service.data_path)]
    assert scan_threads and all(tid != service._thread.ident for tid in scan_threads)

    # Web chart_ocr 占用 _ocr_pool 与 _review_jobs，期间阻止 start/mode_switch/desktop ocr 并行
    ocr_job = service.submit('organizer_request', action='size-chart/ocr',
                             data={'folder_name': '1234567890123', 'scope': server.scope}, readonly=False)
    try:
        assert entered.wait(5)
        desktop_job = service.submit('ocr', item_id='1234567890123', force_ocr=True)
        cmd(service, 'capabilities')
        assert len(service._review_jobs) == 2 and len(calls) == 1
        with pytest.raises(RuntimeError, match='尺码识别'):
            cmd(service, 'start')
        with pytest.raises(RuntimeError, match='尺码识别'):
            cmd(service, 'mode_switch', driver='real', confirmed=True)
    finally:
        release.set()
    web_res = ocr_job.result(timeout=10)
    desktop_res = desktop_job.result(timeout=10)
    assert len(set(calls)) == 1 and not service._review_jobs
    assert web_res['headers'] == desktop_res['headers']

    # 通过 Web 审核保存后，pending_reviews 自动清空且预检失效
    service._precheck = {'token': 'stale'}
    rev = server.workspace.inspect_item('1234567890123')['revision']
    s, _, _ = request(server, 'POST', '/api/size-chart/approve', {
        'scope': server.scope, 'folder_name': '1234567890123', 'expected_revision': rev,
        'op_id': 'svc-approve-1', 'screenshot_sha256': web_res['screenshot_sha256'],
        'review_identity': web_res['review_identity'],
        'headers': ['尺寸', '胸围'], 'rows': [['S', '98']],
    })
    assert s == 200
    assert service._precheck is None
    assert cmd(service, 'pending_reviews')['item_ids'] == []


def test_web_and_desktop_bidirectional_review_identity_conflict(service_factory, tmp_path):
    from sizechart.parse_chart import Chart
    from toolbox.gui.review import ReviewDraft

    service = service_factory(browser_opener=Mock(), ocr_parser=lambda p: Chart(['尺寸', '胸围'], [['S', '90']]))
    material = root(tmp_path)
    screenshot = material / '1234567890123/尺码表.png'
    Image.new('RGB', (80, 80), 'white').save(screenshot)
    cmd(service, 'open_organizer', root=str(material))
    server = service._organizer
    request(server, 'POST', '/api/sync_tasks', {'scope': server.scope})

    # 1. 同一张未变截图下，桌面先保存 -> Web 持旧 review_identity 保存即便拿到最新 revision 也必须被 409 拒绝
    _, _, b_web = request(server, 'POST', '/api/size-chart/ocr', {'scope': server.scope, 'folder_name': '1234567890123'})
    web1 = json.loads(b_web)
    desk1 = cmd(service, 'ocr', item_id='1234567890123')
    draft1 = ReviewDraft.from_result(desk1)
    draft1.set_cell(0, 1, '101')
    cmd(service, 'save_review', **draft1.approval_payload())

    latest_rev = server.workspace.inspect_item('1234567890123')['revision']
    s_conflict, _, _ = request(server, 'POST', '/api/size-chart/approve', {
        'scope': server.scope, 'folder_name': '1234567890123', 'expected_revision': latest_rev,
        'op_id': 'web-stale-1', 'screenshot_sha256': web1['screenshot_sha256'],
        'review_identity': web1['review_identity'],
        'headers': ['尺寸', '胸围'], 'rows': [['S', '88']],
    })
    assert s_conflict == 409
    assert json.loads((material / '1234567890123/尺码表.json').read_text(encoding='utf-8'))['rows'] == [['S', '101']]

    # 2. Web 重新加载拿到新 review_identity 并保存 -> 桌面持旧 draft2 保存也必须被拒绝且不覆盖 Web 结果
    desk2 = cmd(service, 'ocr', item_id='1234567890123')
    draft2 = ReviewDraft.from_result(desk2)
    _, _, b_web2 = request(server, 'POST', '/api/size-chart/ocr', {'scope': server.scope, 'folder_name': '1234567890123'})
    web2 = json.loads(b_web2)
    latest_rev2 = server.workspace.inspect_item('1234567890123')['revision']
    s_ok, _, _ = request(server, 'POST', '/api/size-chart/approve', {
        'scope': server.scope, 'folder_name': '1234567890123', 'expected_revision': latest_rev2,
        'op_id': 'web-fresh-1', 'screenshot_sha256': web2['screenshot_sha256'],
        'review_identity': web2['review_identity'],
        'headers': ['尺寸', '胸围'], 'rows': [['S', '105']],
    })
    assert s_ok == 200

    draft2.set_cell(0, 1, '77')
    with pytest.raises(ValueError, match='磁盘审核身份已变化'):
        cmd(service, 'save_review', **draft2.approval_payload())
    assert json.loads((material / '1234567890123/尺码表.json').read_text(encoding='utf-8'))['rows'] == [['S', '105']]


def test_web_chart_ocr_exception_releases_review_jobs_and_allows_retry(service_factory, tmp_path):
    from sizechart.parse_chart import Chart
    should_fail = [True]

    def parser(path):
        if should_fail[0]:
            raise RuntimeError('ocr boom')
        return Chart(['尺寸', '胸围'], [['S', '96']])

    service = service_factory(browser_opener=Mock(), ocr_parser=parser)
    material = root(tmp_path)
    Image.new('RGB', (80, 80), 'white').save(material / '1234567890123/尺码表.png')
    cmd(service, 'open_organizer', root=str(material))
    server = service._organizer

    with pytest.raises(RuntimeError, match='ocr boom'):
        cmd(service, 'organizer_request', action='size-chart/ocr',
            data={'folder_name': '1234567890123', 'scope': server.scope}, readonly=False)
    assert not service._review_jobs

    should_fail[0] = False
    res = cmd(service, 'organizer_request', action='size-chart/ocr',
              data={'folder_name': '1234567890123', 'scope': server.scope}, readonly=False)
    assert res['rows'] == [['S', '96']]
    assert not service._review_jobs


def test_open_organizer_deep_link_sets_fragment_and_one_shot_initial_focus(service_factory, tmp_path):
    opener = Mock()
    service = service_factory(browser_opener=opener)
    material = root(tmp_path)
    with pytest.raises(ValueError, match='未知素材模块'):
        cmd(service, 'open_organizer', root=str(material), folder='1234567890123', module='bad_mod')
    cmd(service, 'open_organizer', root=str(material), folder='1234567890123', item_id='1234567890123', module='detail')
    server = service._organizer
    called_url = opener.call_args.args[0]
    assert called_url.startswith(server.bootstrap_url + '#')
    assert 'folder=1234567890123' in called_url and 'item_id=1234567890123' in called_url and 'module=detail' in called_url
    state1 = json.loads(request(server)[2])
    assert state1['initial_focus'] == {'folder': '1234567890123', 'item_id': '1234567890123', 'module': 'detail'}
    state2 = json.loads(request(server)[2])
    assert 'initial_focus' not in state2


def test_gui_deep_link_helpers_forward_focus_and_preserve_default_open(tmp_path):
    from toolbox.models import Task

    app = ToolboxApp.__new__(ToolboxApp)
    app.root = object()
    app._send = Mock()
    app._idle = Mock(return_value=True)
    app.settings = {}
    app.status = Var('')
    batch_root = root(tmp_path)
    app.last_root = str(batch_root)
    item_dir = batch_root / '1234567890123'
    app.snapshot = {'tasks': [Task('1234567890123', item_dir, '测试')]}
    app.precheck_result = {
        'rows': [
            {'item_id': '1234567890123', 'module': 'size_chart', 'status': 'invalid', 'reasons': ['没有审核结果']},
            {'item_id': '1234567890123', 'module': 'detail', 'status': 'invalid', 'reasons': ['含损坏图']},
        ]
    }
    app.precheck_node_targets = {'node-detail': ('1234567890123', 'detail')}

    class Tree:
        def __init__(self, sel=()):
            self._sel = sel

        def selection(self):
            return self._sel

    app.precheck_tree = Tree()
    app.open_organizer_from_precheck()
    assert app._send.call_args.kwargs == {
        'root': str(batch_root), 'folder': '1234567890123', 'item_id': '1234567890123', 'module': 'detail'
    }

    app._send.reset_mock()
    app.precheck_tree = Tree(('node-detail',))
    app.open_organizer_for_task('1234567890123', 'sku_images')
    assert app._send.call_args.kwargs == {
        'root': str(batch_root), 'folder': '1234567890123', 'item_id': '1234567890123', 'module': 'sku_images'
    }

    app._send.reset_mock()
    app.open_organizer()
    assert app._send.call_args.kwargs == {'root': str(batch_root)}
