"""受控素材目录的离线整理操作；写操作有原件备份和逆序回滚。"""
import io
import base64
import binascii
import copy
import hashlib
import json
import os
import re
import struct
import tempfile
import threading
import time
import unicodedata
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageOps

from toolbox.compat import setup_legacy_paths
from toolbox.core.validation import validate_item_id
from toolbox.gui.data_layout import checked_path, atomic_json, validated_material_root
from toolbox.materials.detail_split import analyze_detail_splits, encode_detail_segments, load_detail_rgb, segment_heights
from toolbox.materials import naming as _naming
from toolbox.materials.naming import FingerprintCache, _IMAGE_CODES, content_fingerprint
from toolbox.materials.order_manifest import (ORDERED_MODULES, inspect_module_order, natural_key,
    renumber_ordered_files, system_file, validate_filename, _schema, _disk,
    OrganizerRollbackError, file_signature)
from toolbox.materials import media_meta
from toolbox.materials.precheck import (MaterialPrechecker, MaterialSettings, _FOLDERS, _RATIOS,
    _choose, _image_check_info, _review_data, find_root_entries)
from toolbox.materials.scan import ORGANIZER_STATE_FILE, read_organizer_state
from toolbox.models import MODULE_LABELS, MODULE_ORDER, Precheck, Task, ScanResult
from .catalog import search_catalog


IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.webp')
LONG_NAMES = ('长图.jpg', '长图.png', '长图.jpeg', '竖图.jpg')
CHART_NAMES = ('尺码表.png', '尺码表.jpg')
_CHART_NAMES_FOLD = frozenset(name.casefold() for name in CHART_NAMES)
_LONG_NAMES_FOLD = frozenset(name.casefold() for name in LONG_NAMES)
_MANAGED_ROOT_FOLD = _LONG_NAMES_FOLD | _CHART_NAMES_FOLD
KEYWORDS = ('尺码', '尺寸', '号型', '身高', '体重', '胸围', '腰围', '臀围', '肩宽',
            '衣长', '袖长', '裙长', '裤长', '摆围', '均码')
CLEARABLE_MODULES = ('images_34', 'images_11', 'detail', 'sku_images', 'long_image', 'size_chart')
STAGE_OWNER = 'taobao-toolbox-organizer'
SKU_TARGETS_FILE = '.sku_targets.json'
RECYCLE_DIR_NAME = '备选'
NAMED_LONG_RE = re.compile(r'^(?:2160(?:[-_\s].*)?|.*(?:长图|竖图).*)$', re.IGNORECASE)
RAW_SUBFOLDER_RE = re.compile(r'(?:高清|原片|原图|拍摄|摄影|备份|素材原图|备选)', re.IGNORECASE)
DESIGNER_SUBFOLDER_RE = re.compile(r'(?:商品|主图|成图|产出|精修)', re.IGNORECASE)
DETAIL_SUBFOLDER_RE = re.compile(r'(?:详情|切片)', re.IGNORECASE)
KNOWN_ITEM_SUBDIRS = frozenset(
    {n.casefold() for names in _FOLDERS.values() for n in names}
    | {'商品图', '商品图片', '主图', '成图', '精修', '高清', '高清图',
       '原片', '原图', '拍摄', '拍摄图', '摄影', '细节', '细节图',
       '切片', '详情切片', '无线详情', '手机详情', '备选', '视频'}
)


class UploadAnchorConflict(RuntimeError):
    pass


def _strict_file_signature(path):
    try:
        stat = Path(path).lstat()
    except FileNotFoundError:
        return None
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_dev, stat.st_ino


def _reliable_ctime():
    # Windows Python 3.11 中 st_ctime_ns 是创建时间，原地等长同 mtime 覆写须用内容摘要兜底。
    return os.name != 'nt' and _naming._reliable_ctime()


def _is_root_chart(item, path):
    return path.parent == item and path.name.casefold() in _CHART_NAMES_FOLD


def _is_root_managed(item, path):
    return path.parent == item and path.name.casefold() in _MANAGED_ROOT_FOLD


def _validate_review_identity(identity):
    if (not isinstance(identity, dict) or set(identity) != {'sha256'}
            or (identity['sha256'] is not None and (not isinstance(identity['sha256'], str) or not identity['sha256']))):
        raise ValueError('尺码表审核身份格式不合格')
    return {'sha256': identity['sha256']}


def _revision_guard(method):
    @wraps(method)
    def guarded(self, folder_name, *args, expected_revision=None, **kwargs):
        with self._lock:
            if expected_revision is not None and self.item_revision(folder_name) != expected_revision:
                from .server import OrganizerConflict
                raise OrganizerConflict('素材版本已改变，请刷新后操作')
            return method(self, folder_name, *args, **kwargs)
    return guarded


def _header_orientation(image, path):
    # Pillow 的 PNG getexif() 在没有预读到 eXIf 时会调用 load()。按块头
    # seek 跳过 IDAT 像素流，兼容 eXIf 在 IDAT 之后，也不做完整性校验。
    if image.format == 'PNG' and 'exif' not in image.info:
        is_bytes = isinstance(path, (bytes, bytearray))
        raw_stream = io.BytesIO(path) if is_bytes else path.open('rb')
        size = len(path) if is_bytes else path.stat().st_size
        with raw_stream as stream:
            stream.seek(8)
            while stream.tell() + 12 <= size:
                length, kind = struct.unpack('>I4s', stream.read(8))
                if stream.tell() + length + 4 > size:
                    return None
                if kind == b'eXIf':
                    if length > 1024 * 1024:
                        return None
                    exif = Image.Exif()
                    exif.load(stream.read(length))
                    return exif.get(274)
                if kind == b'IEND':
                    return None
                stream.seek(length + 4, os.SEEK_CUR)
        return None
    return image.getexif().get(274)


