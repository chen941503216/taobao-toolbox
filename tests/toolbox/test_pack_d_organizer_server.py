"""只请求本地环回端口；无浏览器、无真实店铺、无外网。"""
import base64
import http.client
import json
import os
from pathlib import Path

import pytest
from PIL import Image

from toolbox.organizer.server import OrganizerServer
from .pack_d_http import memory_http

pytestmark = pytest.mark.usefixtures("memory_http")


@pytest.fixture
def server(tmp_path):
    root=tmp_path/'素材';root.mkdir()
    folder=root/'1234567890123';folder.mkdir()
    (folder/'主图1x1').mkdir()
    Image.new('RGB',(40,40)).save(folder/'主图1x1/a.jpg')
    space=tmp_path/'space';space.mkdir()
    value=OrganizerServer(root,space)
    yield value
    value.close()


def request(server,method='GET',path='/api/state',data=None,headers=None,token=True):
    head={'X-Organizer-Token':server.token} if token else {}
    head.update(headers or {})
    body=None
    if data is not None:
        body=json.dumps(data).encode();head['Content-Type']='application/json'
    if hasattr(server.httpd, 'exchange'):
        return server.httpd.exchange(method,path,body,head)
    connection=http.client.HTTPConnection('127.0.0.1',server.port,timeout=5)
    try:
        connection.request(method,path,body=body,headers=head)
        response=connection.getresponse();content=response.read()
        return response.status,dict(response.getheaders()),content
    finally:connection.close()


@pytest.mark.parametrize('headers,token',[
    ({},False),({'X-Organizer-Token':'wrong'},False),
    ({'Origin':'https://evil.example'},True),({'Origin':'null'},True),
    ({'Origin':'http://127.0.0.1:1'},True),({'Referer':'https://evil.example/a'},True),
    ({'Host':'evil.example'},True),({'Host':'localhost:1234'},True),
    ({'Sec-Fetch-Site':'cross-site'},True),
])
def test_missing_wrong_cross_origin_and_rebinding_denied(server,headers,token):
    assert request(server,headers=headers,token=token)[0]==403


def test_bootstrap_cookie_redirect_csrf_and_all_security_headers(server):
    assert server.httpd.server_address[0]=='127.0.0.1'
    status,headers,_=request(server,path='/?token='+server.token,token=False)
    assert status==302 and headers['Location']=='/'
    cookie=headers['Set-Cookie']
    assert 'HttpOnly' in cookie and 'SameSite=Strict' in cookie and 'Path=/' in cookie
    status,headers,body=request(server,path='/',headers={'Cookie':cookie.split(';')[0]},token=False)
    assert status==200 and b'<html' in body
    assert "script-src 'self'" in headers['Content-Security-Policy'] and 'unsafe-inline' not in headers['Content-Security-Policy']
    assert headers['X-Content-Type-Options']=='nosniff' and headers['Cache-Control']=='no-store'
    assert headers['Referrer-Policy']=='no-referrer'
    payload={'folder_name':'1234567890123','module':'images_11','ordered_files':['a.jpg'], 'expected_revision':server.workspace.inspect_item('1234567890123')['revision']}
    assert request(server,'POST','/api/order',payload,headers={'Cookie':cookie.split(';')[0]},token=False)[0]==403
    assert request(server,'POST','/api/order',payload,headers={'Cookie':cookie.split(';')[0]})[0]==200
    # 没有 Cookie 的脚本亦可直接用受控 Token 头。
    payload['expected_revision'] = server.workspace.inspect_item('1234567890123')['revision']
    assert request(server,'POST','/api/order',payload)[0]==200


@pytest.mark.parametrize('path',['/../../etc/passwd','/image?path=../../etc/passwd','/image?path=/etc/passwd','/image?path=https://evil.example/a.jpg','/image?path=1234567890123/.secret','/app.js/../../etc/passwd'])
def test_arbitrary_paths_and_external_images_denied(server,path):
    assert request(server,path=path)[0] in (400,403)


