"""只请求本地环回端口；无浏览器、无真实店铺、无外网。"""
import base64
import http.client
import json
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
    payload={'folder_name':'1234567890123','module':'images_11','ordered_files':['a.jpg']}
    assert request(server,'POST','/api/order',payload,headers={'Cookie':cookie.split(';')[0]},token=False)[0]==403
    assert request(server,'POST','/api/order',payload,headers={'Cookie':cookie.split(';')[0]})[0]==200
    # 没有 Cookie 的脚本亦可直接用受控 Token 头。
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
    payload={'folder_name':'1234567890123','module':'images_11','ordered_files':['a.jpg']}
    assert request(server,'POST','/api/order',payload)[0]==409
    assert not (server.workspace.root/'1234567890123/主图1x1/.order.json').exists()
    assert request(server)[0]==200 and not mutations
    server.write_guard=lambda:None
    assert request(server,'POST','/api/order',payload)[0]==200 and mutations==[True]


def test_stale_space_scope_denied_and_index_import_in_memory(server):
    old_scope=server.scope
    server.configure(server.workspace.root,server.space_path,'新空间')
    assert request(server,'POST','/api/order',{'scope':old_scope})[0]==409
    table='商品ID,标题,颜色\n1234567890123,肖邦,黑色;白色\n'.encode('utf-8-sig')
    status,_,body=request(server,'POST','/api/catalog_import',{'filename':'商品.csv','content_base64':base64.b64encode(table).decode()})
    assert status==200 and json.loads(body)['imported']==1
    assert not list(server.workspace.root.glob('*.csv'))
    assert json.loads(request(server)[2])['items'][0]['catalog_match']['colors']==['黑色','白色']


def test_xss_text_not_embedded_in_html_and_frontend_has_no_html_sinks(server):
    attack='<img src=x onerror=alert(1)>'
    (server.workspace.root/attack).mkdir()
    from toolbox.organizer.catalog import save_catalog
    save_catalog(server.space_path,[{'item_id':'1234567890123','title':attack,'colors':[attack]}])
    status,_,page=request(server,path='/')
    assert status==200 and attack.encode() not in page
    api=json.loads(request(server)[2])
    assert attack in [v['folder_name'] for v in api['items']]
    assert api['items'][0]['catalog_match'] is None or api['items'][0]['catalog_match']['title']==attack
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
