"""127.0.0.1 临时受控会话。无 CORS、无任意路径文件接口、无外网资源。"""
import base64
import hmac
import hashlib
import copy
import io
from collections import OrderedDict
from time import monotonic
import json
import os
import secrets
import socket
import threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from PIL import Image, ImageOps

from toolbox.compat import sanitize
from toolbox.gui.data_layout import checked_path, validated_material_root
from toolbox.models import MODULE_ORDER
from .catalog import (import_catalog_bytes, load_catalog, search_catalog, sync_catalog_from_space,
                      update_catalog)
from .workspace import MaterialWorkspace, IMAGE_EXTENSIONS, UploadAnchorConflict, _header_orientation
from toolbox.materials.order_manifest import OrganizerRollbackError, validate_filename


ASSETS = Path(__file__).parent / 'static'
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'"
MAX_BODY = 24 * 1024 * 1024
ACTION_ALIASES = {
    'detail/split-preview': 'detail_split_preview',
    'detail/split-tall': 'detail_split_tall',
    'detail/undo-split': 'detail_undo_split',
    'size-chart/candidates': 'candidates',
    'size-chart/extract': 'extract',
    'size-chart/ocr': 'chart_ocr',
    'size-chart/approve': 'chart_approve',
}
SINGLE_ITEM_WRITE_ACTIONS = {'detail_split_tall', 'detail_undo_split', 'bind', 'convert', 'route', 'order', 'renumber', 'sku', 'sku_targets', 'place', 'auto_organize', 'extract', 'chart_approve', 'clear', 'upload'}
WRITE_ACTIONS = SINGLE_ITEM_WRITE_ACTIONS | {'batch_auto_organize', 'batch_bind', 'batch_convert_pngs', 'upload_abort', 'clear_conflict', 'catalog_import', 'catalog_sync', 'sync_tasks', 'sync_live_skus'}
POST_ONLY_ACTIONS = WRITE_ACTIONS | {'chart_ocr', 'detail_split_preview', 'candidates'}


def _equal(left, right):
    return hmac.compare_digest(left.encode('utf-8'), right.encode('utf-8'))


def _reliable_ctime():
    # Windows Python 3.11 中 st_ctime_ns 是创建时间，原地覆写且保持 mtime 时不会变化。
    return os.name != 'nt'


class OrganizerConflict(RuntimeError):
    pass