def test_image_response_verified_and_readonly_get_never_mutates(server):
    status,headers,body=request(server,path='/image?path=1234567890123/主图1x1/a.jpg'.replace('主图1x1','%E4%B8%BB%E5%9B%BE1x1'))
    assert status==200 and headers['Content-Type']=='image/jpeg' and body.startswith(b'\xff\xd8')
    assert request(server,path='/api/order')[0]==400
    assert not (server.workspace.root/'1234567890123/主图1x1/.order.json').exists()


def test_write_guard_blocks_disk_changes_with_409_and_mutation_callback(server):
    mutations=[];server.on_mutated=lambda:mutations.append(True)
    server.write_guard=lambda:'正在跑批，禁止写入'
    payload={'folder_name':'1234567890123','module':'images_11','ordered_files':['a.jpg'], 'expected_revision':server.workspace.inspect_item('1234567890123')['revision']}
    assert request(server,'POST','/api/order',payload)[0]==409
    assert not (server.workspace.root/'1234567890123/主图1x1/.order.json').exists()
    assert request(server)[0]==200 and not mutations
    server.write_guard=lambda:None
    assert request(server,'POST','/api/order',payload)[0]==200 and mutations==[True]


def test_stale_space_scope_denied_and_index_import_in_memory(server):
    old_scope=server.scope
    server.configure(server.workspace.root,server.space_path,'新空间')
    assert request(server,'POST','/api/order',{'scope':old_scope,'expected_revision':'stale'})[0]==409
    table='商品ID,标题,颜色\n1234567890123,肖邦,黑色;白色\n'.encode('utf-8-sig')
    status,_,body=request(server,'POST','/api/catalog_import',{'filename':'商品.csv','content_base64':base64.b64encode(table).decode()})
    assert status==200 and json.loads(body)['imported']==1
    assert not list(server.workspace.root.glob('*.csv'))
    assert json.loads(request(server)[2])['items'][0]['catalog_match']['colors']==['黑色','白色']


def test_xss_text_not_embedded_in_html_and_frontend_has_no_html_sinks(server):
    attack='<img src=x onerror=alert(1)>'
    # Windows 不能创建带尖括号的目录；完整攻击串仍经商品标题和颜色返回前端。
    folder_name = attack if os.name != 'nt' else '1234567890123'
    (server.workspace.root/folder_name).mkdir(exist_ok=True)
    from toolbox.organizer.catalog import save_catalog
    save_catalog(server.space_path,[{'item_id':'1234567890123','title':attack,'colors':[attack]}])
    status,_,page=request(server,path='/')
    assert status==200 and attack.encode() not in page
    api=json.loads(request(server)[2])
    assert folder_name in [v['folder_name'] for v in api['items']]
    assert any(v.get('catalog_match', {}).get('title') == attack for v in api['items'] if v.get('catalog_match'))
    source=request(server,path='/app.js')[2].decode()
    assert 'textContent' in source
    assert not any(sink in source for sink in ['innerHTML','outerHTML','insertAdjacentHTML','document.write','eval('])
    assert b'https://' not in page and b'onclick=' not in page


def test_error_redacts_bootstrap_token(server):
    def fail():raise ValueError('cannot open '+server.bootstrap_url)
    server.write_guard=fail
    status,_,body=request(server)
    assert status==400 and server.token.encode() not in body and b'***' in body


def test_close_joins_thread_and_releases_port(server):
    server.close();server.close()
    assert not server.thread.is_alive()
    assert server.httpd.closed
    with pytest.raises(ConnectionRefusedError):
        request(server)