def _blob(path, content, *, exclusive=False):
    """同目录原子发布；调用方持有工作区锁并已完成路径检查。"""
    fd, name = tempfile.mkstemp(prefix='.organizer-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        checked_path(path.parent, path)
        if not exclusive:
            os.replace(name, str(path))
        elif os.name == 'nt':
            os.rename(name, str(path))  # Windows 拒绝重命名到已存在的目标。
        else:
            os.link(name, str(path))  # POSIX 的 rename 会覆盖，使用同目录硬链接发布。
    finally:
        if os.path.exists(name):
            os.unlink(name)


class _Transaction:
    def __init__(self, workspace, item):
        self.ws, self.item, self.undo = workspace, item, []
        self._restored_signatures = {}

    def _matches(self, path, signature):
        return file_signature(path) == self._restored_signatures.get((str(path), signature), signature)

    def move(self, source, target):
        self.ws._path(source)
        self.ws._path(target)
        if target.exists():
            raise ValueError('目标已存在，未覆盖：' + target.name)
        old_resolved = source.resolve()
        old_st = old_resolved.stat()
        old_sig = FingerprintCache._signature(old_resolved)
        old_key = str(old_resolved)
        with self.ws._cache_lock:
            info_matches = [
                (k[4], v)
                for k, v in self.ws._image_info_cache.items()
                if k[0] == old_key and k[1] == old_st.st_size and k[2] == old_st.st_mtime_ns and k[3] == old_st.st_ino
            ]
        source.rename(target)
        hash_cache = getattr(self.ws.prechecker, 'hash_cache', None)
        if hash_cache is not None:
            hash_cache.copy_file_state(old_resolved, old_sig, target)
        if info_matches:
            new_resolved = target.resolve()
            new_st = new_resolved.stat()
            if (new_st.st_size, new_st.st_mtime_ns) == (old_st.st_size, old_st.st_mtime_ns):
                new_key = str(new_resolved)
                with self.ws._cache_lock:
                    for is_detail, val in info_matches:
                        if len(self.ws._image_info_cache) >= 4096:
                            self.ws._image_info_cache.pop(next(iter(self.ws._image_info_cache)))
                        self.ws._image_info_cache[(new_key, new_st.st_size, new_st.st_mtime_ns, new_st.st_ino, is_detail)] = val
        signature = file_signature(target)
        def restore():
            self.ws._path(source)
            self.ws._path(target)
            if not self._matches(target, signature) or file_signature(source) is not None:
                raise ValueError('移动文件身份改变或原位被占用')
            target.rename(source)
            self._restored_signatures[(str(source), signature)] = file_signature(source)
        self.undo.append((str(target), restore))

    def write(self, path, content, *, exclusive=False):
        self.ws._path(path)
        before = file_signature(path)
        if exclusive and before is not None:
            raise ValueError('目标已存在，未覆盖：' + path.name)
        original = path.read_bytes() if before is not None else None
        after = None
        def restore():
            self.ws._path(path)
            current = file_signature(path)
            if after is None and current == before:
                return  # 发布前失败，没有本次写入需要撤销。
            if after is None or not self._matches(path, after):
                raise ValueError('写入文件身份改变或发布结果不明')
            if original is None:
                path.unlink()
            else:
                _blob(path, original)
            self._restored_signatures[(str(path), before)] = file_signature(path)
        self.undo.append((str(path), restore))
        if exclusive:
            try:
                _blob(path, content, exclusive=True)
            except FileExistsError as exc:
                # 目标是并发创建的，本次没有成功发布，也不应在回滚中处理它。
                self.undo.pop()
                raise ValueError('目标已存在，未覆盖：' + path.name) from exc
        else:
            _blob(path, content)
        after = file_signature(path)
        if path.suffix.lower() in IMAGE_EXTENSIONS:
            hash_cache = getattr(self.ws.prechecker, 'hash_cache', None)
            if hash_cache is not None:
                hash_cache.seed_fingerprint(path, hashlib.sha256(content).hexdigest())

    def write_json(self, path, data):
        self.write(path, (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))

    def write_new_image(self, source, target, content=None):
        self.write(target, self.ws._path(source).read_bytes() if content is None else content, exclusive=True)

    def backup(self, path):
        target = self.ws._backup_target(self.item, path)
        self.move(path, target)
        return target

    def rollback(self, cause=None):
        conflicts = []
        for path, undo in reversed(self.undo):
            try:
                undo()
            except (OSError, ValueError) as exc:
                conflicts.append('{}: {}'.format(path, exc))
        if conflicts:
            raise OrganizerRollbackError('{}；部分文件回滚冲突：{}'.format(cause or '', conflicts), conflicts) from cause


def is_item_ready(item):
    statuses = [module.get("status") for module in item.get("modules", {}).values()]
    return bool(item.get("bound") and item.get("item_id") and not item.get("error")
                and not item.get("untracked_count") and "invalid" not in statuses and "ready" in statuses)


class MaterialWorkspace:
    def __init__(self, material_root, *, settings=None, cleanup=True):
        self.root = validated_material_root(material_root)
        self.settings = MaterialSettings(**settings) if isinstance(settings, dict) else settings or MaterialSettings()
        self.prechecker = MaterialPrechecker(self.settings)
        self._cache_lock = threading.RLock()
        self._image_info_cache = {}
        self._fast_image_cache = {}
        self._item_view_cache = OrderedDict()
        self._decode_failures = {}  # Folder -> revision that a header-only check missed.
        self._fast_local = threading.local()
        self._lock = threading.RLock()
        self.mutation_serial = 0
        self._single_item_mode = False
        _ = self.single_item_mode
        if cleanup:
            self._cleanup_expired_stages()

    def _folder_name_binding(self, name):
        match = re.fullmatch(r'([0-9]+)(?:_(.*))?', name)
        if match:
            try:
                validate_item_id(match[1], self.settings.min_item_id_digits)
                return match[1], match[2] or ''
            except ValueError:
                pass
        return '', name

    def _detect_single_item_mode(self):
        if system_file(self.root):
            return False
        if ((self.root / SKU_TARGETS_FILE).is_file()
                or (self.root / ORGANIZER_STATE_FILE).is_file()
                or (self.root / '尺码表.json').is_file()
                or any(p.is_file() for p in find_root_entries(self.root, LONG_NAMES + CHART_NAMES))
                or (self.root / '视频.mp4').is_file()):
            return True
        subdirs, root_images = [], []
        for entry in self.root.iterdir():
            if system_file(entry):
                continue
            if entry.is_dir() or entry.is_symlink():
                subdirs.append(entry)
            elif entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS:
                root_images.append(entry)
        if not subdirs and root_images:
            return True
        if subdirs and all(p.name.casefold() in KNOWN_ITEM_SUBDIRS for p in subdirs):
            return True
        if subdirs and any(p.name.casefold() in KNOWN_ITEM_SUBDIRS for p in subdirs):
            if any(self._folder_name_binding(d.name)[0] for d in subdirs):
                return False
            for d in subdirs:
                if d.is_dir() and not d.is_symlink():
                    try:
                        if any(not system_file(c) and c.is_dir() and c.name.casefold() in KNOWN_ITEM_SUBDIRS
                               for c in d.iterdir()):
                            return False
                    except OSError:
                        continue
            return True
        return False

    @property
    def single_item_mode(self):
        if self._single_item_mode:
            return True
        if self._detect_single_item_mode():
            self._single_item_mode = True
            return True
        return False

    def _path(self, path, directory=False, recursive=False):
        path = Path(path)
        if not path.is_absolute():
            path = self.root / path
        if '..' in path.parts:
            raise ValueError('素材路径不能包含 ..，路径越界')
        return checked_path(self.root, path, directory=directory, recursive=recursive)

    def _item(self, folder_name):
        validate_filename(folder_name)
        if self.single_item_mode:
            if folder_name != self.root.name:
                raise ValueError('款目录不存在')
            return self._path(self.root, directory=True, recursive=True)
        item = self._path(self.root / folder_name, directory=True, recursive=True)
        if not item.is_dir():
            raise ValueError('款目录不存在')
        return item

    def _source(self, item, relative):
        if not isinstance(relative, str) or not relative or '\\' in relative:
            raise ValueError('素材必须是款内相对路径')
        path = Path(relative)
        if path.is_absolute() or '..' in path.parts or any(system_file(Path(p)) for p in path.parts):
            raise ValueError('素材路径越界或是隐藏文件')
        result = self._path(item / path)
        if not result.is_file():
            raise ValueError('素材文件不存在')
        return result

    @contextmanager
    def _transaction(self, item, *, material=True):
        tx = _Transaction(self, item)
        try:
            yield tx
        except BaseException as exc:
            tx.rollback(exc)
            raise
        else:
            if tx.undo and material:
                self.mutation_serial += 1

    def _backup_target(self, item, path):
        self._path(path)
        path.relative_to(item)
        originals = self._path(item / '.originals', directory=True)
        originals.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
        parent_tag = 'root' if path.parent == item else re.sub(r'[^\w-]', '_', path.parent.name)
        target = originals / '{}_{}_{}_{}'.format(stamp, parent_tag, uuid.uuid4().hex[:8], path.name)
        return self._path(target)

    def backup_to_originals(self, item_dir, file_path):
        item = self._path(item_dir, directory=True, recursive=True)
        path = self._path(file_path)
        target = self._backup_target(item, path)
        path.rename(target)
        return target

    @staticmethod
    def _validate_detail_splits(records):
        def identity(signature, digest):
            return (isinstance(signature, list) and len(signature) == 3
                    and all(type(value) is int for value in signature)
                    and isinstance(digest, str) and re.fullmatch('[0-9a-f]{64}', digest))

        def text(value):
            return isinstance(value, str) and bool(value.strip())

        try:
            if not isinstance(records, list):
                raise ValueError
            ids = set()
            for record in records:
                split_id = record['split_id']
                if not text(split_id) or split_id in ids or not text(record['created_at']):
                    raise ValueError
                ids.add(split_id)
                validate_filename(record['original_name'])
                backup = record['backup_relpath'].split('/')
                if len(backup) != 2 or backup[0] != '.originals':
                    raise ValueError
                validate_filename(backup[1])
                if ('backup_ctime_ns' in record and type(record['backup_ctime_ns']) is not int
                        or not identity(record['backup_signature'], record['backup_sha256'])):
                    raise ValueError
                segments = record['segments']
                if not isinstance(segments, list) or len(segments) < 2:
                    raise ValueError
                names = set()
                for segment in segments:
                    name = validate_filename(segment['name']).casefold()
                    if (name in names or 'ctime_ns' in segment and type(segment['ctime_ns']) is not int
                            or not identity(segment['signature'], segment['sha256'])):
                        raise ValueError
                    names.add(name)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ValueError('整理状态详情切段记录格式不合格') from exc

    def _read_organizer_state(self, item):
        data = read_organizer_state(item, min_item_id_digits=self.settings.min_item_id_digits)
        raw_cleared = data.get('cleared_modules', [])
        if not isinstance(raw_cleared, list) or any(m not in CLEARABLE_MODULES for m in raw_cleared):
            raise ValueError('整理状态已清空模块格式不合格')
        png_copies = data.get('png_copies', {})
        if not isinstance(png_copies, dict):
            raise ValueError('整理状态 PNG 副本格式不合格')
        splits = data.get('detail_splits', [])
        self._validate_detail_splits(splits)
        return {'detail_splits': splits, 'item_id': data.get('item_id', ''), 'note': data.get('note', ''),
                'cleared_modules': set(raw_cleared), 'png_copies': png_copies}

    def _update_organizer_state(self, tx, item, *, item_id=None, note=None, add_cleared=(), remove_cleared=(), png_copies=None, detail_splits=None):
        path = self._path(item / ORGANIZER_STATE_FILE)
        existing = self._read_organizer_state(item)
        new_item_id = existing['item_id'] if item_id is None else item_id
        new_note = existing['note'] if note is None else note
        new_cleared = (existing['cleared_modules'] | set(add_cleared)) - set(remove_cleared)
        copies = existing['png_copies'] if png_copies is None else png_copies
        splits = existing['detail_splits'] if detail_splits is None else detail_splits
        if path.exists() or new_item_id or new_cleared or copies or splits:
            state = {
                'schema_version': 1,
                'item_id': new_item_id,
                'note': new_note,
                'cleared_modules': sorted(new_cleared),
            }
            if copies:
                state['png_copies'] = copies
            if splits:
                state['detail_splits'] = splits
            tx.write_json(path, state)

    def _current_png_copies(self, item, state):
        copies = {}
        for original_rel, record in state['png_copies'].items():
            if not isinstance(record, list) or len(record) != 3:
                continue
            target_rel, original_sig, target_sig = record
            try:
                original = self._source(item, original_rel)
                target = self._source(item, target_rel)
                if (original.parent == target.parent and original.suffix.lower() == '.png'
                        and target.suffix.lower() == '.jpg'
                        and list(file_signature(original) or ()) == original_sig
                        and list(file_signature(target) or ()) == target_sig):
                    copies[original_rel] = record
            except (OSError, ValueError):
                continue  # 外部删除或修改文件后，原 PNG 可再次归位或转换。
        return copies

    def _binding(self, item):
        state = self._read_organizer_state(item)
        if state['item_id']:
            return state['item_id'], state['note']
        return self._folder_name_binding(item.name)

    def _module_folder(self, item, module, create=False):
        if module not in _FOLDERS:
            raise ValueError('该模块没有图片子目录')
        candidates = [item / n for n in _FOLDERS[module] if (item / n).exists() or (item / n).is_symlink()]
        if len(candidates) > 1:
            raise ValueError('新旧素材目录同时存在，请人工合并后再整理')
        folder = self._path(candidates[0] if candidates else item / _FOLDERS[module][0], directory=True)
        if create:
            folder.mkdir(exist_ok=True)
        return folder

    def _recommend(self, width, height):
        ratio = width / height
        for module, target in _RATIOS.items():
            if abs(ratio - target) / target <= self.settings.ratio_tolerance:
                return module
        return 'detail'

    def _info(self, item, path, module=None):
        self._path(path)
        stat = path.stat()
        relative = path.relative_to(item).as_posix()
        image_rel = (item.name + '/' + relative) if item == self.root else path.relative_to(self.root).as_posix()
        chart_digest = content_fingerprint(path) if (module == 'size_chart' and not _reliable_ctime()) else ''
        version_token = '{}_{}_{}_{}'.format(stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
        if chart_digest:
            version_token += '_' + chart_digest[:12]
        result = {'name': path.name, 'relpath': relative, 'bytes': stat.st_size,
                  'url': '/image?path=' + quote(image_rel, safe='') + '&v=' + version_token,
                  'width': None, 'height': None, 'format': '', 'ratio_ok': False, 'too_tall': False}
        try:
            key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_dev, stat.st_ino, module == 'detail', chart_digest)
            with self._cache_lock:
                info = self._image_info_cache.get(key)
            if info is None:
                with Image.open(path) as image:
                    kind = image.format
                    width, height = image.size
                    try:
                        if _header_orientation(image, path) in (5, 6, 7, 8):
                            width, height = height, width
                    except Exception:
                        pass  # 损坏/不支持的 EXIF 只回退到文件头尺寸。
                info = (width, height, kind, media_meta.detail_too_tall(path) if module == 'detail' else False)
                after = path.stat()
                if ((after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_dev, after.st_ino) == key[1:6]
                        and (not chart_digest or content_fingerprint(path) == chart_digest)):
                    with self._cache_lock:
                        if len(self._image_info_cache) >= 4096:
                            self._image_info_cache.pop(next(iter(self._image_info_cache)))
                        self._image_info_cache[key] = info
            width, height, kind, too_tall = info
            result.update(width=width, height=height, format=kind, too_tall=too_tall if module == 'detail' else False,
                          recommended_module=self._recommend(width, height),
                          ratio_ok=module not in _RATIOS or abs(width / height - _RATIOS[module]) / _RATIOS[module] <= self.settings.ratio_tolerance)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            result['error'] = str(exc)
        return result

    def _read_sku_targets(self, item):
        path = self._path(item / SKU_TARGETS_FILE)
        if not path.exists():
            return False, []
        data = json.loads(path.read_text(encoding='utf-8'))
        if (not isinstance(data, dict) or type(data.get('schema_version')) is not int
                or data['schema_version'] != 1 or not isinstance(data.get('colors'), list)):
            raise ValueError('SKU 名称清单格式不合格')
        seen, colors = set(), []
        for value in data['colors']:
            color = self._color_name(value)
            if color.casefold() in seen:
                raise ValueError('SKU 名称重复（含大小写冲突）：' + color)
            seen.add(color.casefold())
            colors.append(color)
        return True, colors

    def _matches_ratio(self, width, height, target):
        if not width or not height or width <= 0 or height <= 0:
            return False
        return abs(width / height - target) / target <= self.settings.ratio_tolerance

    @staticmethod
    def _source_priority(rel_dir):
        if not rel_dir:
            return 2
        top = rel_dir.split('/')[0]
        if RAW_SUBFOLDER_RE.search(top) or RAW_SUBFOLDER_RE.search(rel_dir):
            return 3
        if DESIGNER_SUBFOLDER_RE.search(top):
            return 0
        return 1

    @staticmethod
    def _candidate_sort_key(info):
        rel_dir = info.get('source_folder') or ''
        dir_key = tuple(natural_key(Path(part)) for part in rel_dir.split('/') if part) if rel_dir else ()
        return (MaterialWorkspace._source_priority(rel_dir), dir_key, natural_key(Path(info['name'])))

    def _scan_candidate_pool(self, item, converted_pngs):
        pool = {'images_34': [], 'images_11': [], 'long_image': [], 'detail_groups': [], 'other': []}
        managed_dirs = {item / n for names in _FOLDERS.values() for n in names
                        if (item / n).exists() or (item / n).is_symlink()}
        managed_root = _MANAGED_ROOT_FOLD
        groups = {}

        def visit_dir(directory, rel_dir, depth):
            for entry in sorted(directory.iterdir(), key=natural_key):
                if entry.is_symlink():
                    self._path(entry)
                if system_file(entry):
                    continue
                if entry.is_dir():
                    if directory == item and entry in managed_dirs:
                        continue
                    self._path(entry, directory=True)
                    if depth < 2:
                        next_rel = entry.name if not rel_dir else rel_dir + '/' + entry.name
                        visit_dir(entry, next_rel, depth + 1)
                    continue
                if entry.is_file():
                    self._path(entry)
                    if entry.relative_to(item).as_posix() in converted_pngs:
                        continue
                    if directory == item and entry.name.casefold() in managed_root:
                        continue
                    if entry.suffix.lower() in IMAGE_EXTENSIONS:
                        groups.setdefault(rel_dir, []).append(entry)

        visit_dir(item, '', 0)
        for rel_dir, paths in groups.items():
            infos = []
            for p in paths:
                info = self._info(item, p)
                info['source_folder'] = rel_dir
                infos.append(info)
            valid = [i for i in infos if not i.get('error') and i.get('width') and i.get('height')]
            if rel_dir and rel_dir.split('/')[0] != RECYCLE_DIR_NAME and len(valid) == len(infos) and valid:
                widths = {i['width'] for i in valid}
                heights = {i['height'] for i in valid}
                dir_leaf = Path(rel_dir).name
                is_detail_named = bool(DETAIL_SUBFOLDER_RE.search(dir_leaf))
                if len(widths) == 1 and next(iter(widths)) > 0:
                    non_standard = sum(1 for i in valid if not any(
                        self._matches_ratio(i['width'], i['height'], t) for t in _RATIOS.values()))
                    if ((len(valid) >= 4 and len(heights) >= 2 and (non_standard / len(valid) > 0.30 or is_detail_named))
                            or (is_detail_named and len(valid) >= 2)):
                        pool['detail_groups'].append({
                            'folder': rel_dir, 'width': next(iter(widths)),
                            'count': len(infos), 'files': infos,
                        })
                        continue
            for info in infos:
                w, h = info.get('width'), info.get('height')
                if info.get('error') or not w or not h:
                    info['ratio_ok'] = False
                    pool['other'].append(info)
                    continue
                stem = Path(info['name']).stem
                named_long = bool(NAMED_LONG_RE.match(stem))
                is_23 = self._matches_ratio(w, h, _RATIOS['long_image'])
                is_11 = self._matches_ratio(w, h, _RATIOS['images_11'])
                is_34 = self._matches_ratio(w, h, _RATIOS['images_34'])
                if is_23:
                    info['named_long'] = named_long
                    info['ratio_ok'] = True
                    pool['long_image'].append(info)
                elif is_11:
                    info['ratio_ok'] = True
                    pool['images_11'].append(info)
                elif is_34:
                    info['ratio_ok'] = True
                    pool['images_34'].append(info)
                else:
                    info['ratio_ok'] = False
                    pool['other'].append(info)
        pool['images_11'].sort(key=self._candidate_sort_key)
        pool['images_34'].sort(key=self._candidate_sort_key)
        pool['long_image'].sort(key=lambda i: (0 if i.get('named_long') else 1,) + self._candidate_sort_key(i))
        pool['detail_groups'].sort(key=lambda g: (0 if DETAIL_SUBFOLDER_RE.search(Path(g['folder']).name) else 1, -g['count'], natural_key(Path(g['folder']))))
        return pool

    def item_revision(self, folder_name):
        item = self._item(folder_name)
        return self._revision(item)

    def _is_fast(self):
        return bool(getattr(self._fast_local, 'enabled', False))

    @contextmanager
    def fast_mode(self, enabled=True):
        prev = self._is_fast()
        self._fast_local.enabled = bool(enabled)
        try:
            yield
        finally:
            self._fast_local.enabled = prev

    def _fast_header_image(self, path):
        if not path.is_file():
            raise ValueError('{} 不是可读的图片文件'.format(path.name))
        resolved = path.resolve()
        before = path.stat()
        key = (str(resolved), before.st_size, before.st_mtime_ns, before.st_ctime_ns,
               before.st_dev, before.st_ino, self.settings.max_image_bytes)
        with self._cache_lock:
            cached = self._fast_image_cache.get(key)
        if cached is not None:
            return cached
        with path.open('rb') as stream:
            kind = media_meta.sniff_image(stream.read(12))
        disguised = media_meta.disguised_image(path)
        if disguised or kind not in ('jpeg', 'png'):
            raise ValueError('{} 的真实格式为 {}，只接受 JPG/PNG'.format(path.name, disguised or kind or '未知'))
        if path.suffix.lower() not in ('.jpg', '.jpeg', '.png'):
            raise ValueError('{} 扩展名不是 .jpg/.jpeg/.png'.format(path.name))
        if before.st_size > self.settings.max_image_bytes:
            raise ValueError('{} 超过图片大小上限 {} 字节'.format(path.name, self.settings.max_image_bytes))
        size = media_meta.image_size(path)
        if not size or min(size) <= 0:
            raise ValueError('{} 读不出有效图片尺寸'.format(path.name))
        value = (size[0], size[1], media_meta.detail_too_tall(path))
        after = path.stat()
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_dev, after.st_ino) == key[1:6]:
            with self._cache_lock:
                if len(self._fast_image_cache) >= 4096:
                    self._fast_image_cache.pop(next(iter(self._fast_image_cache)))
                self._fast_image_cache[key] = value
        return value

    def _fast_check_module(self, task, module):
        try:
            validate_item_id(task.item_id, self.settings.min_item_id_digits)
        except ValueError as exc:
            return Precheck(module, 'invalid', reasons=[str(exc)])
        if not task.material_dir.is_dir():
            return Precheck(module, 'invalid', reasons=['素材目录不存在或不是目录：{}'.format(task.material_dir)])
        if module == 'video':
            result = Precheck('video', 'no_material', reasons=['无素材，跳过'])
            path = task.material_dir / '视频.mp4'
            if not path.exists():
                return result
            try:
                meta = media_meta.parse_mp4(path)
                problems = media_meta.video_problems(meta)
                if problems:
                    raise ValueError('；'.join(problems))
                result.status, result.reasons, result.files = 'ready', [], [path]
                result.payload = {'metadata': meta}
            except (OSError, ValueError, struct.error, IndexError) as exc:
                result.status, result.reasons = 'invalid', ['视频不合格：{}'.format(exc)]
            return result
        if module == 'size_chart':
            result = Precheck('size_chart', 'no_material', reasons=['无素材，跳过'])
            review = task.material_dir / '尺码表.json'
            try:
                images = _choose(task.material_dir, ('尺码表.png', '尺码表.jpg'), False)
                files = images + ([review] if review.exists() else [])
                if not files:
                    return result
                if not review.is_file():
                    raise ValueError('只有尺码截图，没有审核结果，请先人工审核')
                if not images:
                    raise ValueError('缺少审核时使用的尺码截图，请恢复截图并重新审核')
                _, _, _, digest = _image_check_info(images[0], self.settings, self.prechecker.hash_cache)
                data = json.loads(review.read_text(encoding='utf-8'))
                _review_data(data)
                if 'processing' in data:
                    setup_legacy_paths()
                    from sizechart.image_crop import corrected_image, validate_processing
                    validate_processing(data['processing'], corrected_image(images[0]).size)
                if not isinstance(data.get('screenshot_sha256'), str) or not data.get('screenshot_sha256'):
                    raise ValueError('尺码截图在审核后已变化或指纹缺失，请重新审核')
                if digest != data.get('screenshot_sha256'):
                    raise ValueError('尺码截图在审核后已变化或指纹缺失，请重新审核')
                result.status, result.reasons, result.files = 'ready', [], files
                result.payload = {'headers': data['headers'], 'rows': data['rows'],
                                  'reviewed_at': data['reviewed_at'], 'screenshot_sha256': data['screenshot_sha256']}
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                result.status, result.reasons = 'invalid', ['尺码表不合格：{}'.format(exc)]
            return result
        result = Precheck(module, 'no_material', reasons=['无素材，跳过'])
        root = task.material_dir
        try:
            files = (_choose(root, ('长图.jpg', '长图.png', '长图.jpeg', '竖图.jpg'), False)
                     if module == 'long_image' else _choose(root, _FOLDERS[module], True, module))
            if not files:
                if module in ('images_11', 'images_34', 'detail') and any(
                        (root / name / '.order.json').exists() for name in _FOLDERS[module]):
                    result.reasons = ['全部图片已在 .order.json 中禁用，跳过']
                return result
            accepted, notes, colors = [], [], set()
            for path in files:
                width, height, too_tall = self._fast_header_image(path)
                if module in _RATIOS and abs(width / height - _RATIOS[module]) / _RATIOS[module] > self.settings.ratio_tolerance:
                    raise ValueError('{} 宽高比不合格（{}×{}，目标 {}，容差 {:.1%}）'.format(
                        path.name, width, height, {'images_11': '1:1', 'images_34': '3:4', 'long_image': '2:3'}[module],
                        self.settings.ratio_tolerance))
                if module == 'detail' and too_tall:
                    notes.append('{} 高/宽 > 2，跳过超长图并备注'.format(path.name))
                    continue
                if module == 'sku_images':
                    color = path.stem
                    if color.casefold() in colors:
                        raise ValueError('SKU 颜色文件名重复：{}'.format(color))
                    colors.add(color.casefold())
                accepted.append(path)
            if module in ('images_11', 'images_34') and not 1 <= len(files) <= 5:
                raise ValueError('主图必须有 1 至 5 张，当前 {} 张'.format(len(files)))
            result.files = accepted
            result.reasons = notes
            if not accepted:
                result.reasons.append('全部详情图均为超长图，无可用素材，跳过且不删除原图')
                return result
            for i, path in enumerate(accepted, 1):
                stem_len = len('{}_{}_{:02d}_'.format(task.item_id, _IMAGE_CODES[module], i)) + 8
                if stem_len > self.settings.max_image_name_length:
                    raise ValueError('{} 图片空间名主干 {} 字符，超过设置上限 {}；不能截断宝贝ID或指纹'.format(
                        path.name, stem_len, self.settings.max_image_name_length))
            result.status = 'ready'
            if module == 'sku_images':
                result.payload = {'colors': [path.stem for path in accepted]}
            return result
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            result.status, result.reasons, result.files = 'invalid', [str(exc)], []
            return result

    def _fast_precheck(self, task):
        return {module: self._fast_check_module(task, module) for module in MODULE_ORDER}

    def _inspect_disk(self, item, item_id, note, revision, fast=False):
        # 草稿同样检查素材，临时合法 ID 只用于离线检查，不写入磁盘或任务库。
        task = Task(item_id or '9' * self.settings.min_item_id_digits, item, note)
        checks = self._fast_precheck(task) if fast else self.prechecker(task)
        modules = {}
        for module in MODULE_ORDER:
            check = checks[module]
            value = {'status': check.status, 'reasons': check.reasons, 'files': [],
                     'ordered_files': [], 'disabled_files': [], 'untracked_files': [], 'warnings': []}
            try:
                if module in _FOLDERS:
                    folder = self._module_folder(item, module)
                    value['folder'] = folder.name
                    if folder.exists():
                        disk = sorted((p for p in folder.iterdir() if not system_file(p)), key=natural_key)
                        value['files'] = [self._info(item, p, module) for p in disk if p.is_file()]
                    if module in ORDERED_MODULES:
                        if folder.exists():
                            value.update(inspect_module_order(folder))
                    else:
                        has_custom_sku, custom_colors = self._read_sku_targets(item)
                        value['colors'] = custom_colors if has_custom_sku else []
                        value['has_custom_targets'] = has_custom_sku
                        value['catalog_colors'] = []
                elif module in ('long_image', 'size_chart'):
                    names = LONG_NAMES if module == 'long_image' else CHART_NAMES
                    value['files'] = [self._info(item, p, module) for p in find_root_entries(item, names) if p.is_file() or p.is_symlink()]
                    if module == 'size_chart':
                        value['review_status'] = ('已审核通过' if check.status == 'ready' else
                                                  '待审核尺码表' if value['files'] else '无截图')
                        if check.status == 'ready' and isinstance(check.payload, dict):
                            rows = check.payload.get('rows') or []
                            headers = check.payload.get('headers') or []
                            value['chart_summary'] = {
                                'headers': list(headers),
                                'row_count': len(rows),
                                'sizes': [str(r[0]) for r in rows[:8] if r],
                            }
                        else:
                            value['chart_summary'] = None
                elif module == 'video':
                    value['files'] = [{'name': p.name, 'bytes': p.stat().st_size} for p in check.files]
            except (OSError, ValueError) as exc:
                value.update(status='invalid', reasons=[str(exc)])
            value['accepted_files'] = [p.name for p in check.files] if value['status'] == 'ready' else []
            by_name = {v['name']: v for v in value['files']}
            value['over_99_limit'] = (len([n for n in value['ordered_files'] if not by_name.get(n, {}).get('too_tall')]) > 99
                                      if module in ORDERED_MODULES else len(value['files']) > 99 if module == 'sku_images' else False)
            modules[module] = value
        loose = [self._info(item, p) for p in sorted(item.iterdir(), key=natural_key)
                 if p.is_file() and not system_file(p) and p.suffix.lower() in IMAGE_EXTENSIONS
                 and not _is_root_managed(item, p)]
        state = self._read_organizer_state(item)
        modules['detail'].update(self._inspect_detail_splits(
            item, item / modules['detail'].get('folder', _FOLDERS['detail'][0]), modules['detail'], state))
        converted_pngs = self._current_png_copies(item, state)
        pngs = [p for p in self._images(item) if p.suffix.lower() == '.png' and not _is_root_chart(item, p)
                and p.relative_to(item).as_posix() not in converted_pngs]
        candidate_pool = self._scan_candidate_pool(item, converted_pngs)
        cleared_modules = sorted(state['cleared_modules'])
        return {'folder_name': item.name, 'bound': bool(item_id), 'item_id': item_id, 'note': note,
                'catalog_match': None, 'candidates': [],
                'modules': modules, 'loose_files': loose, 'loose_count': len(loose), 'png_count': len(pngs),
                'candidate_pool': candidate_pool, 'cleared_modules': cleared_modules,
                'untracked_count': sum(len(v['untracked_files']) for v in modules.values()),
                'revision': revision}

    def inspect_item(self, folder_name, catalog_entries=(), *, fast=None):
        item = self._item(folder_name)
        item_id, note = self._binding(item)
        use_fast = self._is_fast() if fast is None else bool(fast)
        view = None
        for _ in range(3):
            revision = self._revision(item)
            with self._cache_lock:
                check_headers = use_fast and self._decode_failures.get(item.name) != revision
                cache_key = (item.name, revision, check_headers)
                cached = self._item_view_cache.get(cache_key)
                if cached is not None:
                    self._item_view_cache.move_to_end(cache_key)
                    view = copy.deepcopy(cached)
                    break
            candidate = self._inspect_disk(item, item_id, note, revision, fast=check_headers)
            if self._revision(item) == revision:
                view = candidate
                with self._cache_lock:
                    while len(self._item_view_cache) >= 512:
                        self._item_view_cache.popitem(last=False)
                    self._item_view_cache[cache_key] = copy.deepcopy(view)
                break
        if view is None:
            raise ValueError('素材目录在检查期间持续变化，请稍后刷新重试')
        match = next((e for e in catalog_entries if e['item_id'] == item_id), None)
        colors = list(match.get('colors', [])) if match else []
        view['catalog_match'] = match
        view['candidates'] = search_catalog(catalog_entries, note, limit=3)
        sku_mod = view['modules'].get('sku_images')
        if isinstance(sku_mod, dict) and 'has_custom_targets' in sku_mod:
            effective_colors = list(sku_mod['colors']) if sku_mod['has_custom_targets'] else colors
            sku_mod['colors'] = effective_colors
            sku_mod['catalog_colors'] = colors
            for info in sku_mod['files']:
                info.update(color_name=Path(info['name']).stem,
                            color_matches=Path(info['name']).stem in effective_colors)
        view["is_ready"] = is_item_ready(view)
        return view

    def _revision(self, item):
        records = []

        def walk(cur, depth):
            try:
                entries = sorted(cur.iterdir())
            except FileNotFoundError:
                return
            for path in entries:
                relative = path.relative_to(item)
                if '..' in relative.parts or path.is_symlink():
                    self._path(path)
                if system_file(path) and path.name not in ('.order.json', SKU_TARGETS_FILE, ORGANIZER_STATE_FILE):
                    continue
                if path.is_file():
                    try:
                        if path.stat().st_nlink > 1:
                            self._path(path)
                        if path.name in ('.order.json', '尺码表.json', SKU_TARGETS_FILE, ORGANIZER_STATE_FILE):
                            content_token = path.read_bytes().hex()
                        elif depth == 1 and path.name.casefold() in _CHART_NAMES_FOLD and not _reliable_ctime():
                            content_token = content_fingerprint(path)
                        else:
                            content_token = None
                        sig = _strict_file_signature(path)
                    except FileNotFoundError:
                        continue
                    records.append((relative.as_posix(), sig, content_token))
                elif path.is_dir():
                    if path.is_symlink():
                        self._path(path, directory=True)
                    elif depth < 3:
                        walk(path, depth + 1)

        walk(item, 1)
        return hashlib.sha256(json.dumps([item.name, records], ensure_ascii=False).encode('utf-8')).hexdigest()

    def list_items(self, catalog_entries=(), *, fast=None):
        use_fast = self._is_fast() if fast is None else bool(fast)
        if self.single_item_mode:
            folders = [self.root] if not system_file(self.root) else []
        else:
            folders = []
            for folder in sorted(self.root.iterdir(), key=natural_key):
                if system_file(folder):
                    continue
                if not folder.is_dir() and not folder.is_symlink():
                    continue
                folders.append(folder)

        def inspect_one(folder):
            try:
                return self.inspect_item(folder.name, catalog_entries, fast=use_fast)
            except (OSError, ValueError) as exc:
                return {'folder_name': folder.name, 'is_ready': False, 'bound': False, 'item_id': '', 'note': '',
                        'error': str(exc), 'modules': {m: {'status': 'invalid', 'reasons': [str(exc)]} for m in MODULE_ORDER},
                        'candidates': [], 'loose_count': 0, 'png_count': 0, 'untracked_count': 0, 'cleared_modules': [],
                        'candidate_pool': {'images_34': [], 'images_11': [], 'long_image': [], 'detail_groups': [], 'other': []}}

        if len(folders) <= 1:
            return [inspect_one(folder) for folder in folders]
        with ThreadPoolExecutor(max_workers=min(8, len(folders)), thread_name_prefix='organizer-scan') as pool:
            return list(pool.map(inspect_one, folders))

    def scan_bound_tasks(self, *, only_ready=False):
        if type(only_ready) is not bool:
            raise ValueError("only_ready 必须为布尔值")
        scan, groups = ScanResult(), {}
        if self.single_item_mode:
            folders = [self.root] if not system_file(self.root) else []
        else:
            folders = []
            for folder in sorted(self.root.iterdir(), key=natural_key):
                if system_file(folder):
                    continue
                if not folder.is_dir() and not folder.is_symlink():
                    continue
                folders.append(folder)
        for folder in folders:
            try:
                item = self._item(folder.name)
                item_id, note = self._binding(item)
            except (OSError, ValueError) as exc:
                scan.errors.append(str(exc))
                continue
            if item_id:
                groups.setdefault(item_id, []).append(Task(item_id, item, note))
            else:
                scan.unrecognized.append(folder.name)
        for item_id, tasks in groups.items():
            if len(tasks) != 1:
                scan.errors.append('重复宝贝ID {}，相关目录均未导入'.format(item_id))
            elif only_ready:
                task = tasks[0]
                folder = task.material_dir.name
                try:
                    full = self.inspect_item(folder, fast=False)
                    if full["is_ready"]:
                        scan.tasks.append(task)
                        continue
                    # A prior disagreement for these exact files still explains
                    # the rejection even though the refreshed list now shows red.
                    with self._cache_lock:
                        known_failure = self._decode_failures.get(folder) == full["revision"]
                    if known_failure or self.inspect_item(folder, fast=True)["is_ready"]:
                        reasons = ["{}：{}".format(MODULE_LABELS[key], "；".join(module["reasons"]))
                                   for key, module in full["modules"].items() if module["status"] == "invalid"]
                        scan.errors.append("{}：完整检查未通过，未同步（{}）".format(
                            folder, "；".join(reasons) or "没有通过检查的素材模块"))
                        with self._cache_lock:
                            self._decode_failures[folder] = full["revision"]
                except (ValueError, OSError) as exc:
                    scan.errors.append("{}：{}".format(folder, exc))
            else:
                scan.tasks.extend(tasks)
        return scan

    @_revision_guard
    def bind_item_id(self, folder_name, item_id, note=None, *, expected_revision=None):
        item = self._item(folder_name)
        validate_item_id(item_id, self.settings.min_item_id_digits)
        old_id, old_note = self._binding(item)
        if note is None:
            note = old_note if old_id else item.name
        if not isinstance(note, str):
            raise ValueError('备注必须是文字')
        note = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', '_', note).replace('..', '_').strip(' .')
        if not self.single_item_mode:
            for folder in self.root.iterdir():
                if (folder != item and not system_file(folder) and not folder.is_symlink()
                        and folder.is_dir() and self._binding(folder)[0] == item_id):
                    raise ValueError('宝贝ID 已绑定其他目录，不能重复绑定')
        if (item_id, note) != (old_id, old_note):
            with self._transaction(item) as tx:
                self._update_organizer_state(tx, item, item_id=item_id, note=note)
        return self.inspect_item(item.name)

    def _images(self, item):
        result = []
        for path in item.iterdir():
            if system_file(path):
                continue
            if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS:
                result.append(path)
            elif path.is_dir() and path.name in {n for names in _FOLDERS.values() for n in names}:
                result.extend(p for p in path.iterdir() if p.is_file() and not system_file(p) and p.suffix.lower() in IMAGE_EXTENSIONS)
        return sorted(result, key=lambda p: str(p))

    @staticmethod
    def _composite_rgb(image):
        if image.mode in ('RGBA', 'LA') or 'transparency' in image.info:
            with image.convert('RGBA') as rgba:
                rgb = Image.new('RGB', image.size, (255, 255, 255))
                with rgba.getchannel('A') as alpha:
                    rgb.paste(rgba, mask=alpha)
                return rgb
        return image.convert('RGB')

    @staticmethod
    def _jpeg(path):
        with Image.open(path) as source:
            source.load()
            with ImageOps.exif_transpose(source) as image, MaterialWorkspace._composite_rgb(image) as rgb:
                output = io.BytesIO()
                rgb.save(output, format='JPEG', quality=95, subsampling=0)
                return output.getvalue()

    @staticmethod
    def _unique(path, used):
        stem, suffix, number = path.stem, path.suffix, 2
        candidate = path
        while candidate.name.casefold() in used:
            candidate = path.with_name('{}_{}{}'.format(stem, number, suffix))
            number += 1
        used.add(candidate.name.casefold())
        return candidate

    def _rewrite_order(self, tx, folder, replacements=None, append=()):
        path = self._path(folder / '.order.json')
        if not path.exists():
            return
        state = json.loads(path.read_text(encoding='utf-8'))
        ordered, disabled = _schema(state)
        mapping = replacements or {}
        data = {'schema_version': 1, 'ordered_files': [mapping.get(n, n) for n in ordered] + list(append),
                'disabled_files': [mapping.get(n, n) for n in disabled]}
        _schema(data)
        # 保留原有 untracked 告警；转换与归档不能擅自确认用户尚未选择的新图。
        tx.write_json(path, data)

    @_revision_guard
    def convert_pngs(self, folder_name, files=None, *, expected_revision=None):
        item = self._item(folder_name)
        self._convert_pngs_core(item, files=files)
        return self.inspect_item(item.name)

    def _convert_pngs_core(self, item, files=None):
        sources = ([self._source(item, n) for n in files] if files is not None
                   else [p for p in self._images(item) if p.suffix.lower() == '.png' and not _is_root_chart(item, p)])
        if len(set(sources)) != len(sources) or any(p.suffix.lower() != '.png' for p in sources):
            raise ValueError('请选择不重复的 PNG 文件')
        managed_dirs = {item / name for names in _FOLDERS.values() for name in names}
        copies = self._current_png_copies(item, self._read_organizer_state(item))
        plans, used, rewrites = [], {}, {}
        new_copies = []
        reused_count = 0
        for source in sources:
            if source.relative_to(item).as_posix() in copies:
                continue
            managed = source.parent in managed_dirs or _is_root_managed(item, source)
            if managed and source.parent != item and (source.parent / '.order.json').exists():
                state = inspect_module_order(source.parent)
                if state['warnings'] and not state['untracked_files']:
                    raise ValueError('请先修复排序文件：' + '；'.join(state['warnings']))
            original_sig = file_signature(source)
            content = self._jpeg(source)
            if not managed:
                derived_name = re.compile(re.escape(source.stem) + r'(?:_\d+)?\.jpg', re.IGNORECASE)
                existing = next((p for p in sorted(source.parent.iterdir()) if derived_name.fullmatch(p.name)
                                 and p.is_file() and self._path(p).read_bytes() == content), None)
                if existing is not None:
                    new_copies.append((source, existing, original_sig))
                    reused_count += 1
                    continue
            names = used.setdefault(source.parent, {p.name.casefold() for p in source.parent.iterdir()})
            target = self._unique(source.with_suffix('.jpg'), names)
            plans.append((source, target, content, managed))
            if managed and source.parent != item:
                rewrites.setdefault(source.parent, {})[source.name] = target.name
            if not managed:
                new_copies.append((source, target, original_sig))
        if not plans and not new_copies:
            return 0, 0
        with self._transaction(item) as tx:
            for source, target, content, managed in plans:
                if managed:
                    tx.backup(source)
                tx.write_new_image(source, target, content)
            for folder, mapping in rewrites.items():
                self._rewrite_order(tx, folder, mapping)
            if new_copies:
                for source, target, original_sig in new_copies:
                    target_sig = file_signature(target)
                    if file_signature(source) != original_sig or target_sig is None:
                        raise ValueError('转换时原图或副本已有变动，请刷新后重试')
                    copies[source.relative_to(item).as_posix()] = [target.relative_to(item).as_posix(),
                                                                   list(original_sig), list(target_sig)]
                self._update_organizer_state(tx, item, png_copies=copies)
        return len(plans), reused_count

    @_revision_guard
    def route_loose_files(self, folder_name, assignments=None, *, expected_revision=None):
        item = self._item(folder_name)
        automatic = assignments is None
        loose_files = self.inspect_item(folder_name)['loose_files']
        if automatic:
            copies = self._current_png_copies(item, self._read_organizer_state(item))
            assignments = [{'file': v['name'], 'target_module': v['recommended_module']}
                           for v in loose_files if 'recommended_module' in v and v['relpath'] not in copies]
        plans, seen, appends = [], set(), {}
        loose = {v['name'] for v in loose_files}
        for assignment in assignments:
            if assignment.get('skip'):
                continue
            name, module = assignment['file'], assignment['target_module']
            if name not in loose or name in seen:
                raise ValueError('只能归档不重复的款根散落图')
            seen.add(name)
            source = self._source(item, name)
            with Image.open(source) as image:
                image.load()
                kind, orientation = image.format, image.getexif().get(274)
                if kind not in (('JPEG', 'PNG') if automatic else ('JPEG', 'PNG', 'WEBP')):
                    raise ValueError('归档只支持真实 JPG/PNG/WebP')
            content = None
            extension = '.jpg' if kind == 'WEBP' or module == 'sku_images' else source.suffix.lower()
            if module == 'long_image':
                target = item / ('长图' + extension)
                existing_long = find_root_entries(item, LONG_NAMES)
                if (automatic and len(existing_long) == 1
                        and existing_long[0].name.casefold() == target.name.casefold()
                        and self._path(existing_long[0]).read_bytes() == source.read_bytes()):
                    continue
                if existing_long or any(t.parent == item and t.name.casefold() in _LONG_NAMES_FOLD for _, t, _ in plans):
                    raise ValueError('已有长图，请人工确认，未覆盖')
            elif module in ORDERED_MODULES:
                folder = self._module_folder(item, module)
                target_name = assignment.get('target_name') or source.with_suffix(extension).name
                validate_filename(target_name)
                if Path(target_name).suffix.lower() != extension:
                    raise ValueError('归档不能通过修改扩展名转换图片格式，请先转换 PNG')
                target = folder / target_name
            elif module == 'sku_images':
                color = self._color_name(assignment.get('color_name') or source.stem)
                folder = self._module_folder(item, module)
                if folder.exists() and any(p.stem.casefold() == color.casefold() for p in folder.iterdir() if not system_file(p)):
                    raise ValueError('SKU 颜色目标已存在，未覆盖')
                target = folder / (color + '.jpg')
            else:
                raise ValueError('不支持的归档模块')
            if kind == 'WEBP' or module == 'sku_images':
                content = source.read_bytes() if kind == 'JPEG' and orientation in (None, 1) else self._jpeg(source)
            self._path(target)
            existing = next((p for p in target.parent.iterdir() if p.name.casefold() == target.name.casefold()), None) if target.parent.exists() else None
            if (automatic and existing is not None and existing.is_file() and
                    self._path(existing).read_bytes() == (source.read_bytes() if content is None else content)):
                continue
            if existing is not None or any(str(t).casefold() == str(target).casefold() for _, t, _ in plans):
                raise ValueError('归档目标已存在或重复，未覆盖')
            plans.append((source, target, content))
            if module in ORDERED_MODULES:
                appends.setdefault(target.parent, []).append(target.name)
        routed_modules = set(appends)
        for assignment in assignments:
            if not assignment.get('skip'):
                routed_modules.add(assignment['target_module'])
        with self._transaction(item) as tx:
            for source, target, content in plans:
                self._path(target.parent, directory=True).mkdir(exist_ok=True)
                tx.write_new_image(source, target, content)
            for folder, names in appends.items():
                self._rewrite_order(tx, folder, append=names)
            if routed_modules and (self._read_organizer_state(item)['cleared_modules'] & routed_modules):
                self._update_organizer_state(tx, item, remove_cleared=routed_modules)
        return self.inspect_item(item.name)

    @_revision_guard
    def save_order(self, folder_name, module, ordered_files, disabled_files=(), *, expected_revision=None):
        item = self._item(folder_name)
        if module not in ORDERED_MODULES:
            raise ValueError('该模块不支持排序')
        folder = self._module_folder(item, module)
        ordered, disabled = _schema({'schema_version': 1, 'ordered_files': ordered_files,
                                    'disabled_files': list(disabled_files)})
        # 显式排序可修复损坏清单，但仍须完整登记合法的磁盘文件。
        disk = {p.name for p in _disk(folder)}
        if disk != set(ordered + disabled):
            raise ValueError('顺序必须完整包含合法目录文件')
        with self._transaction(item) as tx:
            tx.write_json(folder / '.order.json', {'schema_version': 1, 'ordered_files': ordered, 'disabled_files': disabled})
        return self.inspect_item(item.name)

    @_revision_guard
    def renumber_files(self, folder_name, module, *, expected_revision=None):
        item = self._item(folder_name)
        if module not in ORDERED_MODULES:
            raise ValueError('该模块不支持排序')
        def backup(paths):
            with self._transaction(item, material=False) as tx:
                for path in paths:
                    tx.write_new_image(path, self._backup_target(item, path))

        renumber_ordered_files(self._module_folder(item, module), backup=backup)
        self.mutation_serial += 1
        return self.inspect_item(item.name)

    @staticmethod
    def _color_name(name):
        if (not isinstance(name, str) or not name.strip() or name != name.strip() or name.endswith('.')
                or name.startswith('.') or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', name)
                or any(unicodedata.category(c) == 'Cc' for c in name)
                or name.upper().split('.')[0] in {'CON', 'PRN', 'AUX', 'NUL'}
                | {'COM' + str(i) for i in range(1, 10)} | {'LPT' + str(i) for i in range(1, 10)}):
            raise ValueError('颜色名包含非法字符或 Windows 保留文件名')
        return name

    def clear_sku_targets_override(self, folder_name):
        item = self._item(folder_name)
        sku_targets_path = self._path(item / SKU_TARGETS_FILE)
        if not sku_targets_path.exists():
            return False
        with self._transaction(item) as tx:
            tx.backup(sku_targets_path)
        return True

    @_revision_guard
    def save_sku_targets(self, folder_name, colors, *, rename_from=None, remove_deleted_files=False,
                         removed_colors=None, reset_to_catalog=False, expected_revision=None):
        item = self._item(folder_name)
        if reset_to_catalog:
            self.clear_sku_targets_override(folder_name)
            return self.inspect_item(item.name)
        if not isinstance(colors, list):
            raise ValueError('SKU 名称列表必须是数组')
        seen, validated = set(), []
        for raw in colors:
            color = self._color_name(raw)
            if color.casefold() in seen:
                raise ValueError('SKU 名称重复（含大小写冲突）：' + color)
            seen.add(color.casefold())
            validated.append(color)
        sku_targets_path = self._path(item / SKU_TARGETS_FILE)
        old_custom_exists, old_custom_colors = False, []
        if sku_targets_path.exists():
            try:
                old_custom_exists, old_custom_colors = self._read_sku_targets(item)
            except ValueError:
                old_custom_exists, old_custom_colors = True, []
        sku_folder = self._module_folder(item, 'sku_images')
        affected_backups, prepared_renames, renamed_old_cf = set(), [], set()
        if rename_from is not None:
            if not isinstance(rename_from, dict):
                raise ValueError('SKU 改名映射格式不正确')
            rename_targets_cf = set()
            for old_raw, new_raw in rename_from.items():
                old_c = self._color_name(old_raw)
                new_c = self._color_name(new_raw)
                if new_c.casefold() not in seen:
                    raise ValueError('改名后的 SKU 名称必须在目标列表中：' + new_c)
                if old_c.casefold() in renamed_old_cf or new_c.casefold() in rename_targets_cf:
                    raise ValueError('SKU 改名存在重复来源或目标：' + new_c)
                renamed_old_cf.add(old_c.casefold())
                rename_targets_cf.add(new_c.casefold())
                if sku_folder.exists():
                    matches = [p for p in sku_folder.iterdir() if not system_file(p) and p.is_file()
                               and p.suffix.lower() in IMAGE_EXTENSIONS and p.stem.casefold() == old_c.casefold()]
                    if len(matches) > 1:
                        raise ValueError('旧 SKU 颜色存在多个同名文件，请先清理：' + old_c)
                    if len(matches) == 1:
                        src = self._path(matches[0])
                        with Image.open(src) as image:
                            image.load()
                            kind = image.format
                            orientation = image.getexif().get(274)
                        if kind not in ('JPEG', 'PNG', 'WEBP'):
                            raise ValueError('SKU 原图格式不支持：' + src.name)
                        content = src.read_bytes() if kind == 'JPEG' and orientation in (None, 1) else self._jpeg(src)
                        target = self._path(sku_folder / (new_c + '.jpg'))
                        prepared_renames.append((target, content))
                        affected_backups.add(src)
                        for p in sku_folder.iterdir():
                            if (not system_file(p) and p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
                                    and p.stem.casefold() == new_c.casefold()):
                                affected_backups.add(self._path(p))
        if remove_deleted_files and sku_folder.exists():
            removed_cf = set()
            if old_custom_exists:
                removed_cf.update(c.casefold() for c in old_custom_colors if c.casefold() not in seen)
            if removed_colors is not None:
                if not isinstance(removed_colors, (list, tuple)):
                    raise ValueError('removed_colors 必须是列表')
                removed_cf.update(self._color_name(c).casefold() for c in removed_colors if self._color_name(c).casefold() not in seen)
            removed_cf -= renamed_old_cf
            for p in sku_folder.iterdir():
                if (not system_file(p) and p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
                        and p.stem.casefold() in removed_cf):
                    affected_backups.add(self._path(p))
        with self._transaction(item) as tx:
            for path in sorted(affected_backups):
                tx.backup(path)
            if prepared_renames:
                self._path(sku_folder, directory=True).mkdir(exist_ok=True)
                for target, content in prepared_renames:
                    tx.write(target, content)
            tx.write_json(sku_targets_path, {'schema_version': 1, 'colors': validated})
        return self.inspect_item(item.name)

    @_revision_guard
    def apply_sku_mapping(self, folder_name, mappings, *, copy_sources=False, expected_revision=None):
        item = self._item(folder_name)
        folder = self._module_folder(item, 'sku_images')
        plans, seen, sources, ordered_colors = [], set(), set(), []
        allowed_kinds = ('PNG', 'JPEG', 'WEBP') if copy_sources else ('PNG', 'JPEG')
        for mapping in mappings:
            color = self._color_name(mapping['color_name'])
            source = self._source(item, mapping['source_relpath'])
            if copy_sources:
                if _is_root_chart(item, source):
                    raise ValueError('尺码表截图不能直接作为 SKU 来源')
                if color.casefold() in seen:
                    raise ValueError('本次映射存在重复颜色')
            else:
                if source.parent not in (item, folder) or _is_root_managed(item, source):
                    raise ValueError('SKU 来源只允许 SKU图 或散落图')
                if color.casefold() in seen or source in sources:
                    raise ValueError('本次映射存在重复颜色或重复源文件')
            seen.add(color.casefold())
            ordered_colors.append(color)
            sources.add(source)
            target = self._path(folder / (color + '.jpg'))
            with Image.open(source) as image:
                image.load()
                kind = image.format
                orientation = image.getexif().get(274)
            if kind not in allowed_kinds:
                raise ValueError('SKU 来源只支持真实 JPG/PNG/WebP' if copy_sources else 'SKU 来源只支持真实 JPG/PNG')
            content = source.read_bytes() if kind == 'JPEG' and orientation in (None, 1) else self._jpeg(source)
            plans.append((source, target, content))
        sku_targets_path = self._path(item / SKU_TARGETS_FILE)
        has_custom, custom_colors = self._read_sku_targets(item) if sku_targets_path.exists() else (False, [])
        custom_updated = None
        if has_custom:
            custom_seen = {c.casefold() for c in custom_colors}
            added = [c for c in ordered_colors if c.casefold() not in custom_seen and not custom_seen.add(c.casefold())]
            if added:
                custom_updated = list(custom_colors) + added
        self._path(folder, directory=True).mkdir(exist_ok=True)
        with self._transaction(item) as tx:
            # 先读取全部源、再备份全部受影响文件，支持 A/B 互换且不自覆盖。
            affected = {target for _, target, _ in plans if target.exists()}
            if not copy_sources:
                affected.update(source for source in sources if source.parent == folder)
            affected.update(p for p in folder.iterdir() if not system_file(p)
                            and p.suffix.lower() in IMAGE_EXTENSIONS and p.stem.casefold() in seen)
            for path in sorted(affected):
                tx.backup(path)
            for _, target, content in plans:
                tx.write(target, content)
            if custom_updated is not None:
                tx.write_json(sku_targets_path, {'schema_version': 1, 'colors': custom_updated})
            if 'sku_images' in self._read_organizer_state(item)['cleared_modules']:
                self._update_organizer_state(tx, item, remove_cleared=('sku_images',))
        return self.inspect_item(item.name)

    def _plan_place_candidates(self, item, assignments):
        if not isinstance(assignments, list):
            raise ValueError('归位清单必须是列表')
        managed_dirs = {item / n for names in _FOLDERS.values() for n in names
                        if (item / n).exists() or (item / n).is_symlink()}
        plans, seen_sources, recycle_moves = [], set(), []
        folder_orders, used_by_folder, replaced_in_folder = {}, {}, {}
        touched_modules = set()
        recycle_dir = self._path(item / RECYCLE_DIR_NAME, directory=True)
        recycle_used = None
        long_planned = False
        for assignment in assignments:
            relpath = assignment['relpath']
            module = assignment['target_module']
            if module not in ('images_11', 'images_34', 'long_image', 'detail'):
                raise ValueError('不支持的归位模块：' + str(module))
            source = self._source(item, relpath)
            if source in seen_sources:
                raise ValueError('不能重复归位同一张图片：' + relpath)
            if any(d in source.parents for d in managed_dirs) or _is_root_managed(item, source):
                raise ValueError('只能归位未入槽的候选图片：' + relpath)
            seen_sources.add(source)
            with Image.open(source) as image:
                kind = image.format
                orientation = _header_orientation(image, source)
                if kind not in ('JPEG', 'PNG', 'WEBP'):
                    raise ValueError('归位只支持真实 JPG/PNG/WebP 图片：' + source.name)
                direct_move = (kind == 'JPEG' and orientation in (None, 1) and source.suffix.lower() in ('.jpg', '.jpeg'))
                if not direct_move and kind == 'JPEG' and orientation in (None, 1):
                    image.load()
            content = None if direct_move else (source.read_bytes() if kind == 'JPEG' and orientation in (None, 1) else self._jpeg(source))
            if module == 'long_image':
                replace_long = bool(assignment.get('replace'))
                existing_long = [self._path(p) for p in find_root_entries(item, LONG_NAMES)]
                if long_planned or (existing_long and not replace_long):
                    raise ValueError('已有长图，请先清空或用单图替换')
                if existing_long and replace_long:
                    if recycle_used is None:
                        recycle_used = {p.name.casefold() for p in recycle_dir.iterdir()} if recycle_dir.exists() else set()
                    for old_p in existing_long:
                        recycle_moves.append((old_p, self._unique(recycle_dir / old_p.name, recycle_used)))
                long_planned = True
                target = self._path(item / '长图.jpg')
                touched_modules.add('long_image')
            else:
                folder = self._module_folder(item, module)
                if folder not in folder_orders:
                    if folder.exists():
                        state = inspect_module_order(folder)
                        if state['warnings']:
                            raise ValueError('请先确认新增文件并修复排序清单：' + '；'.join(state['warnings']))
                        folder_orders[folder] = {
                            'ordered': list(state['ordered_files']),
                            'disabled': list(state['disabled_files']),
                            'has_manifest': state['has_manifest'],
                        }
                        used_by_folder[folder] = {p.name.casefold() for p in folder.iterdir()}
                    else:
                        folder_orders[folder] = {'ordered': [], 'disabled': [], 'has_manifest': False}
                        used_by_folder[folder] = set()
                    replaced_in_folder[folder] = set()
                fstate = folder_orders[folder]
                used = used_by_folder[folder]
                replace_file = assignment.get('replace_file')
                base_name = assignment.get('target_name') or source.name
                validate_filename(base_name)
                ext = source.suffix.lower() if direct_move else '.jpg'
                if replace_file is not None:
                    replace_name = validate_filename(replace_file)
                    if replace_name not in fstate['ordered'] or replace_name in replaced_in_folder[folder]:
                        raise ValueError('原位替换目标不存在：' + replace_name)
                    old_path = self._path(folder / replace_name)
                    if not old_path.is_file():
                        raise ValueError('原位替换目标不存在：' + replace_name)
                    replaced_in_folder[folder].add(replace_name)
                    if recycle_used is None:
                        recycle_used = {p.name.casefold() for p in recycle_dir.iterdir()} if recycle_dir.exists() else set()
                    recycle_moves.append((old_path, self._unique(recycle_dir / old_path.name, recycle_used)))
                    used.discard(old_path.name.casefold())
                    target = self._unique(folder / (Path(base_name).stem + ext), used)
                    self._path(target)
                    fstate['ordered'][fstate['ordered'].index(replace_name)] = target.name
                else:
                    target = self._unique(folder / (Path(base_name).stem + ext), used)
                    self._path(target)
                    fstate['ordered'].append(target.name)
                touched_modules.add(module)
            plans.append((source, target, content))
        return plans, recycle_moves, folder_orders, touched_modules

    def _commit_place_plans(self, item, plans, recycle_moves, folder_orders, touched_modules=()):
        with self._transaction(item) as tx:
            if recycle_moves:
                self._path(item / RECYCLE_DIR_NAME, directory=True).mkdir(exist_ok=True)
                for old_path, recycle_target in recycle_moves:
                    tx.move(old_path, recycle_target)
            for source, target, content in plans:
                self._path(target.parent, directory=True).mkdir(exist_ok=True)
                tx.write_new_image(source, target, content)
            for folder, fstate in folder_orders.items():
                natural = [p.name for p in sorted((p for p in folder.iterdir() if not system_file(p)), key=natural_key)]
                if fstate['has_manifest'] or fstate['disabled'] or fstate['ordered'] != natural:
                    tx.write_json(folder / '.order.json', {
                        'schema_version': 1,
                        'ordered_files': fstate['ordered'],
                        'disabled_files': fstate['disabled'],
                    })
            if touched_modules and (self._read_organizer_state(item)['cleared_modules'] & set(touched_modules)):
                self._update_organizer_state(tx, item, remove_cleared=touched_modules)

    @_revision_guard
    def place_candidates(self, folder_name, assignments, *, expected_revision=None):
        item = self._item(folder_name)
        plans, recycle_moves, folder_orders, touched_modules = self._plan_place_candidates(item, assignments)
        if plans:
            self._commit_place_plans(item, plans, recycle_moves, folder_orders, touched_modules)
        return self.inspect_item(item.name)

    @_revision_guard
    def auto_organize_item(self, folder_name, *, force=False, expected_revision=None):
        item = self._item(folder_name)
        view = self.inspect_item(item.name)
        modules, pool = view['modules'], view['candidate_pool']
        skipped = set() if force else set(view.get('cleared_modules', ()))
        assignments = []
        if ('detail' not in skipped and modules['detail']['status'] == 'no_material'
                and not modules['detail']['files'] and not modules['detail'].get('has_manifest')):
            if pool['detail_groups']:
                for info in pool['detail_groups'][0]['files']:
                    assignments.append({'relpath': info['relpath'], 'target_module': 'detail'})
        for mod in ('images_11', 'images_34'):
            mod_val = modules[mod]
            if mod in skipped or mod_val['status'] != 'no_material' or mod_val['files'] or mod_val.get('has_manifest'):
                continue
            valid = [c for c in pool[mod] if c.get('ratio_ok') and not c.get('error')]
            for c in valid[:5]:
                assignments.append({'relpath': c['relpath'], 'target_module': mod})
        long_val = modules['long_image']
        if 'long_image' not in skipped and long_val['status'] == 'no_material' and not long_val['files']:
            valid_long = [c for c in pool['long_image'] if c.get('ratio_ok') and not c.get('error')]
            if valid_long:
                assignments.append({'relpath': valid_long[0]['relpath'], 'target_module': 'long_image'})
        if not assignments:
            if force and view.get('cleared_modules'):
                with self._transaction(item) as tx:
                    self._update_organizer_state(tx, item, remove_cleared=view['cleared_modules'])
                return self.inspect_item(item.name)
            return view
        plans, recycle_moves, folder_orders, touched_modules = self._plan_place_candidates(item, assignments)
        if force and view.get('cleared_modules'):
            touched_modules = set(touched_modules) | set(view['cleared_modules'])
        self._commit_place_plans(item, plans, recycle_moves, folder_orders, touched_modules)
        return self.inspect_item(item.name)

    def batch_auto_organize(self):
        with self._lock:
            rows = self.list_items()
            organized, valid_count, errors = [], 0, []
            for row in rows:
                if row.get('error'):
                    continue
                valid_count += 1
                before = self.mutation_serial
                try:
                    self.auto_organize_item(row['folder_name'])
                except (OSError, ValueError, Image.DecompressionBombError) as exc:
                    errors.append('{}: {}'.format(row['folder_name'], exc))
                    continue
                if self.mutation_serial != before:
                    organized.append(row['folder_name'])
            return {'organized_count': len(organized), 'total_count': valid_count,
                    'organized_folders': organized, 'errors': errors}

    @staticmethod
    def _unique_catalog_match(folder_name, catalog_entries):
        cleaned = folder_name.strip()
        if not cleaned or not catalog_entries:
            return None
        tokens = [t for t in re.split(r'[\s_\-]+', cleaned) if t]
        alnum_tokens = [t for t in re.findall(r'[A-Za-z0-9]+', cleaned) if len(t) >= 4 and any(ch.isdigit() for ch in t)]
        candidates_code = list(dict.fromkeys([t for t in tokens if len(t) >= 4 and any(ch.isdigit() for ch in t)] + alnum_tokens))
        exact_hits = set()
        for entry in catalog_entries:
            outer = str(entry.get('outer_id') or '').strip()
            if not outer:
                continue
            outer_cf = outer.casefold()
            if outer_cf == cleaned.casefold() or any(outer_cf == code.casefold() for code in candidates_code):
                exact_hits.add(entry['item_id'])
        if len(exact_hits) == 1:
            return next(iter(exact_hits))
        if len(exact_hits) > 1:
            return None
        long_codes = [c for c in candidates_code if len(c) >= 5]
        if not long_codes:
            return None
        boundary_hits = set()
        for code in long_codes:
            pattern = re.compile(r'(?<![A-Za-z0-9])' + re.escape(code) + r'(?![A-Za-z0-9])', re.IGNORECASE)
            for entry in catalog_entries:
                outer = str(entry.get('outer_id') or '')
                title = str(entry.get('title') or '')
                if pattern.search(outer) or pattern.search(title):
                    boundary_hits.add(entry['item_id'])
        return next(iter(boundary_hits)) if len(boundary_hits) == 1 else None

    def batch_bind_catalog(self, catalog_entries):
        with self._lock:
            if self.single_item_mode:
                bound_ids = {self._binding(self.root)[0]} - {''}
            else:
                bound_ids = {self._binding(p)[0] for p in self.root.iterdir()
                             if p.is_dir() and not system_file(p) and not p.is_symlink()} - {''}
            rows = self.list_items(catalog_entries)
            matches, skipped = [], 0
            for row in rows:
                if row.get('error') or row['bound']:
                    continue
                item_id = self._unique_catalog_match(row['folder_name'], catalog_entries)
                if item_id and item_id not in bound_ids:
                    matches.append((row['folder_name'], item_id))
                else:
                    skipped += 1
            counts = {}
            for _, item_id in matches:
                counts[item_id] = counts.get(item_id, 0) + 1
            done = []
            for folder_name, item_id in matches:
                if counts[item_id] != 1:
                    skipped += 1
                    continue
                result = self.bind_item_id(folder_name, item_id)
                done.append({'from': folder_name, 'to': result['folder_name'], 'item_id': item_id})
                bound_ids.add(item_id)
            return {'bound_count': len(done), 'skipped_count': skipped, 'bound': done}

    def scan_size_chart_candidates(self, folder_name, *, ocr_runner=None):
        item = self._item(folder_name)
        if ocr_runner is None:
            from sizechart.ocr_engine import run_ocr
            ocr_runner = run_ocr
        detail = self._module_folder(item, 'detail')
        detail_files = []
        if detail.exists():
            for p in sorted(detail.iterdir(), key=natural_key):
                if system_file(p):
                    continue
                self._path(p)
                if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS:
                    detail_files.append(p)
        paths = detail_files if detail_files else [
            p for p in self._images(item) if p.parent == item and not _is_root_managed(item, p)]
        candidates = []
        for path in paths:
            info = self._info(item, path)
            try:
                from sizechart.image_crop import corrected_image
                image = corrected_image(path)
                fd, name = tempfile.mkstemp(prefix='.ocr-', suffix='.png', dir=str(item))
                os.close(fd)
                try:
                    image.save(name, format='PNG')
                    tokens = ocr_runner(name)
                finally:
                    Path(name).unlink(missing_ok=True)
                texts = [t.text if hasattr(t, 'text') else t.get('text', '') for t in tokens]
                text = ' '.join(texts)
                hits = [word for word in KEYWORDS if word in text]
                digits = sum(c.isdigit() for c in text) / max(1, len(text))
                if not hits:
                    continue
                ys = []
                for token, content in zip(tokens, texts):
                    if any(w in content for w in KEYWORDS) or re.search(r'\d', content):
                        box = token.box if hasattr(token, 'box') else token.get('box', [])
                        ys.extend(float(point[1]) for point in box)
                width, height = image.size
                crop = [0, max(0, int(min(ys)) - 20), width, min(height, int(max(ys)) + 20)] if ys else [0, 0, width, height]
                candidates.append(dict(info, hit_words=hits, text_preview=text[:300], numeric_density=digits,
                                       score=len(hits) * 10 + digits, suggested_crop_box=crop))
            except (OSError, ValueError) as exc:
                candidates.append(dict(info, score=-1, error=str(exc), hit_words=[]))
        return sorted(candidates, key=lambda c: c['score'], reverse=True)

    def _chart_screenshot(self, item):
        paths = []
        for candidate in find_root_entries(item, CHART_NAMES):
            path = self._path(candidate)
            if not path.is_file():
                raise ValueError('{} 应是尺码截图文件'.format(candidate.name))
            paths.append(path)
        if not paths:
            raise ValueError('未找到尺码截图，请先在详情图点「设尺码」或「框选提取」')
        if len(paths) > 1:
            raise ValueError('找到多张尺码截图，请只保留一张 尺码表.png 或 尺码表.jpg')
        return paths[0]

    def _review_identity(self, item):
        review_path = self._path(item / '尺码表.json')
        try:
            raw = review_path.read_bytes()
        except FileNotFoundError:
            raw = None
        return {'sha256': hashlib.sha256(raw).hexdigest() if raw is not None else None}, raw

    def recognize_size_chart(self, folder_name, *, force_ocr=False, weight_jin_to_kg=False, ocr_parser=None):
        item = self._item(folder_name)
        screenshot = self._chart_screenshot(item)
        fingerprint = content_fingerprint(screenshot)
        review_identity, review_bytes = self._review_identity(item)
        setup_legacy_paths()
        from sizechart.image_crop import corrected_image, validate_processing
        from sizechart.parse_chart import Chart, parse_image
        from sizechart.xls_surgery import validate_chart
        from toolbox.gui.recognition import recognize_chart

        chart = None
        processing = None
        approved = False
        from_saved = False
        if not force_ocr and review_bytes is not None:
            try:
                data = json.loads(review_bytes.decode('utf-8'))
                if (isinstance(data, dict) and type(data.get('schema_version')) is int
                        and data['schema_version'] == 1 and data.get('screenshot_sha256') == fingerprint):
                    loaded = Chart(data['headers'], data['rows'])
                    validate_chart(loaded)
                    proc = None
                    if 'processing' in data:
                        proc = validate_processing(data['processing'], corrected_image(screenshot).size)
                    chart = loaded
                    processing = proc
                    approved = data.get('approved') is True
                    from_saved = True
            except (OSError, ValueError, KeyError, TypeError):
                chart = None
        if chart is None:
            result = recognize_chart(screenshot, ocr_parser or parse_image, crop_box=None,
                                     weight_jin_to_kg=bool(weight_jin_to_kg), temporary_dir=item)
            chart, processing = result['chart'], result['processing']
        if content_fingerprint(screenshot) != fingerprint:
            raise ValueError('识别期间尺码截图发生变化，请重新识别')
        if self._review_identity(item)[0] != review_identity:
            raise ValueError('识别期间尺码表审核状态已变化，请重新加载')
        info = self._info(item, screenshot, 'size_chart')
        return {
            'folder_name': item.name,
            'screenshot_name': screenshot.name,
            'screenshot_url': info['url'],
            'screenshot_sha256': fingerprint,
            'review_identity': review_identity,
            'headers': list(chart.headers),
            'rows': [list(row) for row in chart.rows],
            'suspicious_cells': [] if from_saved else [list(pair) for pair in sorted(chart.suspects)],
            'approved': approved,
            'from_saved': from_saved,
            'processing': processing,
        }

    @_revision_guard
    def approve_size_chart(self, folder_name, *, screenshot_sha256, headers, rows,
                           processing=None, expected_revision=None, expected_review_identity=None):
        item = self._item(folder_name)
        screenshot = self._chart_screenshot(item)
        if expected_review_identity is not None:
            expected_review_identity = _validate_review_identity(expected_review_identity)
        if (not isinstance(screenshot_sha256, str) or not screenshot_sha256
                or content_fingerprint(screenshot) != screenshot_sha256):
            raise ValueError('尺码截图已变化，请重新识别并审核')
        if not isinstance(headers, list) or not isinstance(rows, list) or any(not isinstance(r, list) for r in rows):
            raise ValueError('尺码表格式不合格')
        setup_legacy_paths()
        from sizechart.image_crop import corrected_image, validate_processing
        data = {
            'schema_version': 1,
            'approved': True,
            'reviewed_at': datetime.now(timezone.utc).isoformat(),
            'screenshot_sha256': screenshot_sha256,
            'headers': list(headers),
            'rows': [list(row) for row in rows],
        }
        if processing is not None:
            data['processing'] = validate_processing(processing, corrected_image(screenshot).size)
        _review_data(data)
        if expected_review_identity is not None and self._review_identity(item)[0] != expected_review_identity:
            from .server import OrganizerConflict
            raise OrganizerConflict('磁盘审核身份已变化，请重新加载最新尺码表后再保存')
        with self._transaction(item) as tx:
            tx.write_json(self._path(item / '尺码表.json'), data)
            if 'size_chart' in self._read_organizer_state(item)['cleared_modules']:
                self._update_organizer_state(tx, item, remove_cleared=('size_chart',))
            if content_fingerprint(screenshot) != screenshot_sha256:
                raise ValueError('保存期间尺码截图发生变化，请重新审核')
        return self.inspect_item(item.name)

    def batch_convert_pngs(self):
        with self._lock:
            rows = self.list_items()
            converted, skipped, total_pngs, reused_pngs, errors = [], [], 0, 0, []
            for row in rows:
                folder_name = row['folder_name']
                if row.get('error'):
                    skipped.append(folder_name)
                    errors.append('{}: 跳过（目录检查失败：{}）'.format(folder_name, row['error']))
                    continue
                if row.get('png_count', 0) <= 0:
                    continue
                try:
                    written, reused = self._convert_pngs_core(self._item(folder_name))
                except (OSError, ValueError, Image.DecompressionBombError) as exc:
                    errors.append('{}: {}'.format(folder_name, exc))
                    continue
                if written > 0 or reused > 0:
                    converted.append(folder_name)
                    total_pngs += written
                    reused_pngs += reused
                    try:
                        self.inspect_item(folder_name)
                    except (OSError, ValueError) as exc:
                        detail = ('已新转 {} 张、复用 {} 张 JPG'.format(written, reused) if reused
                                  else '已转换 {} 张 PNG'.format(written))
                        errors.append('{}: {}，但刷新状态失败（{}）'.format(folder_name, detail, exc))
            return {
                'converted_count': len(converted),
                'total_pngs': total_pngs,
                'reused_pngs': reused_pngs,
                'converted_folders': converted,
                'skipped_folders': skipped,
                'errors': errors,
            }

    @_revision_guard
    def extract_size_chart(self, folder_name, source_relpath, *, crop_box=None, expected_revision=None):
        item = self._item(folder_name)
        source = self._source(item, source_relpath)
        from sizechart.image_crop import validate_processing
        with Image.open(source) as original:
            original.load()
            with ImageOps.exif_transpose(original) as corrected:
                image = self._composite_rgb(corrected)
        if crop_box is not None:
            box = validate_processing({'version': 1, 'crop_box': crop_box, 'weight_jin_to_kg': False}, image.size)['crop_box']
            image = image.crop(box)
        output = io.BytesIO()
        with self._composite_rgb(image) as rgb:
            rgb.save(output, format='PNG')
        image.close()
        with self._transaction(item) as tx:
            for candidate in find_root_entries(item, CHART_NAMES + ('尺码表.json',)):
                tx.backup(self._path(candidate))
            tx.write(item / '尺码表.png', output.getvalue())
            if 'size_chart' in self._read_organizer_state(item)['cleared_modules']:
                self._update_organizer_state(tx, item, remove_cleared=('size_chart',))
        return self.inspect_item(item.name)

    def _inspect_detail_splits(self, item, folder, detail_value, state):
        ordered = detail_value['ordered_files']
        matching = []
        clean = folder.is_dir() and not (detail_value['warnings'] or detail_value['untracked_files'])

        def matches(path, signature, sha256, ctime):
            return (self._path(path).is_file() and list(file_signature(path)) == signature
                    and ((_reliable_ctime() and path.stat().st_ctime_ns == ctime)
                         or hashlib.sha256(path.read_bytes()).hexdigest() == sha256))

        for record in state['detail_splits']:
            names = [segment['name'] for segment in record['segments']]
            try:
                if not folder.is_dir() or names[0] not in ordered:
                    continue
                start = ordered.index(names[0])
                if ordered[start:start + len(names)] != names:
                    continue
                original = record['original_name']
                if any(p.name.casefold() == original.casefold() and p.name not in names
                       for p in folder.iterdir() if not system_file(p)):
                    continue
                if not matches(item / record['backup_relpath'], record['backup_signature'], record['backup_sha256'],
                               record.get('backup_ctime_ns')):
                    continue
                if not all(matches(folder / s['name'], s['signature'], s['sha256'], s.get('ctime_ns'))
                           for s in record['segments']):
                    continue
            except (OSError, ValueError, TypeError):
                continue
            matching.append(dict(split_id=record['split_id'], original_name=original,
                                 segment_names=names, segment_count=len(names), created_at=record['created_at']))
        return dict(undoable_splits=matching if clean else [],
                    stale_split_count=len(state['detail_splits']) - len(matching))

    def preview_detail_split(self, folder_name, target_file):
        item = self._item(folder_name)
        folder = self._module_folder(item, 'detail')
        path = self._path(folder / validate_filename(target_file))
        info = self._info(item, path, 'detail')
        with load_detail_rgb(path) as rgb:
            return dict(filename=path.name, url=info['url'], **analyze_detail_splits(rgb))

    @_revision_guard
    def split_tall_details(self, folder_name, *, files=None, allow_fallback=False,
                           custom_cuts=None, expected_revision=None):
        if (allow_fallback or custom_cuts is not None) and not (isinstance(files, list) and len(files) == 1):
            raise ValueError('人工确认切段每次只允许处理一张图片')
        item = self._item(folder_name)
        folder = self._module_folder(item, 'detail')
        order = inspect_module_order(folder)
        if order['warnings'] or order['untracked_files']:
            raise ValueError('请先修复详情图顺序并确认新增图片')
        ordered, disabled = order['ordered_files'], order['disabled_files']
        if files is not None and (not isinstance(files, list) or not files
                                  or len(set(files)) != len(files) or any(n not in ordered for n in files)):
            raise ValueError('请选择不重复的已启用详情图')
        state = self._read_organizer_state(item)
        used = {p.name.casefold() for p in folder.iterdir()}
        plans, new_ordered, unsplit = [], [], []
        initial_revision = self._revision(item)
        accepted = 0
        for name in ordered:
            source = self._path(folder / name)
            tall = media_meta.detail_too_tall(source)
            new_ordered.append(name)
            if not tall:
                accepted += 1
            if (files is not None and name not in files) or (not tall and custom_cuts is None and not allow_fallback):
                continue
            with load_detail_rgb(source) as rgb:
                analysis = analyze_detail_splits(rgb)
                if not analysis['too_tall']:
                    continue
                if custom_cuts is None and not allow_fallback and not analysis['can_auto_split']:
                    unsplit.append(dict(name=name, width=rgb.width, height=rgb.height,
                                        suggested_cuts=analysis['cuts'], reason='未检出可用通栏白边'))
                    continue
                cuts = analysis['cuts'] if custom_cuts is None else custom_cuts
                if (not isinstance(cuts, list) or not cuts or any(type(c) is not int for c in cuts)
                        or any(not 1 <= h <= rgb.width * 2 for h in segment_heights(rgb.height, cuts))):
                    raise ValueError('切线必须为递增整数，且每段高度不能超过宽度的两倍')
                segments = []
                for index, content in enumerate(encode_detail_segments(rgb, cuts, self.settings.max_image_bytes), 1):
                    path = self._unique(folder / '{}_切{:02d}.jpg'.format(source.stem, index), used)
                    segments.append((path, content))
                plans.append((source, segments))
                new_ordered[-1:] = [p.name for p, _ in segments]
                accepted += len(segments) - int(not tall)
        if plans and accepted > 99:
            raise ValueError('切段后启用详情图将超过 99 张')
        if plans:
            if self._revision(item) != initial_revision:
                raise ValueError('切段分析期间素材已改变，请刷新后重试')
            next_splits = list(state['detail_splits'])
            with self._transaction(item) as tx:
                for source, segments in plans:
                    backup = tx.backup(source)
                    records = []
                    for path, content in segments:
                        tx.write_new_image(backup, path, content)
                        records.append(dict(name=path.name, signature=list(file_signature(path)),
                                            sha256=hashlib.sha256(content).hexdigest(), ctime_ns=path.stat().st_ctime_ns))
                    next_splits.append(dict(split_id=uuid.uuid4().hex, created_at=datetime.now(timezone.utc).isoformat(),
                                            original_name=source.name, backup_relpath=backup.relative_to(item).as_posix(),
                                            backup_signature=list(file_signature(backup)), backup_ctime_ns=backup.stat().st_ctime_ns,
                                            backup_sha256=hashlib.sha256(backup.read_bytes()).hexdigest(), segments=records))
                tx.write_json(folder / '.order.json', dict(schema_version=1, ordered_files=new_ordered, disabled_files=disabled))
                self._update_organizer_state(tx, item, remove_cleared=('detail',), detail_splits=next_splits)
        return dict(self.inspect_item(item.name), split_summary=dict(
            split_count=len(plans), generated_count=sum(len(segments) for _, segments in plans),
            split_files=[source.name for source, _ in plans], unsplit_files=unsplit))

    @_revision_guard
    def undo_detail_split(self, folder_name, *, split_id=None, expected_revision=None):
        item = self._item(folder_name)
        folder = self._module_folder(item, 'detail')
        order = inspect_module_order(folder)
        state = self._read_organizer_state(item)
        undoable = self._inspect_detail_splits(item, folder, order, state)['undoable_splits']
        if split_id is None and undoable:
            split_id = undoable[-1]['split_id']
        if not any(entry['split_id'] == split_id for entry in undoable):
            raise ValueError('切段记录已失效或不可撤销，请在 .originals/ 中核对原图备份')
        record = next(entry for entry in state['detail_splits'] if entry['split_id'] == split_id)
        names = [segment['name'] for segment in record['segments']]
        ordered = order['ordered_files']
        start = ordered.index(names[0])
        ordered[start:start + len(names)] = [record['original_name']]
        with self._transaction(item) as tx:
            for name in names:
                tx.backup(folder / name)
            tx.move(item / record['backup_relpath'], folder / record['original_name'])
            tx.write_json(folder / '.order.json', dict(schema_version=1, ordered_files=ordered,
                                                       disabled_files=order['disabled_files']))
            self._update_organizer_state(tx, item, detail_splits=[
                entry for entry in state['detail_splits'] if entry['split_id'] != split_id])
        return self.inspect_item(item.name)

    @_revision_guard
    def clear_module(self, folder_name, module, *, expected_revision=None):
        item = self._item(folder_name)
        if module not in CLEARABLE_MODULES:
            raise ValueError('该模块不允许清空')
        if module in _FOLDERS:
            folder = self._module_folder(item, module)
            paths = list(folder.iterdir()) if folder.exists() else []
            managed = []
            for path in paths:
                # 链接即便具有系统文件名也不能被忽略。
                self._path(path, directory=path.is_dir() and not path.is_symlink())
                if system_file(path) and path.name != '.order.json':
                    continue
                if not path.is_file() or path.name != '.order.json' and path.suffix.lower() not in IMAGE_EXTENSIONS:
                    raise ValueError('模块含未知文件或子目录：' + path.name)
                managed.append(path)
        else:
            names = LONG_NAMES if module == 'long_image' else CHART_NAMES + ('尺码表.json',)
            managed = [self._path(p) for p in find_root_entries(item, names)]
        with self._transaction(item) as tx:
            for path in managed:
                tx.backup(path)
            self._update_organizer_state(tx, item, add_cleared=(module,),
                                         detail_splits=[] if module == 'detail' else None)
        return self.inspect_item(item.name)

    @staticmethod
    def sanitize_upload_stem(filename):
        if not isinstance(filename, str):
            raise ValueError('图片文件名必须是文字')
        stem = Path(filename.replace('\\', '/').rsplit('/', 1)[-1]).stem
        stem = ''.join('_' if c in '<>:"/\\|?*' or unicodedata.category(c) == 'Cc' else c for c in stem)
        stem = re.sub(r'\.{2,}', '_', stem.strip(' .'))[:80].rstrip(' .') or 'image'
        if stem.upper().split('.')[0] in ({'CON', 'PRN', 'AUX', 'NUL'} |
                {'COM' + str(i) for i in range(1, 10)} | {'LPT' + str(i) for i in range(1, 10)}):
            stem = '_' + stem[:79]
        return stem

    def prepare_upload_files(self, raw_files, module, *, color_name=None):
        if module not in CLEARABLE_MODULES:
            raise ValueError('该模块不允许导入图片')
        if not isinstance(raw_files, list) or not 1 <= len(raw_files) <= 50:
            raise ValueError('单批图片数量必须为 1 至 50 张')
        prepared, total = [], 0
        for value in raw_files:
            try:
                if module == 'sku_images' and color_name is None:
                    # 文件词干就是颜色身份；不能清洗路径、字符或截断后悄悄改色。
                    filename = self._color_name(value['filename'])
                    stem = self._color_name(Path(filename).stem)
                else:
                    stem = self.sanitize_upload_stem(value['filename'])
                encoded = value['content_base64']
                if not isinstance(encoded, str) or len(encoded) > 4 * ((self.settings.max_image_bytes + 2) // 3):
                    raise ValueError('单张图片输入大小超过上限')
                raw = base64.b64decode(encoded, validate=True)
                if not 0 < len(raw) <= self.settings.max_image_bytes:
                    raise ValueError('单张图片输入大小超过上限')
                with Image.open(io.BytesIO(raw)) as source:
                    kind = source.format
                    if source.width * source.height > 64_000_000:
                        raise ValueError('图片像素尺寸超过 6400 万上限')
                    if kind not in ('JPEG', 'PNG', 'WEBP'):
                        raise ValueError('只允许真实 JPG/PNG/WebP 图片')
                    if getattr(source, 'is_animated', False) or getattr(source, 'n_frames', 1) != 1:
                        raise ValueError('不支持动图或多帧图片')
                    source.verify()
                with Image.open(io.BytesIO(raw)) as source:
                    source.load()
                    if module != 'size_chart' and kind == 'JPEG' and source.getexif().get(274) in (None, 1):
                        content = raw
                    else:
                        with ImageOps.exif_transpose(source) as corrected, self._composite_rgb(corrected) as rgb:
                            output = io.BytesIO()
                            if module == 'size_chart':
                                rgb.save(output, format='PNG')
                            else:
                                rgb.save(output, format='JPEG', quality=95, subsampling=0)
                            content = output.getvalue()
                total += len(content)
                if len(content) > self.settings.max_image_bytes or total > 20 * 1024 * 1024:
                    raise ValueError('图片输出大小超过单张或单批上限')
                prepared.append(('尺码表.png' if module == 'size_chart' else stem + '.jpg', content))
            except (OSError, SyntaxError, KeyError, TypeError, binascii.Error, Image.DecompressionBombError) as exc:
                raise ValueError('图片解码失败：{}'.format(exc)) from exc
        return prepared

    def _apply_prepared_uploads(self, item, module, prepared, *, mode='append', target_file=None,
                                before_file=None, color_name=None, staged_paths=None):
        if module not in CLEARABLE_MODULES or mode not in ('append', 'insert', 'replace'):
            raise ValueError('不支持的图片模块或导入模式')
        if not prepared or (mode == 'replace' or module in ('long_image', 'size_chart') or color_name is not None) and len(prepared) != 1:
            raise ValueError('该槽位只允许单张图片')
        folder = self._module_folder(item, module) if module in _FOLDERS else item
        used = {p.name.casefold() for p in folder.iterdir()} if folder.exists() else set()
        backups, targets, ordered, disabled, state = [], [], [], [], None
        if module in ORDERED_MODULES:
            state = inspect_module_order(folder) if folder.exists() else {'ordered_files': [], 'disabled_files': [], 'warnings': [], 'has_manifest': False}
            if state['warnings']:
                raise ValueError('请先确认新增文件并修复排序清单：' + '；'.join(state['warnings']))
            ordered, disabled = list(state['ordered_files']), list(state['disabled_files'])
            if mode == 'insert' and before_file not in ordered:
                raise UploadAnchorConflict('插入位置已不存在，请刷新后操作')
            if mode == 'replace':
                if target_file not in ordered + disabled:
                    raise ValueError('原位替换目标不存在')
                old = self._path(folder / validate_filename(target_file))
                if not old.is_file():
                    raise ValueError('原位替换目标不存在')
                backups.append(old)
                target = old.with_suffix('.jpg')
                if target.name.casefold() != old.name.casefold() and target.name.casefold() in used:
                    target = self._unique(target, used)
                targets = [target]
                ordered = [target.name if n == old.name else n for n in ordered]
                disabled = [target.name if n == old.name else n for n in disabled]
            else:
                targets = [self._unique(folder / name, used) for name, _ in prepared]
                index = ordered.index(before_file) if mode == 'insert' else len(ordered)
                ordered[index:index] = [p.name for p in targets]
        elif module == 'sku_images':
            if mode == 'insert':
                raise ValueError('SKU 颜色图不支持插入顺序')
            if color_name is not None:
                color = self._color_name(color_name)
                backups = [self._path(p) for p in folder.iterdir() if not system_file(p) and p.suffix.lower() in IMAGE_EXTENSIONS and p.stem.casefold() == color.casefold()] if folder.exists() else []
                targets = [folder / (color + '.jpg')]
            elif mode == 'replace':
                raise ValueError('SKU 原位替换必须指定颜色名')
            else:
                batch_stems = set()
                for name, _ in prepared:
                    color = self._color_name(Path(name).stem)
                    if color.casefold() in batch_stems:
                        raise ValueError('SKU 导入存在重复颜色名：' + color)
                    batch_stems.add(color.casefold())
                    targets.append(folder / (color + '.jpg'))
                backups = [self._path(p) for p in folder.iterdir() if not system_file(p)
                           and p.suffix.lower() in IMAGE_EXTENSIONS and p.stem.casefold() in batch_stems] if folder.exists() else []
        else:
            names = LONG_NAMES if module == 'long_image' else CHART_NAMES + ('尺码表.json',)
            backups = [self._path(p) for p in find_root_entries(item, names)]
            targets = [item / ('长图.jpg' if module == 'long_image' else '尺码表.png')]
        # 全部验证完成后才创建正式目录、备份和写入。
        for path in targets:
            self._path(path)
        folder.mkdir(exist_ok=True)
        with self._transaction(item) as tx:
            for path in backups:
                tx.backup(path)
            for index, (target, (_, content)) in enumerate(zip(targets, prepared)):
                if staged_paths is None:
                    tx.write(target, content)
                else:
                    tx.move(staged_paths[index], target)
            if module in ORDERED_MODULES:
                natural = [p.name for p in sorted((p for p in folder.iterdir() if not system_file(p)), key=natural_key)]
                if state['has_manifest'] or mode != 'append' or ordered != natural:
                    tx.write_json(folder / '.order.json', {'schema_version': 1, 'ordered_files': ordered, 'disabled_files': disabled})
            if module in self._read_organizer_state(item)['cleared_modules']:
                self._update_organizer_state(tx, item, remove_cleared=(module,))
        return self.inspect_item(item.name)

    @_revision_guard
    def upload_files(self, folder_name, module, files, *, mode='append', target_file=None,
                     before_file=None, color_name=None, expected_revision=None):
        item = self._item(folder_name)
        prepared = self.prepare_upload_files(files, module, color_name=color_name)
        return self._apply_prepared_uploads(item, module, prepared, mode=mode, target_file=target_file,
                                            before_file=before_file, color_name=color_name)

    def _stage_path(self, folder_name, batch_id):
        if not isinstance(batch_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,64}', batch_id):
            raise ValueError('batch_id 格式不合法')
        return self._path(self._item(folder_name) / ('.__upload_stage_' + batch_id), directory=True)

    def _read_stage(self, folder_name, batch_id):
        stage = self._stage_path(folder_name, batch_id)
        manifest = self._path(stage / 'manifest.json')
        data = json.loads(manifest.read_text(encoding='utf-8'))
        if (not isinstance(data, dict) or data.get('owner') != STAGE_OWNER or data.get('batch_id') != batch_id
                or not isinstance(data.get('batches'), dict) or not isinstance(data.get('meta'), dict)):
            raise ValueError('暂存目录所有权清单不合法，保留现场')
        self._validate_batch(0, data['meta'].get('batch_total'))
        return stage, manifest, data

    @staticmethod
    def _validate_batch(batch_index, batch_total):
        if type(batch_total) is not int or type(batch_index) is not int or not 0 <= batch_index < batch_total:
            raise ValueError('batch_index / batch_total 不合法')

    def create_upload_stage(self, folder_name, batch_id, meta):
        with self._lock:
            stage = self._stage_path(folder_name, batch_id)
            self._validate_batch(0, meta.get('batch_total'))
            if meta.get('module') not in CLEARABLE_MODULES or meta.get('mode', 'append') not in ('append', 'insert', 'replace'):
                raise ValueError('不支持的图片模块或导入模式')
            stage.mkdir(exist_ok=False)
            # 发布失败时保留没有所有权清单的目录，绝不据名称前缀清理。
            atomic_json(stage / 'manifest.json', {'owner': STAGE_OWNER, 'batch_id': batch_id, 'meta': meta, 'batches': {}})
            return stage

    def append_upload_stage(self, folder_name, batch_id, batch_index, payload_sha256, raw_files, module):
        with self._lock:
            stage, manifest, data = self._read_stage(folder_name, batch_id)
            self._validate_batch(batch_index, data['meta']['batch_total'])
            if data['meta']['module'] != module:
                raise ValueError('暂存模块发生变化')
            previous = data['batches'].get(str(batch_index))
            if previous is not None:
                if previous['payload_sha256'] != payload_sha256:
                    raise ValueError('同一批次索引不允许不同载荷')
                return previous
            prepared = self.prepare_upload_files(raw_files, module, color_name=data['meta'].get('color_name'))
            # 暂存物理名独立于颜色名，合法的长词干或连续点仍在 filename 中原样保留。
            files = [{'name': '{}_{}{}'.format(batch_index, uuid.uuid4().hex, Path(name).suffix), 'filename': name} for name, _ in prepared]
            record = {'payload_sha256': payload_sha256, 'files': files}
            data['batches'][str(batch_index)] = record
            # 先登记受管名称，发布失败时清单也能定位全部受管文件。
            with self._transaction(self._item(folder_name), material=False) as tx:
                tx.write_json(manifest, data)
                for entry, (_, content) in zip(files, prepared):
                    target = self._path(stage / entry['name'])
                    tx.write(target, content)
                    entry['signature'] = list(file_signature(target))
                tx.write_json(manifest, data)
            return record

    def commit_upload_stage(self, folder_name, batch_id):
        with self._lock:
            stage, _, data = self._read_stage(folder_name, batch_id)
            if set(data['batches']) != {str(i) for i in range(data['meta']['batch_total'])}:
                raise ValueError('导入批次尚未收齐')
            entries = [entry for i in range(data['meta']['batch_total']) for entry in data['batches'][str(i)]['files']]
            paths = [self._managed_stage_file(stage, entry) for entry in entries]
            meta = data['meta']
            result = self._apply_prepared_uploads(self._item(folder_name), meta['module'],
                [(entry['filename'], b'') for entry in entries], mode=meta.get('mode', 'append'),
                target_file=meta.get('target_file'), before_file=meta.get('before_file'), color_name=meta.get('color_name'), staged_paths=paths)
            self.cleanup_upload_stage(folder_name, batch_id)
            return result

    def _managed_stage_file(self, stage, entry):
        name = validate_filename(entry['name'])
        path = self._path(stage / name)
        if not path.is_file() or list(file_signature(path)) != entry.get('signature'):
            raise ValueError('受管暂存文件身份改变：' + name)
        return path

    def cleanup_upload_stage(self, folder_name, batch_id):
        with self._lock:
            stage = self._stage_path(folder_name, batch_id)
            if not stage.exists():
                return
            stage, manifest, data = self._read_stage(folder_name, batch_id)
            manifest_signature = file_signature(manifest)
            entries = [entry for batch in data['batches'].values() for entry in batch['files']]
            names = {validate_filename(entry['name']) for entry in entries}
            if any(p.name not in names | {'manifest.json'} for p in stage.iterdir()):
                raise ValueError('暂存目录含非受管文件，保留现场')
            present = [entry for entry in entries if file_signature(stage / entry['name']) is not None]
            for entry in present:
                self._managed_stage_file(stage, entry)  # 删除前全量预检，避免清到一半才发现异常。
            for entry in present:
                self._managed_stage_file(stage, entry).unlink()
            self._path(manifest)
            if file_signature(manifest) != manifest_signature:
                raise ValueError('暂存所有权清单已改变，保留现场')
            manifest.unlink()
            stage.rmdir()

    def _cleanup_expired_stages(self):
        items = ([self.root] if self._single_item_mode else
                 [p for p in self.root.iterdir() if not system_file(p) and p.is_dir() and not p.is_symlink()])
        for item in items:
            if system_file(item) or not item.is_dir() or item.is_symlink():
                continue
            for stage in item.glob('.__upload_stage_*'):
                try:
                    self._path(stage, directory=True)
                    manifest = self._path(stage / 'manifest.json')
                    if time.time() - manifest.stat().st_mtime > 300:
                        self.cleanup_upload_stage(item.name, stage.name[len('.__upload_stage_'):])
                except (OSError, ValueError, KeyError, TypeError):
                    continue  # 无所有权或现场发生变化的目录一律保留。