class OrganizerServer:
    def __init__(self, material_root, space_path, *, space_name='模拟空间', write_guard=None,
                 on_mutated=None, sync_tasks=None, sync_live_skus=None, request_handler=None,
                 workspace=None, ocr_parser=None, listen=True, cleanup=True):
        self._lock = threading.RLock()
        self._image_lock = threading.Lock()
        self._socket_lock = threading.Lock()
        self._active_sockets = set()
        self._verified_images = OrderedDict()
        self._thumb_cache = OrderedDict()
        self._thumb_by_digest = OrderedDict()
        self._prewarm_stop = threading.Event()
        self._prewarm_thread = None
        self.token = secrets.token_urlsafe(32)
        self.cookie = secrets.token_urlsafe(32)
        self.write_guard = write_guard or (lambda: None)
        self.on_mutated = on_mutated or (lambda: None)
        self.sync_tasks = sync_tasks
        self.sync_live_skus = sync_live_skus
        self.request_handler = request_handler
        self.ocr_parser = ocr_parser
        self._closed = False
        self.configure(material_root, space_path, space_name, workspace=workspace, cleanup=cleanup)
        self.httpd = self.thread = self.port = None
        self.base_url = ''
        if listen:
            self.start_http()

    def start_http(self):
        if self.httpd is not None:
            return
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                # 首次 URL 含凭证，标准访问日志完全关闭。
                pass

            def setup(self):
                super().setup()
                conn = self.connection
                try:
                    conn.settimeout(15)
                except (AttributeError, OSError):
                    pass
                with owner._socket_lock:
                    if owner._closed:
                        self.close_connection = True
                    else:
                        owner._active_sockets.add(conn)

            def finish(self):
                with owner._socket_lock:
                    owner._active_sockets.discard(self.connection)
                super().finish()

            def handle(self):
                try:
                    super().handle()
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError):
                    self.close_connection = True
                except OSError:
                    if owner._closed:
                        self.close_connection = True
                    else:
                        raise

            def _reply(self, status, body=b'', content_type='application/json; charset=utf-8',
                       extra=(), cache_control='no-store'):
                if not isinstance(body, bytes):
                    body = json.dumps(body, ensure_ascii=False).encode('utf-8')
                should_close = self.close_connection or status >= 400 or status == 302 or owner._closed
                if should_close:
                    self.close_connection = True
                    conn_headers = [('Connection', 'close')]
                else:
                    conn_headers = [('Connection', 'keep-alive'), ('Keep-Alive', 'timeout=15, max=1000')]
                self.send_response(status)
                for name, value in [('Content-Type', content_type), ('Content-Length', str(len(body))),
                                    ('Content-Security-Policy', CSP), ('X-Content-Type-Options', 'nosniff'),
                                    ('Cache-Control', cache_control), ('Referrer-Policy', 'no-referrer'),
                                    ('X-Frame-Options', 'DENY')] + conn_headers + list(extra):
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
                        action = ACTION_ALIASES.get(path[5:], path[5:])
                        if action in SINGLE_ITEM_WRITE_ACTIONS and (not isinstance(data.get('expected_revision'), str) or not data['expected_revision'].strip()):
                            raise ValueError('单款写请求必须携带 expected_revision')
                        result = owner.request(action, data)
                        self._reply(200, result)
                    elif path in ('/', '/app.js', '/app.css'):
                        name = {'/': 'index.html', '/app.js': 'app.js', '/app.css': 'app.css'}[path]
                        types = {'index.html': 'text/html; charset=utf-8', 'app.js': 'text/javascript; charset=utf-8', 'app.css': 'text/css; charset=utf-8'}
                        self._reply(200, (ASSETS / name).read_bytes(), types[name])
                    elif path == '/image':
                        parameters = parse_qs(parts.query, keep_blank_values=True)
                        if not ('path' in parameters and set(parameters) <= {'path', 'v', 'w', 'scope'}) or any(len(v) != 1 for v in parameters.values()):
                            raise ValueError('图片路径不合法')
                        max_width = None
                        if 'w' in parameters:
                            width_str = parameters['w'][0]
                            if width_str not in ('160', '320', '750'):
                                raise ValueError('缩略图尺寸不合法')
                            max_width = int(width_str)
                        content, mime = owner.read_scoped_image(
                            parameters['path'][0], max_width=max_width, scope=parameters.get('scope', [None])[0])
                        version = parameters.get('v', [''])[0]
                        cache_hdr = 'private, max-age=3600, immutable' if version else 'no-store'
                        self._reply(200, content, mime, cache_control=cache_hdr)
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
                try:
                    self.connection.settimeout(15)
                except (AttributeError, OSError):
                    pass
                self._handle()

            def do_POST(self):
                try:
                    self.connection.settimeout(15)
                except (AttributeError, OSError):
                    pass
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
        return self.base_url + '/?token=' + self.token if self.httpd else '/'

    @staticmethod
    def _normalize_focus(*, folder=None, item_id=None, module=None):
        folder_val = str(folder).strip() if folder else ''
        item_val = str(item_id).strip() if item_id else ''
        mod_val = str(module).strip() if module else ''
        if mod_val and mod_val not in MODULE_ORDER:
            raise ValueError('未知素材模块：' + mod_val)
        if not (folder_val or item_val or mod_val):
            return None
        return {'folder': folder_val, 'item_id': item_val, 'module': mod_val}

    def set_initial_focus(self, *, folder=None, item_id=None, module=None):
        with self._lock:
            self._initial_focus = self._normalize_focus(folder=folder, item_id=item_id, module=module)

    def bootstrap_url_for(self, *, folder=None, item_id=None, module=None):
        focus = self._normalize_focus(folder=folder, item_id=item_id, module=module)
        if not focus:
            return self.bootstrap_url
        params = [(k, v) for k, v in (('folder', focus['folder']), ('item_id', focus['item_id']), ('module', focus['module'])) if v]
        return self.bootstrap_url + '#' + urlencode(params)

    @property
    def scope(self):
        return self._image_target[0]

    @property
    def workspace(self):
        return self._image_target[1]

    def configure(self, material_root, space_path, space_name, *, workspace=None, cleanup=True):
        with self._lock:
            if getattr(self, '_rollback_conflicts', {}):
                raise OrganizerConflict('存在回滚冲突待人工核对，请先确认解除')
            if not cleanup and getattr(self, '_upload_sessions', {}):
                raise OrganizerConflict('存在分批导入，请等待完成或取消')
            target_root = validated_material_root(material_root)
            space = Path(space_path).absolute()
            checked_path(space, space, directory=True)
            load_catalog(space)
            if workspace is None:
                previous = getattr(self, 'workspace', None)
                workspace = (previous if previous is not None and previous.root == target_root else
                             MaterialWorkspace(target_root, cleanup=False))
            elif workspace.root != target_root:
                raise ValueError('素材工作区路径不匹配')
            old_stop = getattr(self, '_prewarm_stop', None)
            if old_stop is not None:
                old_stop.set()
            old_thread = getattr(self, '_prewarm_thread', None)
            if old_thread is not None and old_thread.is_alive():
                old_thread.join(timeout=1)
            self._prewarm_stop = threading.Event()
            self._prewarm_thread = None
            for batch_id, session in list(getattr(self, '_upload_sessions', {}).items()):
                self.workspace.cleanup_upload_stage(session['folder_name'], batch_id)
                del self._upload_sessions[batch_id]
            if cleanup:
                workspace._cleanup_expired_stages()
            self.space_path, self.space_name = space, space_name
            self._idempotency = OrderedDict()
            self._upload_sessions = {}
            self._rollback_conflicts = {}
            self._initial_focus = None
            # Publish the scope and its workspace together for concurrent image reads.
            self._image_target = (secrets.token_urlsafe(16), workspace)

    def _expire_uploads(self):
        for batch_id, session in list(self._upload_sessions.items()):
            if not session['committing'] and monotonic() - session['updated_at'] > 60:
                self.workspace.cleanup_upload_stage(session['folder_name'], batch_id)
                del self._upload_sessions[batch_id]

    def has_active_uploads(self, *, expire=True):
        if not self._upload_sessions:
            return False
        with self._lock:
            if expire:
                self._expire_uploads()
            return bool(self._upload_sessions)

    def has_rollback_conflicts(self):
        if not self._rollback_conflicts:
            return False
        with self._lock:
            return bool(self._rollback_conflicts)

    def _remember(self, key, action, digest, result):
        if key is not None:
            self._idempotency[key] = (action, digest, copy.deepcopy(result))
            self._idempotency.move_to_end(key)
            while len(self._idempotency) > 64:
                self._idempotency.popitem(last=False)

    def _upload(self, data):
        ws, folder = self.workspace, data['folder_name']
        batch_total, batch_index = data.get('batch_total', 1), data.get('batch_index', 0)
        batch_id = data.get('batch_id')
        session = self._upload_sessions.get(batch_id)
        try:
            ws._validate_batch(batch_index, batch_total)
            if batch_id is not None:
                ws._stage_path(folder, batch_id)
            if batch_total == 1 and session is None:
                return ws.upload_files(folder, data['module'], data['files'], mode=data.get('mode', 'append'),
                    target_file=data.get('target_file'), before_file=data.get('before_file'), color_name=data.get('color_name'))
            ws._stage_path(folder, batch_id)
            frozen = {name: data.get(name) for name in ('folder_name', 'module', 'batch_id', 'target_file', 'before_file', 'color_name')}
            frozen.update(scope=self.scope, base_revision=data.get('expected_revision') or ws.item_revision(folder),
                          batch_total=batch_total, mode=data.get('mode', 'append'))
            if session is None:
                ws.create_upload_stage(folder, batch_id, frozen)
                session = dict(frozen, received=set(), updated_at=monotonic(), committing=False)
                self._upload_sessions[batch_id] = session
            elif any(session[name] != value for name, value in frozen.items()):
                raise ValueError('分批导入会话参数不允许变化')
            digest = hashlib.sha256(json.dumps(data['files'], ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
            ws.append_upload_stage(folder, batch_id, batch_index, digest, data['files'], data['module'])
            session['received'].add(batch_index)
            session['updated_at'] = monotonic()
            if session['received'] != set(range(batch_total)):
                return {'staged': True, 'batch_id': batch_id, 'received': sorted(session['received']),
                        'batch_total': batch_total, 'revision': session['base_revision']}
            session['committing'] = True
            if ws.item_revision(folder) != session['base_revision']:
                raise OrganizerConflict('导入期间素材版本已改变，请刷新后操作')
            serial = ws.mutation_serial
            try:
                result = ws.commit_upload_stage(folder, batch_id)
            except BaseException:
                if ws.mutation_serial != serial:
                    self._upload_sessions.pop(batch_id, None)  # 已落盘，收尾失败也不能重新提交。
                raise
            self._upload_sessions.pop(batch_id, None)
            return result
        except OrganizerRollbackError:
            if session is not None:
                session['committing'] = True  # 保留暂存现场，不参与超时清理。
            raise
        except BaseException:
            if session is not None and session['folder_name'] == folder and batch_id in self._upload_sessions:
                ws.cleanup_upload_stage(session['folder_name'], batch_id)
                self._upload_sessions.pop(batch_id, None)
            raise

    def request(self, action, data, readonly=False, *, dispatch=None):
        action = ACTION_ALIASES.get(action, action)
        if readonly and action in POST_ONLY_ACTIONS:
            raise ValueError('该操作必须使用 POST')
        handler = dispatch or self.request_handler
        if handler is not None:
            return handler(action, data, readonly)
        with self._lock:
            return self.perform(action, data, readonly)

    def perform(self, action, data, readonly=False, *, read_effects=True):
        """鉴权之后串行校验幂等、版本、会话与磁盘事务。"""
        action = ACTION_ALIASES.get(action, action)
        with self._lock:
            if self._closed:
                raise OrganizerConflict('整理台已关闭')
            if readonly and action in POST_ONLY_ACTIONS:
                raise ValueError('该操作必须使用 POST')
            if data.get('scope') is not None and data['scope'] != self.scope:
                raise OrganizerConflict('店铺空间或素材目录已切换，请刷新后操作')
            if read_effects:
                self._expire_uploads()
            key, digest = None, None
            if action in WRITE_ACTIONS:
                reason = self._write_reason()
                if reason is False or isinstance(reason, str) and reason:
                    raise OrganizerConflict(reason or '正在跑批或切换空间，暂时禁止整理写入')
                if 'op_id' in data:
                    if not isinstance(data['op_id'], str) or not data['op_id'].strip():
                        raise ValueError('op_id 必须是非空字符串')
                    key = (self.scope, data['op_id'])
                    digest = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
                    cached = self._idempotency.get(key)
                    if cached is not None:
                        if cached[:2] != (action, digest):
                            raise ValueError('同一 op_id 不允许复用不同动作或载荷')
                        if cached[2] == 'committed_refresh_required':
                            raise OrganizerConflict('操作已提交落盘，请刷新页面同步最新状态')
                        return copy.deepcopy(cached[2])
                old_stop = getattr(self, '_prewarm_stop', None)
                if old_stop is not None:
                    old_stop.set()
                old_thread = getattr(self, '_prewarm_thread', None)
                if old_thread is not None and old_thread.is_alive():
                    old_thread.join(timeout=1.0)
            ws, folder = self.workspace, data.get('folder_name')
            fast = data.get('fast') in (True, 1, '1', 'true', 'True')
            with ws.fast_mode(fast):
                if action in SINGLE_ITEM_WRITE_ACTIONS:
                    if folder in self._rollback_conflicts:
                        raise OrganizerConflict('该款存在回滚冲突待人工核对，请先确认解除')
                    for session in self._upload_sessions.values():
                        if session['folder_name'] == folder and not (action == 'upload' and session['batch_id'] == data.get('batch_id')):
                            raise OrganizerConflict('该款正在分批导入图片，请等待完成或取消')
                    expected = data.get('expected_revision')
                    if expected is not None and ws.item_revision(folder) != expected:
                        # 后续批次版本失效同样中止暂存，正式素材不改动。
                        session = self._upload_sessions.get(data.get('batch_id')) if action == 'upload' else None
                        if session is not None and not session['committing']:
                            ws.cleanup_upload_stage(session['folder_name'], session['batch_id'])
                            del self._upload_sessions[session['batch_id']]
                        raise OrganizerConflict('素材版本已改变，请刷新后操作')
                entries = load_catalog(self.space_path)
                if action == 'state':
                    reason = self._write_reason()
                    initial_focus = self._initial_focus if read_effects else None
                    if read_effects:
                        self._initial_focus = None
                    payload = {'space_name': self.space_name, 'root': str(ws.root), 'scope': self.scope,
                               'csrf_token': self.token, 'min_item_id_digits': ws.settings.min_item_id_digits,
                               'write_locked': bool(reason is False or isinstance(reason, str) and reason),
                               'catalog_count': len(entries), 'active_uploads': [dict(s, received=sorted(s['received'])) for s in self._upload_sessions.values()],
                               'rollback_conflicts': list(self._rollback_conflicts.values()), 'items': ws.list_items(entries)}
                    if initial_focus is not None:
                        payload['initial_focus'] = initial_focus
                    if fast and read_effects:
                        self._schedule_prewarm(ws, payload['items'], self.scope)
                    return payload
                if action == 'item':
                    return ws.inspect_item(folder, entries)
                if action == 'catalog_search':
                    return search_catalog(entries, data.get('query', ''), 20)
                if action == 'candidates':
                    return ws.scan_size_chart_candidates(folder)
                if action == 'detail_split_preview':
                    return ws.preview_detail_split(folder, data['target_file'])
                if action == 'chart_ocr':
                    return ws.recognize_size_chart(
                        folder,
                        force_ocr=bool(data.get('force_ocr', False)),
                        weight_jin_to_kg=bool(data.get('weight_jin_to_kg', False)),
                        ocr_parser=self.ocr_parser,
                    )
                serial = ws.mutation_serial
                committed = False
                try:
                    result = None
                    if action == 'catalog_import':
                        raw = base64.b64decode(data['content_base64'], validate=True)
                        imported = import_catalog_bytes(data['filename'], raw)
                        update_catalog(self.space_path, imported['entries'])
                        committed = True
                        result = {'imported': len(imported['entries']), 'warnings': imported['warnings']}
                    elif action == 'catalog_sync':
                        result = sync_catalog_from_space(self.space_path)
                        committed = True
                    elif action == 'sync_tasks':
                        if self._upload_sessions or self._rollback_conflicts:
                            raise OrganizerConflict('存在分批导入或回滚冲突，请等待完成或确认解除')
                        if self.sync_tasks is None:
                            raise ValueError('请从桌面工具箱打开整理台后同步任务')
                        only_ready = data.get('only_ready', False)
                        if type(only_ready) is not bool:
                            raise ValueError('only_ready 必须为布尔值')
                        result = self.sync_tasks(only_ready=True) if only_ready else self.sync_tasks()
                        committed = True
                    elif action == 'upload_abort':
                        session = self._upload_sessions.get(data['batch_id'])
                        ws._stage_path(folder, data['batch_id'])
                        if session is not None:
                            if session['folder_name'] != folder:
                                raise ValueError('导入会话款目录不匹配')
                            if session['committing']:
                                raise OrganizerConflict('提交或回滚冲突现场不可取消，请先人工核对')
                            ws.cleanup_upload_stage(folder, data['batch_id'])
                            del self._upload_sessions[data['batch_id']]
                        result = {'aborted': True}
                    elif action == 'clear_conflict':
                        names = [folder] if folder else list(self._rollback_conflicts)
                        for name in names:
                            self._rollback_conflicts.pop(name, None)
                            for batch_id, session in list(self._upload_sessions.items()):
                                if session['folder_name'] == name and session['committing']:
                                    del self._upload_sessions[batch_id]  # 人工已核对；保留磁盘证据。
                        result = {'cleared': names}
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
                        result = ws.apply_sku_mapping(folder, data['mappings'], copy_sources=bool(data.get('copy_sources', False)))
                    elif action == 'sku_targets':
                        result = ws.save_sku_targets(folder, data.get('colors', []), rename_from=data.get('rename_from'),
                                                     remove_deleted_files=bool(data.get('remove_deleted_files', False)),
                                                     removed_colors=data.get('removed_colors'),
                                                     reset_to_catalog=bool(data.get('reset_to_catalog', False)))
                    elif action == 'place':
                        result = ws.place_candidates(folder, data['assignments'])
                    elif action == 'auto_organize':
                        result = ws.auto_organize_item(folder, force=True)
                    elif action == 'batch_auto_organize':
                        if self._upload_sessions or self._rollback_conflicts:
                            raise OrganizerConflict('存在分批导入或回滚冲突，请等待完成或确认解除')
                        result = ws.batch_auto_organize()
                    elif action == 'batch_bind':
                        if self._upload_sessions or self._rollback_conflicts:
                            raise OrganizerConflict('存在分批导入或回滚冲突，请等待完成或确认解除')
                        result = ws.batch_bind_catalog(entries)
                    elif action == 'batch_convert_pngs':
                        if self._upload_sessions or self._rollback_conflicts:
                            raise OrganizerConflict('存在分批导入或回滚冲突，请等待完成或确认解除')
                        result = ws.batch_convert_pngs()
                    elif action == 'sync_live_skus':
                        if self._upload_sessions or self._rollback_conflicts:
                            raise OrganizerConflict('存在分批导入或回滚冲突，请等待完成或确认解除')
                        if self.sync_live_skus is None:
                            raise ValueError('请从桌面工具箱（真实模式）打开整理台后再从后台读取 SKU')
                        result = self.sync_live_skus(data)
                        committed = True
                    elif action == 'extract':
                        result = ws.extract_size_chart(folder, data['source_relpath'], crop_box=data.get('crop_box'))
                    elif action == 'chart_approve':
                        if 'review_identity' not in data:
                            raise ValueError('审尺码保存必须携带有效的 review_identity')
                        from .workspace import _validate_review_identity
                        expected_review_identity = _validate_review_identity(data['review_identity'])
                        result = ws.approve_size_chart(
                            folder,
                            screenshot_sha256=data.get('screenshot_sha256'),
                            headers=data.get('headers'),
                            rows=data.get('rows'),
                            processing=data.get('processing'),
                            expected_review_identity=expected_review_identity,
                        )
                    elif action == 'detail_split_tall':
                        result = ws.split_tall_details(folder, files=data.get('files'),
                                                       allow_fallback=data.get('allow_fallback') is True,
                                                       custom_cuts=data.get('custom_cuts'))
                    elif action == 'detail_undo_split':
                        result = ws.undo_detail_split(folder, split_id=data.get('split_id'))
                    elif action == 'clear':
                        result = ws.clear_module(folder, data['module'])
                    elif action == 'upload':
                        result = self._upload(data)
                    else:
                        raise ValueError('未知整理台操作')
                    if (action in WRITE_ACTIONS and not (isinstance(result, dict) and result.get('staged'))
                            and (action != 'detail_split_tall' or ws.mutation_serial != serial)):
                        committed = True
                        self.on_mutated()
                    if folder and isinstance(result, dict) and 'folder_name' in result:
                        summary = result.get('split_summary')
                        result = ws.inspect_item(folder, load_catalog(self.space_path))
                        if summary is not None:
                            result['split_summary'] = summary
                    self._remember(key, action, digest, result)
                    return result
                except OrganizerRollbackError as exc:
                    conflict_key = folder or '__batch__'
                    self._rollback_conflicts[conflict_key] = {'folder_name': conflict_key, 'conflicts': exc.conflicts, 'message': str(exc)}
                    raise OrganizerConflict(str(exc)) from exc
                except UploadAnchorConflict as exc:
                    raise OrganizerConflict(str(exc)) from exc
                except BaseException:
                    if committed or ws.mutation_serial != serial:
                        self._remember(key, action, digest, 'committed_refresh_required')
                    raise

    def _write_reason(self):
        try:
            return self.write_guard()
        except RuntimeError as exc:
            return str(exc)

    @staticmethod
    def _thumb_key(source, st, max_width):
        ctime_ns = getattr(st, 'st_ctime_ns', 0)
        if st.st_ino:
            return ('ino', st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, ctime_ns, max_width)
        return ('path', str(source), st.st_size, st.st_mtime_ns, ctime_ns, max_width)

    def _thumb_cache_path(self, thumb_key):
        space = getattr(self, 'space_path', None)
        if space is None:
            return None
        digest = hashlib.sha256(json.dumps(thumb_key, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()
        thumb_dir = checked_path(space, space / 'thumb_cache', directory=True)
        return checked_path(space, thumb_dir / (digest + '.thumb'))

    def _read_disk_thumb(self, thumb_key):
        try:
            cache_path = self._thumb_cache_path(thumb_key)
            if cache_path is None or not cache_path.is_file():
                return None
            raw = cache_path.read_bytes()
            if raw.startswith(b'\xff\xd8'):
                return raw, 'image/jpeg'
            if len(raw) >= 12 and raw[:4] == b'RIFF' and raw[8:12] == b'WEBP':
                return raw, 'image/webp'
        except (OSError, ValueError):
            pass
        return None

    def _write_disk_thumb(self, thumb_key, thumb_bytes):
        tmp = None
        try:
            cache_path = self._thumb_cache_path(thumb_key)
            if cache_path is None:
                return
            cache_path.parent.mkdir(exist_ok=True)
            tmp = cache_path.with_name(cache_path.stem + '.' + secrets.token_hex(4) + '.tmp')
            tmp.write_bytes(thumb_bytes)
            tmp.replace(cache_path)
            tmp = None
        except (OSError, ValueError):
            pass
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _schedule_prewarm(self, ws, items, expected_scope):
        if not items or self._closed:
            return
        old_stop = getattr(self, '_prewarm_stop', None)
        if old_stop is not None:
            old_stop.set()
        stop = threading.Event()
        self._prewarm_stop = stop
        ordered_rows = list(items[1:]) + list(items[:1])
        rels, seen = [], set()
        for row in ordered_rows:
            folder = row.get('folder_name')
            if not folder or row.get('error'):
                continue
            mods = row.get('modules') or {}
            for mod_name in ('images_34', 'images_11', 'long_image', 'sku_images', 'size_chart', 'detail'):
                for info in (mods.get(mod_name) or {}).get('files') or ():
                    relpath = info.get('relpath')
                    if relpath:
                        rel = folder + '/' + relpath
                        if rel not in seen:
                            seen.add(rel)
                            rels.append(rel)
            pool = row.get('candidate_pool') or {}
            for pool_key in ('images_34', 'images_11', 'long_image'):
                for info in pool.get(pool_key) or ():
                    relpath = info.get('relpath')
                    if relpath:
                        rel = folder + '/' + relpath
                        if rel not in seen:
                            seen.add(rel)
                            rels.append(rel)
            for grp in pool.get('detail_groups') or ():
                for info in grp.get('files') or ():
                    relpath = info.get('relpath')
                    if relpath:
                        rel = folder + '/' + relpath
                        if rel not in seen:
                            seen.add(rel)
                            rels.append(rel)
        if not rels:
            return

        def worker():
            for rel in rels:
                if stop.is_set() or self._closed or self.scope != expected_scope:
                    return
                try:
                    self.read_image(rel, max_width=320, workspace=ws)
                except Exception:
                    pass

        thread = threading.Thread(target=worker, name='toolbox-organizer-prewarm', daemon=True)
        self._prewarm_thread = thread
        thread.start()

    def read_scoped_image(self, relative, *, scope=None, max_width=None, strict=False):
        current_scope, workspace = self._image_target
        if (strict or scope is not None) and scope != current_scope:
            raise OrganizerConflict('店铺空间或素材目录已切换，请刷新后操作')
        return self.read_image(relative, max_width=max_width, workspace=workspace, write_cache=not strict)

    def read_image(self, relative, *, max_width=None, workspace=None, write_cache=True):
        ws = workspace or self.workspace
        path = Path(relative)
        if path.is_absolute() or len(path.parts) < 2 or '..' in path.parts or '\\' in relative:
            raise ValueError('图片路径越界')
        validate_filename(path.parts[0])
        if getattr(ws, 'single_item_mode', False):
            if path.parts[0] != ws.root.name:
                raise ValueError('款目录不存在')
            item = ws._path(ws.root, directory=True, recursive=False)
        else:
            item = ws._path(ws.root / path.parts[0], directory=True, recursive=False)
        if not item.is_dir():
            raise ValueError('款目录不存在')
        source = ws._source(item, Path(*path.parts[1:]).as_posix())
        if source.suffix.lower() not in IMAGE_EXTENSIONS:
            raise ValueError('只允许素材图片')
        st = source.stat()
        reliable_ctime = _reliable_ctime()
        raw_bytes = None
        digest = None
        thumb_key = None
        if max_width is not None:
            if reliable_ctime:
                thumb_key = self._thumb_key(source, st, max_width)
            else:
                raw_bytes = source.read_bytes()
                digest = hashlib.sha256(raw_bytes).hexdigest()
                thumb_key = ('sha256', digest, max_width)
            with self._image_lock:
                cached = self._thumb_cache.get(thumb_key)
                if cached is not None:
                    self._thumb_cache.move_to_end(thumb_key)
                    return cached
            disk_hit = self._read_disk_thumb(thumb_key)
            if disk_hit is not None:
                with self._image_lock:
                    while len(self._thumb_cache) >= 2048:
                        self._thumb_cache.popitem(last=False)
                    self._thumb_cache[thumb_key] = disk_hit
                return disk_hit
            if raw_bytes is None:
                raw_bytes = source.read_bytes()
                digest = hashlib.sha256(raw_bytes).hexdigest()
            with self._image_lock:
                by_digest = self._thumb_by_digest.get((digest, max_width))
                if by_digest is not None:
                    self._thumb_by_digest.move_to_end((digest, max_width))
            if by_digest is not None:
                thumb_bytes, thumb_mime = by_digest
                if (not reliable_ctime) or self._thumb_key(source, source.stat(), max_width) == thumb_key:
                    with self._image_lock:
                        while len(self._thumb_cache) >= 2048:
                            self._thumb_cache.popitem(last=False)
                        self._thumb_cache[thumb_key] = (thumb_bytes, thumb_mime)
                    if write_cache:
                        self._write_disk_thumb(thumb_key, thumb_bytes)
                return thumb_bytes, thumb_mime
        if reliable_ctime:
            sig = (str(source), st.st_size, st.st_mtime_ns, getattr(st, 'st_ctime_ns', 0), getattr(st, 'st_dev', 0), st.st_ino)
        else:
            if raw_bytes is None:
                raw_bytes = source.read_bytes()
                digest = hashlib.sha256(raw_bytes).hexdigest()
            sig = ('sha256', digest)
        with self._image_lock:
            verified = self._verified_images.get(sig)
            if verified is not None:
                self._verified_images.move_to_end(sig)
        if verified is None:
            if raw_bytes is None:
                raw_bytes = source.read_bytes()
            with Image.open(io.BytesIO(raw_bytes)) as image:
                image.verify()
                kind = image.format
            if kind not in ('JPEG', 'PNG', 'WEBP'):
                raise ValueError('只允许真实 JPG/PNG/WebP 素材图片')
            mime = {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp'}[kind]
            if not reliable_ctime:
                with self._image_lock:
                    while len(self._verified_images) >= 4096:
                        self._verified_images.popitem(last=False)
                    self._verified_images[sig] = (kind, mime)
            else:
                st2 = source.stat()
                if (st2.st_size, st2.st_mtime_ns, getattr(st2, 'st_ctime_ns', 0), getattr(st2, 'st_dev', 0), st2.st_ino) == sig[1:]:
                    with self._image_lock:
                        while len(self._verified_images) >= 4096:
                            self._verified_images.popitem(last=False)
                        self._verified_images[sig] = (kind, mime)
        else:
            kind, mime = verified
        if max_width is None:
            if raw_bytes is None:
                raw_bytes = source.read_bytes()
                if verified is not None and reliable_ctime:
                    st2 = source.stat()
                    if (st2.st_size, st2.st_mtime_ns, getattr(st2, 'st_ctime_ns', 0), getattr(st2, 'st_dev', 0), st2.st_ino) != sig[1:]:
                        with Image.open(io.BytesIO(raw_bytes)) as image:
                            image.verify()
                            kind = image.format
                        if kind not in ('JPEG', 'PNG', 'WEBP'):
                            raise ValueError('只允许真实 JPG/PNG/WebP 素材图片')
                        mime = {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp'}[kind]
            return raw_bytes, mime
        if raw_bytes is None:
            raw_bytes = source.read_bytes()
            digest = hashlib.sha256(raw_bytes).hexdigest()
        with Image.open(io.BytesIO(raw_bytes)) as image:
            actual_kind = image.format
            if actual_kind not in ('JPEG', 'PNG', 'WEBP'):
                raise ValueError('只允许真实 JPG/PNG/WebP 素材图片')
            actual_mime = {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp'}[actual_kind]
            if verified is not None and actual_kind != kind:
                with Image.open(io.BytesIO(raw_bytes)) as verify_image:
                    verify_image.verify()
            exif_ori = None
            try:
                exif_ori = _header_orientation(image, raw_bytes)
            except Exception:
                pass
            if (actual_kind in ('JPEG', 'WEBP') and image.width <= max_width
                    and image.height <= max_width * 3 and len(raw_bytes) <= 80 * 1024
                    and exif_ori in (None, 1)):
                thumb_bytes, thumb_mime = raw_bytes, actual_mime
            else:
                if actual_kind == 'JPEG':
                    image.draft('RGB', (max_width, max_width))
                image.load()
                transposed = ImageOps.exif_transpose(image)
                try:
                    with MaterialWorkspace._composite_rgb(transposed) as rgb:
                        rgb.thumbnail((max_width, max_width * 3), Image.Resampling.BILINEAR)
                        out = io.BytesIO()
                        rgb.save(out, format='JPEG', quality=82)
                        thumb_bytes, thumb_mime = out.getvalue(), 'image/jpeg'
                finally:
                    if transposed is not image:
                        transposed.close()
        with self._image_lock:
            while len(self._thumb_by_digest) >= 2048:
                self._thumb_by_digest.popitem(last=False)
            self._thumb_by_digest[(digest, max_width)] = (thumb_bytes, thumb_mime)
        if (not reliable_ctime) or self._thumb_key(source, source.stat(), max_width) == thumb_key:
            with self._image_lock:
                while len(self._thumb_cache) >= 2048:
                    self._thumb_cache.popitem(last=False)
                self._thumb_cache[thumb_key] = (thumb_bytes, thumb_mime)
            if write_cache:
                self._write_disk_thumb(thumb_key, thumb_bytes)
        return thumb_bytes, thumb_mime

    def close(self):
        if self._closed:
            return
        with self._socket_lock:
            self._closed = True
            sockets = list(self._active_sockets)
        stop = getattr(self, '_prewarm_stop', None)
        if stop is not None:
            stop.set()
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except (OSError, AttributeError):
                pass
            try:
                sock.close()
            except (OSError, AttributeError):
                pass
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join(timeout=5)
        prewarm = getattr(self, '_prewarm_thread', None)
        if prewarm is not None and prewarm.is_alive():
            prewarm.join(timeout=2)
        if self.thread is not None and self.thread.is_alive():
            raise RuntimeError('整理台 HTTP 线程未安全停止')