# 更新 test_pack_d_organizer_server.py 中既有 POST /api/order 载荷附带 expected_revision，并新增：
def test_http_requires_expected_revision_and_op_id_idempotency_precedes_revision(server):
    state = json.loads(request(server)[2])
    rev = state["items"][0]["revision"]
    # 缺失 expected_revision 在 HTTP 边界返 400
    assert request(server, "POST", "/api/order",
                   {"folder_name": "1234567890123", "module": "images_11", "ordered_files": ["a.jpg"]})[0] == 400
    payload = {"folder_name": "1234567890123", "module": "images_11", "ordered_files": ["a.jpg"],
               "expected_revision": rev, "op_id": "op-order-1", "scope": state["scope"]}
    status1, _, body1 = request(server, "POST", "/api/order", payload)
    assert status1 == 200
    # 同一 op_id + 相同载荷超时重传（仍带旧 rev）命中幂等返 200，不误报 409
    status2, _, body2 = request(server, "POST", "/api/order", payload)
    assert status2 == 200 and json.loads(body1)["revision"] == json.loads(body2)["revision"]
    # 同一 op_id 篡改载荷返 400
    bad = dict(payload, ordered_files=[])
    assert request(server, "POST", "/api/order", bad)[0] == 400
    # 新 op_id 仍带旧 rev 返 409
    stale = dict(payload, op_id="op-order-2")
    assert request(server, "POST", "/api/order", stale)[0] == 409

def test_multibatch_upload_zero_halfset_abort_and_rollback_conflict_latch(server, monkeypatch):
    import io
    from toolbox.materials.order_manifest import OrganizerRollbackError
    state = json.loads(request(server)[2])
    rev, scope = state["items"][0]["revision"], state["scope"]
    buf = io.BytesIO()
    Image.new("RGB", (800, 800), "blue").save(buf, format="JPEG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    b0 = {"scope": scope, "folder_name": "1234567890123", "module": "images_11", "expected_revision": rev,
          "op_id": "up-0", "batch_id": "batch_test_0001", "batch_index": 0, "batch_total": 2,
          "mode": "append", "files": [{"filename": "x1.jpg", "content_base64": b64}]}
    s0, _, body0 = request(server, "POST", "/api/upload", b0)
    assert s0 == 200 and json.loads(body0)["staged"] is True
    assert server.has_active_uploads() is True
    assert [p.name for p in (server.workspace.root / "1234567890123/主图1x1").iterdir()] == ["a.jpg"]
    # 同索引异参重传拒绝 400，且正式目录仍未改动
    b0_tamper = dict(b0, op_id="up-0-tamper", mode="replace", target_file="a.jpg")
    assert request(server, "POST", "/api/upload", b0_tamper)[0] == 400
    # 主动 abort 后清理暂存并释放会话
    assert request(server, "POST", "/api/upload_abort",
                   {"scope": scope, "folder_name": "1234567890123", "batch_id": "batch_test_0001"})[0] == 200
    assert server.has_active_uploads() is False
    assert not (server.workspace.root / "1234567890123/.__upload_stage_batch_test_0001").exists()
    # 模拟回滚不完整锁存，必须通过 clear_conflict 显式解除
    def fail_incomplete(*args, **kwargs):
        raise OrganizerRollbackError("磁盘故障", ["主图1x1/a.jpg"])
    monkeypatch.setattr(server.workspace, "clear_module", fail_incomplete)
    assert request(server, "POST", "/api/clear",
                   {"scope": scope, "folder_name": "1234567890123", "module": "images_11",
                    "expected_revision": rev, "op_id": "clr-1"})[0] == 409
    assert server.has_rollback_conflicts() is True
    assert request(server)[0] == 200 and server.has_rollback_conflicts() is True
    assert request(server, "POST", "/api/clear_conflict",
                   {"scope": scope, "folder_name": "1234567890123"})[0] == 200
    assert server.has_rollback_conflicts() is False


def upload_payload(server, **changes):
    from .test_pack_d_catalog_and_workspace import upload_image
    value = {'scope': server.scope, 'folder_name': '1234567890123', 'module': 'images_11',
             'expected_revision': server.workspace.inspect_item('1234567890123')['revision'],
             'batch_id': 'batch_more_01', 'batch_index': 0, 'batch_total': 2,
             'mode': 'append', 'files': [upload_image('x.png')]}
    value.update(changes)
    return value


@pytest.mark.parametrize('action', ['bind', 'convert', 'route', 'order', 'renumber', 'sku',
                                    'sku_targets', 'place', 'auto_organize',
                                    'size-chart/extract', 'size-chart/approve', 'clear', 'upload'])
