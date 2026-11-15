"""127.0.0.1 临时受控会话。无 CORS、无任意路径文件接口、无外网资源。"""
import base64
import hmac
import json
import secrets
import threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from toolbox.compat import sanitize
from toolbox.gui.data_layout import checked_path
from .catalog import (import_catalog_bytes, load_catalog, search_catalog, sync_catalog_from_space,
                      update_catalog)
from .workspace import MaterialWorkspace, IMAGE_EXTENSIONS


ASSETS = Path(__file__).parent / 'static'
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'"
MAX_BODY = 24 * 1024 * 1024
WRITE_ACTIONS = {'bind', 'convert', 'route', 'order', 'renumber', 'sku', 'extract', 'review_save',
                 'catalog_import', 'catalog_sync', 'sync_tasks'}


def _equal(left, right):
    return hmac.compare_digest(left.encode('utf-8'), right.encode('utf-8'))


class OrganizerConflict(RuntimeError):
    pass


class OrganizerServer:
    def __init__(self, material_root, space_path, *, space_name='模拟空间', write_guard=None,
                 on_mutated=None, sync_tasks=None, request_handler=None, ocr_parser=None):
        self._lock = threading.RLock()
        self.token = secrets.token_urlsafe(32)
        self.cookie = secrets.token_urlsafe(32)
        self.write_guard = write_guard or (lambda: None)
        self.on_mutated = on_mutated or (lambda: None)
        self.sync_tasks = sync_tasks
        self.request_handler = request_handler
        self.ocr_parser = ocr_parser
        self._closed = False
        self.configure(material_root, space_path, space_name)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.0'

            def log_message(self, *args):
                # 首次 URL 含凭证，标准访问日志完全关闭。
                pass

            def _reply(self, status, body=b'', content_type='application/json; charset=utf-8', extra=()):
                if not isinstance(body, bytes):
                    body = json.dumps(body, ensure_ascii=False).encode('utf-8')
                self.send_response(status)
                for name, value in [('Content-Type', content_type), ('Content-Length', str(len(body))),
                                    ('Content-Security-Policy', CSP), ('X-Content-Type-Options', 'nosniff'),
                                    ('Cache-Control', 'no-store'), ('Referrer-Policy', 'no-referrer'),
                                    ('X-Frame-Options', 'DENY')] + list(extra):
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def _authenticated(self, post=False):
                host = '127.0.0.1:{}'.format(owner.port)
                if self.headers.get_all('Host', []) != [host]:
                    return False
                for name in ('Origin', 'Referer'):
                    values = self.headers.get_all(name, [])
                    if len(values) > 1:
                        return False
                    for value in values:
                        try:
                            parts = urlsplit(value)
                            if (parts.scheme != 'http' or parts.netloc != host or parts.username
                                    or parts.password or (name == 'Origin' and value != owner.base_url)):
                                return False
                        except ValueError:
                            return False
                if self.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site'):
                    return False
                supplied = self.headers.get('X-Organizer-Token', '')
                direct = _equal(supplied, owner.token)
                cookie = SimpleCookie()
                try:
                    cookie.load(self.headers.get('Cookie', ''))
                    value = cookie.get('organizer_session')
                    session = bool(value) and _equal(value.value, owner.cookie)
                except (ValueError, TypeError):
                    session = False
                if post:
                    # 直接 Token 头也用于无 Cookie 离线 API；浏览器凭据含 Cookie 时同样需要该头。
                    return direct and (session or not self.headers.get('Cookie'))
                return direct or session

            def _handle(self, post=False):
                try:
                    parts = urlsplit(self.path)
                    if parts.scheme or parts.netloc or parts.fragment:
                        raise ValueError('只允许本机相对请求路径')
                    path = parts.path
                    # Bootstrap 仅接受确切的本机 Host、同源与唯一 token 参数。
                    if not post and path == '/' and parts.query:
                        supplied = parse_qs(parts.query, keep_blank_values=True)
                        if (set(supplied) == {'token'} and len(supplied['token']) == 1
                                and _equal(supplied['token'][0], owner.token)):
                            # 借助临时请求头复用边界检查，不把 query token 用作 API 凭据。
                            self.headers['X-Organizer-Token'] = supplied['token'][0]
                            if self._authenticated():
                                self._reply(302, b'', extra=[('Location', '/'), ('Set-Cookie',
                                    'organizer_session={}; HttpOnly; SameSite=Strict; Path=/'.format(owner.cookie))])
                                return
                        self._reply(403, {'error': '会话凭证或来源不合法'})
                        return
                    if not self._authenticated(post):
                        self._reply(403, {'error': '会话凭证或来源不合法'})
                        return
                    if post:
                        if not path.startswith('/api/') or parts.query:
                            raise ValueError('未知写入路径')
                        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                            raise ValueError('请求必须有唯一 Content-Length')
                        size = int(self.headers['Content-Length'])
                        if not 0 < size <= MAX_BODY:
                            raise ValueError('请求数据大小不合格（最多24MB）')
                        if self.headers.get_content_type() != 'application/json':
                            raise ValueError('请求必须是 JSON')
                        raw = self.rfile.read(size)
                        if len(raw) != size:
                            raise ValueError('请求数据不完整')
                        data = json.loads(raw.decode('utf-8'))
                        if not isinstance(data, dict):
                            raise ValueError('请求必须是 JSON 对象')
                        result = owner.request(path[5:], data)
                        self._reply(200, result)
                    elif path in ('/', '/app.js', '/app.css'):
                        name = {'/': 'index.html', '/app.js': 'app.js', '/app.css': 'app.css'}[path]
                        types = {'index.html': 'text/html; charset=utf-8', 'app.js': 'text/javascript; charset=utf-8', 'app.css': 'text/css; charset=utf-8'}
                        self._reply(200, (ASSETS / name).read_bytes(), types[name])
                    elif path == '/image':
                        parameters = parse_qs(parts.query)
                        if set(parameters) != {'path'} or len(parameters['path']) != 1:
                            raise ValueError('图片路径不合法')
                        with owner._lock:
                            content, mime = owner.read_image(parameters['path'][0])
                        self._reply(200, content, mime)
                    elif path.startswith('/api/'):
                        data = {k: values[0] for k, values in parse_qs(parts.query).items() if len(values) == 1}
                        result = owner.request(path[5:], data, readonly=True)
                        self._reply(200, result)
                    else:
                        self._reply(403, {'error': '只允许整理台资源和受控图片路径'})
                except OrganizerConflict as exc:
                    self._reply(409, {'error': sanitize(str(exc))})
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    self._reply(400, {'error': sanitize(str(exc))})
                except Exception as exc:
                    self._reply(500, {'error': sanitize(str(exc))})

            def do_GET(self):
                self.connection.settimeout(10)
                self._handle()

            def do_POST(self):
                self.connection.settimeout(10)
                self._handle(post=True)

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_port
        self.base_url = 'http://127.0.0.1:{}'.format(self.port)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': .05},
                                       name='toolbox-organizer', daemon=True)
        self.thread.start()

    @property
    def bootstrap_url(self):
        return self.base_url + '/?token=' + self.token

    def configure(self, material_root, space_path, space_name):
        workspace = MaterialWorkspace(material_root)
        space = Path(space_path).absolute()
        checked_path(space, space, directory=True)
        load_catalog(space)
        with self._lock:
            self.workspace, self.space_path, self.space_name = workspace, space, space_name
            self.scope = secrets.token_urlsafe(16)

    def request(self, action, data, readonly=False):
        if readonly and action in WRITE_ACTIONS:
            raise ValueError('写操作必须使用 POST')
        if self.request_handler is not None:
            return self.request_handler(action, data, readonly)
        with self._lock:
            return self.perform(action, data, readonly)

    def perform(self, action, data, readonly=False):
        """读写与切店配置共用锁；允许 request 的嵌套调用。"""
        with self._lock:
            if self._closed:
                raise OrganizerConflict('整理台已关闭')
            if readonly and action in WRITE_ACTIONS:
                raise ValueError('写操作必须使用 POST')
            if data.get('scope') is not None and data['scope'] != self.scope:
                raise OrganizerConflict('店铺空间或素材目录已切换，请刷新后操作')
            if action in WRITE_ACTIONS:
                reason = self._write_reason()
                if reason is False or isinstance(reason, str) and reason:
                    raise OrganizerConflict(reason or '正在跑批或切换空间，暂时禁止整理写入')
            entries = load_catalog(self.space_path)
            ws = self.workspace
            folder = data.get('folder_name')
            result = None
            if action == 'state':
                reason = self._write_reason()
                return {'space_name': self.space_name, 'root': str(ws.root), 'scope': self.scope,
                        'csrf_token': self.token, 'write_locked': bool(reason is False or isinstance(reason, str) and reason),
                        'items': ws.list_items(entries)}
            if action == 'item':
                return ws.inspect_item(folder, entries)
            if action == 'catalog_search':
                return search_catalog(entries, data.get('query', ''), 20)
            if action == 'catalog_import':
                raw = base64.b64decode(data['content_base64'], validate=True)
                imported = import_catalog_bytes(data['filename'], raw)
                update_catalog(self.space_path, imported['entries'])
                result = {'imported': len(imported['entries']), 'warnings': imported['warnings']}
            elif action == 'catalog_sync':
                result = sync_catalog_from_space(self.space_path)
            elif action == 'sync_tasks':
                if self.sync_tasks is None:
                    raise ValueError('请从桌面工具箱打开整理台后同步任务')
                result = self.sync_tasks()
            elif action == 'bind':
                result = ws.bind_item_id(folder, data['item_id'], data.get('note'))
                folder = result['folder_name']
            elif action == 'convert':
                result = ws.convert_pngs(folder, data.get('files'))
            elif action == 'route':
                result = ws.route_loose_files(folder, data.get('assignments'))
            elif action == 'order':
                result = ws.save_order(folder, data['module'], data['ordered_files'], data.get('disabled_files', []))
            elif action == 'renumber':
                result = ws.renumber_files(folder, data['module'])
            elif action == 'sku':
                result = ws.apply_sku_mapping(folder, data['mappings'])
            elif action == 'candidates':
                return ws.scan_size_chart_candidates(folder)
            elif action == 'extract':
                result = ws.extract_size_chart(folder, data['source_relpath'], crop_box=data.get('crop_box'))
            elif action == 'recognize':
                value = ws.recognize_size_chart(folder, parser=self.ocr_parser, crop_box=data.get('crop_box'),
                                                weight_jin_to_kg=data.get('weight_jin_to_kg', False))
                for name in ('preview_png', 'source_preview_png'):
                    value[name] = 'data:image/png;base64,' + base64.b64encode(value[name]).decode('ascii')
                return value
            elif action == 'review_save':
                result = ws.save_size_chart_review(folder, data['headers'], data['rows'],
                    screenshot_sha256=data['screenshot_sha256'], review_identity=data['review_identity'],
                    processing=data.get('processing'), confirmed=data.get('confirmed', False))
            else:
                raise ValueError('未知整理台操作')
            if action in WRITE_ACTIONS:
                self.on_mutated()
            if folder and isinstance(result, dict) and 'folder_name' in result:
                result = ws.inspect_item(folder, load_catalog(self.space_path))
            return result

    def _write_reason(self):
        try:
            return self.write_guard()
        except RuntimeError as exc:
            return str(exc)

    def read_image(self, relative):
        path = Path(relative)
        if path.is_absolute() or len(path.parts) < 2 or '..' in path.parts or '\\' in relative:
            raise ValueError('图片路径越界')
        item = self.workspace._item(path.parts[0])
        source = self.workspace._source(item, Path(*path.parts[1:]).as_posix())
        if source.suffix.lower() not in IMAGE_EXTENSIONS:
            raise ValueError('只允许素材图片')
        with Image.open(source) as image:
            image.verify()
            kind = image.format
        if kind not in ('JPEG', 'PNG', 'WEBP'):
            raise ValueError('只允许真实 JPG/PNG/WebP 素材图片')
        return source.read_bytes(), {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp'}[kind]

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        if self.thread.is_alive():
            raise RuntimeError('整理台 HTTP 线程未安全停止')