@pytest.mark.parametrize('revision', [None, '', '  ', 123])
def test_all_single_item_http_writes_require_nonempty_string_revision(server, action, revision):
    data = {'folder_name': '1234567890123', 'expected_revision': revision}
    assert request(server, 'POST', '/api/' + action, data)[0] == 400


def test_multibatch_commit_duplicate_indices_excludes_staging_from_revision(server):
    data = upload_payload(server, op_id='first')
    original = data['expected_revision']
    assert request(server, 'POST', '/api/upload', data)[0] == 200
    assert request(server, 'POST', '/api/upload', dict(data, op_id='duplicate'))[0] == 200
    assert server.workspace.inspect_item(data['folder_name'])['revision'] == original
    assert request(server, 'POST', '/api/clear', dict(data, op_id='other'))[0] == 409
    final = dict(data, batch_index=1, op_id='last')
    status, _, body = request(server, 'POST', '/api/upload', final)
    assert status == 200, body
    assert json.loads(body)['modules']['images_11']['ordered_files'] == ['a.jpg', 'x.jpg', 'x_2.jpg']
    assert not server.has_active_uploads()
    assert request(server, 'POST', '/api/upload', final)[2] == body
    state = json.loads(request(server)[2])
    assert state['catalog_count'] == 0 and state['active_uploads'] == [] and state['rollback_conflicts'] == []
    url = json.loads(body)['modules']['images_11']['files'][0]['url']
    assert request(server, path=url)[0] == 200
    assert request(server, path=url + '&v=duplicate')[0] == 400


@pytest.mark.parametrize('change', [{'batch_total': 1}, {'module': 'detail'}, {'batch_index': -1},
                                    {'files': [{'filename': 'bad.png', 'content_base64': '!!!'}]}])
def test_multibatch_validation_failure_cleans_owned_stage_without_formal_writes(server, change):
    first = upload_payload(server)
    assert request(server, 'POST', '/api/upload', first)[0] == 200
    status, _, body = request(server, 'POST', '/api/upload', dict(first, **change))
    assert status == 400, body
    assert not server.has_active_uploads()
    assert server.workspace.inspect_item(first['folder_name'])['revision'] == first['expected_revision']


def test_multibatch_timeout_and_external_revision_change_abort_safely(server, monkeypatch):
    import toolbox.organizer.server as module
    first = upload_payload(server)
    assert request(server, 'POST', '/api/upload', first)[0] == 200
    clock = module.monotonic()
    monkeypatch.setattr(module, 'monotonic', lambda: clock + 61)
    assert not server.has_active_uploads()
    assert server.workspace.inspect_item(first['folder_name'])['revision'] == first['expected_revision']
    assert request(server, 'POST', '/api/upload', first)[0] == 200
    path = server.workspace.root / first['folder_name'] / '主图1x1/a.jpg'
    path.write_bytes(path.read_bytes() + b'external')
    assert request(server, 'POST', '/api/upload', dict(first, batch_index=1))[0] == 409
    assert not server.has_active_uploads()
    assert sorted(p.name for p in path.parent.iterdir()) == ['a.jpg']


@pytest.mark.parametrize('failure', ['complete_rollback', 'incomplete_rollback', 'cleanup', 'inspect', 'callback'])
def test_multibatch_five_state_cleanup_and_committed_retry_protection(server, monkeypatch, failure):
    from toolbox.materials.order_manifest import OrganizerRollbackError
    import toolbox.organizer.workspace as module
    first = upload_payload(server, op_id='start')
    assert request(server, 'POST', '/api/upload', first)[0] == 200
    ws = server.workspace
    actual_inspect, actual_blob = ws.inspect_item, module._blob
    if failure in ('complete_rollback', 'incomplete_rollback'):
        actual_move = module._Transaction.move
        def move(tx, source, target):
            if target.name == 'x_2.jpg':
                if failure == 'incomplete_rollback':
                    (target.parent / 'x.jpg').write_bytes(b'external')
                raise OSError('move failure')
            return actual_move(tx, source, target)
        monkeypatch.setattr(module._Transaction, 'move', move)
    elif failure == 'cleanup':
        monkeypatch.setattr(ws, 'cleanup_upload_stage', lambda *a: (_ for _ in ()).throw(OSError('cleanup failure')))
    elif failure == 'inspect':
        serial = ws.mutation_serial
        def inspect(*a, **kw):
            if ws.mutation_serial > serial:
                raise OSError('inspection failure after commit')
            return actual_inspect(*a, **kw)
        monkeypatch.setattr(ws, 'inspect_item', inspect)
    else:
        server.on_mutated = lambda: (_ for _ in ()).throw(OSError('callback failure'))
    last = dict(first, op_id='finish', batch_index=1)
    status = request(server, 'POST', '/api/upload', last)[0]
    assert status == (409 if failure == 'incomplete_rollback' else 400)
    path = ws.root / first['folder_name']
    if failure == 'complete_rollback':
        assert not server.has_active_uploads() and not server.has_rollback_conflicts()
        assert actual_inspect(first['folder_name'])['revision'] == first['expected_revision']
        assert not list(path.glob('.__upload_stage_*'))
    elif failure == 'incomplete_rollback':
        assert server.has_rollback_conflicts() and server.has_active_uploads()
        assert list(path.glob('.__upload_stage_*'))
        assert request(server)[0] == 200 and server.has_rollback_conflicts()
        assert request(server, 'POST', '/api/upload_abort', {k: v for k, v in first.items() if k != 'op_id'})[0] == 409
        assert request(server, 'POST', '/api/clear_conflict', {'scope': server.scope})[0] == 200
        assert not server.has_rollback_conflicts() and not server.has_active_uploads()
    else:
        assert not server.has_active_uploads()
        assert (path / '主图1x1/x.jpg').exists() and (path / '主图1x1/x_2.jpg').exists()
        assert request(server, 'POST', '/api/upload', last)[0] == 409
        assert not (path / '主图1x1/x_3.jpg').exists()


def test_insert_missing_anchor_maps_to_409_and_cache_is_bounded(server):
    data = upload_payload(server, batch_total=1, mode='insert', before_file='gone.jpg', op_id='anchor')
    assert request(server, 'POST', '/api/upload', data)[0] == 409
    for index in range(66):
        server.perform('clear_conflict', {'op_id': str(index)})
    assert len(server._idempotency) == 64
    server.configure(server.workspace.root, server.space_path, 'same')
    assert not server._idempotency


def test_http_sku_targets_copy_sku_place_auto_organize_and_batch_actions(server):
    from toolbox.organizer.catalog import save_catalog
    root = server.workspace.root
    draft = root / '270176 枫糖裤'
    (draft / '商品图').mkdir(parents=True)
    Image.new('RGB', (120, 120), 'red').save(draft / '商品图/1.jpg')
    Image.new('RGB', (90, 120), 'blue').save(draft / '商品图/1920-1.jpg')
    Image.new('RGB', (80, 120), 'green').save(draft / '商品图/2160.jpg')
    Image.new('RGB', (120, 120), 'yellow').save(root / '1234567890123/extra.jpg')
    save_catalog(server.space_path, [{'item_id': '1000000000099', 'title': '羊毛枫糖裤270176', 'colors': ['旧色']}])

    state = json.loads(request(server)[2])
    scope = state['scope']
    bound_row = next(r for r in state['items'] if r['folder_name'] == '1234567890123')
    draft_row = next(r for r in state['items'] if r['folder_name'] == '270176 枫糖裤')

    # /api/place on single item
    status, _, body = request(server, 'POST', '/api/place', {
        'scope': scope, 'folder_name': '1234567890123', 'expected_revision': bound_row['revision'],
        'op_id': 'op-place-1', 'assignments': [{'relpath': 'extra.jpg', 'target_module': 'images_11'}],
    })
    assert status == 200
    placed = json.loads(body)
    assert placed['modules']['images_11']['ordered_files'] == ['a.jpg', 'extra.jpg']

    # /api/sku_targets + /api/sku (copy_sources=True) + idempotency
    status, _, body = request(server, 'POST', '/api/sku_targets', {
        'scope': scope, 'folder_name': '1234567890123', 'expected_revision': placed['revision'],
        'op_id': 'op-sku-t-1', 'colors': ['金色', '银色'],
    })
    assert status == 200
    targeted = json.loads(body)
    assert targeted['modules']['sku_images']['colors'] == ['金色', '银色']

    sku_payload = {
        'scope': scope, 'folder_name': '1234567890123', 'expected_revision': targeted['revision'],
        'op_id': 'op-sku-copy-1', 'copy_sources': True,
        'mappings': [{'color_name': '金色', 'source_relpath': '主图1x1/a.jpg'}],
    }
    status1, _, body1 = request(server, 'POST', '/api/sku', sku_payload)
    assert status1 == 200 and (root / '1234567890123/主图1x1/a.jpg').is_file()
    assert (root / '1234567890123/SKU图/金色.jpg').is_file()
    status2, _, body2 = request(server, 'POST', '/api/sku', sku_payload)
    assert status2 == 200 and json.loads(body1)['revision'] == json.loads(body2)['revision']

    # /api/auto_organize on draft item
    status, _, body = request(server, 'POST', '/api/auto_organize', {
        'scope': scope, 'folder_name': '270176 枫糖裤', 'expected_revision': draft_row['revision'],
        'op_id': 'op-auto-1',
    })
    assert status == 200
    auto_row = json.loads(body)
    assert auto_row['modules']['images_11']['status'] == 'ready'
    assert auto_row['modules']['images_34']['status'] == 'ready'
    assert auto_row['modules']['long_image']['status'] == 'ready'

    # /api/batch_auto_organize & /api/batch_bind
    status, _, body = request(server, 'POST', '/api/batch_auto_organize', {'scope': scope, 'op_id': 'op-b-org-1'})
    assert status == 200 and json.loads(body)['organized_count'] == 0
    status, _, body = request(server, 'POST', '/api/batch_bind', {'scope': scope, 'op_id': 'op-b-bind-1'})
    assert status == 200 and json.loads(body)['bound_count'] == 1
    assert draft.is_dir()
    assert server.workspace.inspect_item(draft.name)['item_id'] == '1000000000099'


def test_http_size_chart_ocr_approve_idempotency_and_batch_convert_pngs(server):
    from sizechart.parse_chart import Chart
    root = server.workspace.root
    item_dir = root / '1234567890123'
    Image.new('RGB', (100, 100), 'white').save(item_dir / '尺码表.png')
    Image.new('RGBA', (80, 80), (255, 0, 0, 0)).save(item_dir / '主图1x1/extra.png')

    def fake_ocr(path):
        chart = Chart(['尺寸', '胸围'], [['S', '98'], ['M', '102']])
        chart.suspects.add((0, 1))
        return chart

    server.ocr_parser = fake_ocr
    assert request(server, 'GET', '/api/size-chart/ocr?folder_name=1234567890123')[0] == 400
    status, _, body = request(server, 'POST', '/api/size-chart/ocr', {
        'scope': server.scope, 'folder_name': '1234567890123',
    })
    assert status == 200
    ocr = json.loads(body)
    assert ocr['headers'] == ['尺寸', '胸围'] and ocr['suspicious_cells'] == [[0, 1]]
    assert ocr['approved'] is False and ocr['screenshot_sha256']
    assert ocr['review_identity'] == {'sha256': None}

    rev = server.workspace.inspect_item('1234567890123')['revision']
    assert request(server, 'POST', '/api/size-chart/approve', {
        'scope': server.scope, 'folder_name': '1234567890123', 'expected_revision': rev,
        'op_id': 'op-chart-missing-id', 'screenshot_sha256': ocr['screenshot_sha256'],
        'headers': ['尺寸', '胸围'], 'rows': [['S', '98']],
    })[0] == 400
    bad_approve = {
        'scope': server.scope, 'folder_name': '1234567890123', 'expected_revision': rev,
        'op_id': 'op-chart-bad', 'screenshot_sha256': ocr['screenshot_sha256'],
        'review_identity': ocr['review_identity'],
        'headers': ['尺码', '胸围'], 'rows': [['S', '98']],
    }
    assert request(server, 'POST', '/api/size-chart/approve', bad_approve)[0] == 400

    approve_payload = dict(bad_approve, op_id='op-chart-ok', headers=['尺寸', '胸围'], rows=[['S', '98'], ['M', '102']])
    s1, _, b1 = request(server, 'POST', '/api/size-chart/approve', approve_payload)
    assert s1 == 200
    approved = json.loads(b1)
    assert approved['modules']['size_chart']['status'] == 'ready'
    assert approved['modules']['size_chart']['review_status'] == '已审核通过'
    # 幂等重放仍返 200 且 revision 不变
    s2, _, b2 = request(server, 'POST', '/api/size-chart/approve', approve_payload)
    assert s2 == 200 and json.loads(b2)['revision'] == approved['revision']

    # 使用过期 review_identity（即便携带最新 expected_revision）必须返 409
    s_stale, _, _ = request(server, 'POST', '/api/size-chart/approve', {
        'scope': server.scope, 'folder_name': '1234567890123',
        'expected_revision': approved['revision'],
        'op_id': 'op-chart-stale-identity', 'screenshot_sha256': ocr['screenshot_sha256'],
        'review_identity': {'sha256': None},
        'headers': ['尺寸', '胸围'], 'rows': [['S', '77']],
    })
    assert s_stale == 409

    # 已通过后再次 GET/POST ocr (force_ocr=False) 不触发 OCR
    server.ocr_parser = lambda p: (_ for _ in ()).throw(AssertionError('should load saved chart'))
    s3, _, b3 = request(server, 'POST', '/api/size-chart/ocr', {'scope': server.scope, 'folder_name': '1234567890123'})
    assert s3 == 200 and json.loads(b3)['from_saved'] is True and json.loads(b3)['approved'] is True
    assert json.loads(b3)['review_identity']['sha256']

    sb, _, bb = request(server, 'POST', '/api/batch_convert_pngs', {'scope': server.scope, 'op_id': 'op-b-png'})
    assert sb == 200 and json.loads(bb)['total_pngs'] == 1
    assert (item_dir / '主图1x1/extra.jpg').is_file() and (item_dir / '尺码表.png').is_file()


def test_server_read_image_invalidates_thumb_cache_on_same_size_mtime_overwrite(server):
    import os
    from PIL import PngImagePlugin
    rel = '1234567890123/主图1x1/thumb_test.png'
    target = server.workspace.root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    p1 = PngImagePlugin.PngInfo(); p1.add_text('pad', 'A' * 32)
    Image.new('RGB', (400, 400), 'red').save(target, pnginfo=p1)
    thumb1, _ = server.read_image(rel, max_width=320)
    st1 = target.stat()

    tmp_alt = server.workspace.root.parent / 'alt_thumb.png'
    b2 = b''
    for pad_len in range(16, 64):
        p2 = PngImagePlugin.PngInfo(); p2.add_text('pad', 'B' * pad_len)
        Image.new('RGB', (400, 400), 'blue').save(tmp_alt, pnginfo=p2)
        cand = tmp_alt.read_bytes()
        if len(cand) == st1.st_size:
            b2 = cand
            break
    assert len(b2) == st1.st_size
    with target.open('r+b') as fh:
        fh.seek(0); fh.write(b2); fh.truncate()
    os.utime(target, ns=(st1.st_atime_ns, st1.st_mtime_ns))
    thumb2, _ = server.read_image(rel, max_width=320)
    assert thumb2 != thumb1


def test_server_read_image_invalidates_on_unreliable_ctime_overwrite(server, monkeypatch):
    import os
    from PIL import PngImagePlugin
    import toolbox.organizer.server as server_module

    monkeypatch.setattr(server_module, '_reliable_ctime', lambda: False)
    rel = '1234567890123/主图1x1/win_overwrite.png'
    target = server.workspace.root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    p1 = PngImagePlugin.PngInfo(); p1.add_text('pad', 'A' * 32)
    Image.new('RGB', (400, 400), 'red').save(target, pnginfo=p1)
    thumb1, _ = server.read_image(rel, max_width=320)
    full1, _ = server.read_image(rel)
    st1 = target.stat()

    tmp_alt = server.workspace.root.parent / 'win_alt.png'
    b2 = b''
    for pad_len in range(16, 64):
        p2 = PngImagePlugin.PngInfo(); p2.add_text('pad', 'B' * pad_len)
        Image.new('RGB', (400, 400), 'blue').save(tmp_alt, pnginfo=p2)
        cand = tmp_alt.read_bytes()
        if len(cand) == st1.st_size:
            b2 = cand
            break
    assert len(b2) == st1.st_size
    with target.open('r+b') as fh:
        fh.seek(0); fh.write(b2); fh.truncate()
    os.utime(target, ns=(st1.st_atime_ns, st1.st_mtime_ns))
    thumb2, _ = server.read_image(rel, max_width=320)
    full2, _ = server.read_image(rel)
    assert thumb2 != thumb1 and full2 != full1 and full2 == b2

    # 同一文件内容未再改变时，二次读取命中摘要缓存而不重新解码像素
    open_calls = 0
    orig_open = Image.open
    def spy_open(*args, **kwargs):
        nonlocal open_calls
        open_calls += 1
        return orig_open(*args, **kwargs)
    monkeypatch.setattr(server_module.Image, 'open', spy_open)
    thumb2_again, _ = server.read_image(rel, max_width=320)
    assert thumb2_again == thumb2 and open_calls == 0


def test_server_read_image_concurrent_format_swap_does_not_poison_thumb_digest_cache(server, monkeypatch):
    import io
    rel = '1234567890123/主图1x1/race_swap.jpg'
    target = server.workspace.root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (120, 120), 'red').save(target, format='JPEG')
    # 预热 _verified_images，使后续请求以 JPEG 进入 verified 命中路径
    raw_full, mime_full = server.read_image(rel)
    assert mime_full == 'image/jpeg' and raw_full.startswith(b'\xff\xd8')

    png_buf = io.BytesIO()
    Image.new('RGB', (120, 120), 'blue').save(png_buf, format='PNG')
    png_bytes = png_buf.getvalue()

    swapped = False
    path_cls = type(target)
    orig_read_bytes = path_cls.read_bytes

    def racing_read_bytes(self):
        nonlocal swapped
        if not swapped and self == target:
            swapped = True
            target.write_bytes(png_bytes)
        return orig_read_bytes(self)

    monkeypatch.setattr(path_cls, 'read_bytes', racing_read_bytes)
    thumb1, mime1 = server.read_image(rel, max_width=320)
    # 若曾把 PNG 字节标为 image/jpeg，这里会返回 PNG 头；正确实现必须转码或使用与字节一致的 MIME
    assert mime1 == 'image/jpeg' and thumb1.startswith(b'\xff\xd8')
    thumb2, mime2 = server.read_image(rel, max_width=320)
    assert (thumb2, mime2) == (thumb1, mime1)


def test_server_read_image_fullsize_concurrent_format_swap_updates_mime(server, monkeypatch):
    import io
    rel = '1234567890123/主图1x1/full_race.jpg'
    target = server.workspace.root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (120, 120), 'red').save(target, format='JPEG')
    raw_full, mime_full = server.read_image(rel)
    assert mime_full == 'image/jpeg' and raw_full.startswith(b'\xff\xd8')

    png_buf = io.BytesIO()
    Image.new('RGB', (120, 120), 'green').save(png_buf, format='PNG')
    png_bytes = png_buf.getvalue()

    swapped = False
    path_cls = type(target)
    orig_read_bytes = path_cls.read_bytes

    def racing_full_read(self):
        nonlocal swapped
        if not swapped and self == target:
            swapped = True
            target.write_bytes(png_bytes)
        return orig_read_bytes(self)

    monkeypatch.setattr(path_cls, 'read_bytes', racing_full_read)
    raw_swapped, mime_swapped = server.read_image(rel)
    assert raw_swapped == png_bytes and mime_swapped == 'image/png'
