"""受控素材目录的离线整理操作；写操作有原件备份和逆序回滚。"""
import io
import json
import os
import re
import struct
import tempfile
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageOps

from toolbox.core.validation import validate_item_id
from toolbox.gui.data_layout import checked_path, atomic_json
from toolbox.materials.order_manifest import (ORDERED_MODULES, inspect_module_order, natural_key,
    renumber_ordered_files, system_file, validate_filename, write_order_manifest, _schema)
from toolbox.materials.precheck import (MaterialPrechecker, MaterialSettings, _FOLDERS, _RATIOS,
                                       save_reviewed_chart)
from toolbox.materials.naming import content_fingerprint
from toolbox.models import MODULE_ORDER, Task, ScanResult
from .catalog import search_catalog


IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.webp')
LONG_NAMES = ('长图.jpg', '长图.png', '长图.jpeg', '竖图.jpg')
CHART_NAMES = ('尺码表.png', '尺码表.jpg')
KEYWORDS = ('尺码', '尺寸', '号型', '身高', '体重', '胸围', '腰围', '臀围', '肩宽',
            '衣长', '袖长', '裙长', '裤长', '摆围', '均码')


def _header_orientation(image, path):
    # Pillow 的 PNG getexif() 在没有预读到 eXIf 时会调用 load()。按块头
    # seek 跳过 IDAT 像素流，兼容 eXIf 在 IDAT 之后，也不做完整性校验。
    if image.format == 'PNG' and 'exif' not in image.info:
        with path.open('rb') as stream:
            stream.seek(8)
            size = path.stat().st_size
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


def _blob(path, content):
    """同目录原子发布；调用方持有工作区锁并已完成路径检查。"""
    fd, name = tempfile.mkstemp(prefix='.organizer-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        checked_path(path.parent, path)
        os.replace(name, str(path))
    finally:
        if os.path.exists(name):
            os.unlink(name)


class _Transaction:
    def __init__(self, workspace, item):
        self.ws, self.item, self.undo = workspace, item, []

    def move(self, source, target):
        self.ws._path(source)
        self.ws._path(target)
        if target.exists():
            raise ValueError('目标已存在，未覆盖：' + target.name)
        source.rename(target)
        self.undo.append(lambda: target.rename(source))

    def snapshot(self, path):
        self.ws._path(path)
        content = path.read_bytes() if path.exists() else None
        def restore():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                _blob(path, content)
        self.undo.append(restore)

    def write(self, path, content):
        self.snapshot(path)
        _blob(path, content)

    def backup(self, path):
        target = self.ws._backup_target(self.item, path)
        self.move(path, target)
        return target

    def rollback(self):
        for undo in reversed(self.undo):
            undo()


class MaterialWorkspace:
    def __init__(self, material_root, *, settings=None):
        self.root = Path(material_root).expanduser().absolute()
        if '..' in self.root.parts:
            raise ValueError('素材根目录不能包含 ..')
        checked_path(self.root, self.root, directory=True)
        if not self.root.is_dir():
            raise ValueError('素材根目录不存在或不是普通目录')
        self.settings = MaterialSettings(**settings) if isinstance(settings, dict) else settings or MaterialSettings()
        self.prechecker = MaterialPrechecker(self.settings)
        self._image_info_cache = {}

    def _path(self, path, directory=False, recursive=False):
        path = Path(path)
        if not path.is_absolute():
            path = self.root / path
        if '..' in path.parts:
            raise ValueError('素材路径不能包含 ..，路径越界')
        return checked_path(self.root, path, directory=directory, recursive=recursive)

    def _item(self, folder_name):
        validate_filename(folder_name)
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
    def _transaction(self, item):
        tx = _Transaction(self, item)
        try:
            yield tx
        except BaseException:
            tx.rollback()
            raise

    def _backup_target(self, item, path):
        self._path(path)
        path.relative_to(item)
        originals = self._path(item / '.originals', directory=True)
        originals.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
        target = originals / '{}_{}_{}'.format(stamp, uuid.uuid4().hex[:8], path.name)
        return self._path(target)

    def backup_to_originals(self, item_dir, file_path):
        item = self._path(item_dir, directory=True, recursive=True)
        path = self._path(file_path)
        target = self._backup_target(item, path)
        path.rename(target)
        return target

    def _binding(self, item):
        match = re.fullmatch(r'([0-9]+)(?:_(.*))?', item.name)
        if match:
            try:
                validate_item_id(match[1], self.settings.min_item_id_digits)
                return match[1], match[2] or ''
            except ValueError:
                pass
        return '', item.name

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
        result = {'name': path.name, 'relpath': relative, 'bytes': stat.st_size,
                  'url': '/image?path=' + quote(path.relative_to(self.root).as_posix(), safe=''),
                  'width': None, 'height': None, 'format': '', 'ratio_ok': False, 'too_tall': False}
        try:
            key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ino)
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
                info = (width, height, kind)
                after = path.stat()
                if (after.st_size, after.st_mtime_ns, after.st_ino) == key[1:]:
                    if len(self._image_info_cache) >= 4096:
                        self._image_info_cache.pop(next(iter(self._image_info_cache)))
                    self._image_info_cache[key] = info
            width, height, kind = info
            result.update(width=width, height=height, format=kind, too_tall=height / width > 2,
                          recommended_module=self._recommend(width, height),
                          ratio_ok=module not in _RATIOS or abs(width / height - _RATIOS[module]) / _RATIOS[module] <= self.settings.ratio_tolerance)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            result['error'] = str(exc)
        return result

    def inspect_item(self, folder_name, catalog_entries=()):
        item = self._item(folder_name)
        item_id, note = self._binding(item)
        match = next((e for e in catalog_entries if e['item_id'] == item_id), None)
        colors = match.get('colors', []) if match else []
        # 草稿同样检查素材，临时合法 ID 只用于离线检查，不写入磁盘或任务库。
        checks = self.prechecker(Task(item_id or '9' * self.settings.min_item_id_digits, item, note))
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
                            value.update(inspect_module_order(folder))
                        else:
                            value['colors'] = colors
                            for info in value['files']:
                                info.update(color_name=Path(info['name']).stem,
                                            color_matches=Path(info['name']).stem in colors)
                elif module in ('long_image', 'size_chart'):
                    names = LONG_NAMES if module == 'long_image' else CHART_NAMES
                    value['files'] = [self._info(item, item / n, module) for n in names if (item / n).is_file()]
                    if module == 'size_chart':
                        value['review_status'] = 'ready' if check.status == 'ready' else '未审核' if value['files'] else '无截图'
                elif module == 'video':
                    value['files'] = [{'name': p.name, 'bytes': p.stat().st_size} for p in check.files]
            except (OSError, ValueError) as exc:
                value.update(status='invalid', reasons=[str(exc)])
            modules[module] = value
        loose = [self._info(item, p) for p in sorted(item.iterdir(), key=natural_key)
                 if p.is_file() and not system_file(p) and p.suffix.lower() in IMAGE_EXTENSIONS
                 and p.name not in LONG_NAMES + CHART_NAMES]
        pngs = [p for p in self._images(item) if p.suffix.lower() == '.png' and p.name != '尺码表.png']
        return {'folder_name': item.name, 'bound': bool(item_id), 'item_id': item_id, 'note': note,
                'catalog_match': match, 'candidates': search_catalog(catalog_entries, note, limit=3),
                'modules': modules, 'loose_files': loose, 'loose_count': len(loose), 'png_count': len(pngs),
                'untracked_count': sum(len(v['untracked_files']) for v in modules.values())}

    def list_items(self, catalog_entries=()):
        items = []
        for folder in sorted(self.root.iterdir(), key=natural_key):
            if system_file(folder):
                continue
            if not folder.is_dir() and not folder.is_symlink():
                continue
            try:
                items.append(self.inspect_item(folder.name, catalog_entries))
            except (OSError, ValueError) as exc:
                items.append({'folder_name': folder.name, 'bound': False, 'item_id': '', 'note': '',
                              'error': str(exc), 'modules': {m: {'status': 'invalid', 'reasons': [str(exc)]} for m in MODULE_ORDER},
                              'candidates': [], 'loose_count': 0, 'png_count': 0, 'untracked_count': 0})
        return items

    def scan_bound_tasks(self):
        scan, groups = ScanResult(), {}
        for row in self.list_items():
            if row.get('error'):
                scan.errors.append(row['error'])
            elif row['bound']:
                groups.setdefault(row['item_id'], []).append(Task(row['item_id'], self.root / row['folder_name'], row['note']))
            else:
                scan.unrecognized.append(row['folder_name'])
        for item_id, tasks in groups.items():
            if len(tasks) != 1:
                scan.errors.append('重复宝贝ID {}，相关目录均未导入'.format(item_id))
            else:
                scan.tasks.extend(tasks)
        return scan

    def bind_item_id(self, folder_name, item_id, note=None):
        item = self._item(folder_name)
        validate_item_id(item_id, self.settings.min_item_id_digits)
        old_id, old_note = self._binding(item)
        if note is None:
            note = old_note if old_id else item.name
        if not isinstance(note, str):
            raise ValueError('备注必须是文字')
        note = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', '_', note).replace('..', '_').strip(' .')
        target = self._path(self.root / (item_id + ('_' + note if note else '')), directory=True)
        for folder in self.root.iterdir():
            if folder != item and folder.is_dir() and self._binding(folder)[0] == item_id:
                raise ValueError('宝贝ID 已绑定其他目录，不能重复绑定')
        if target != item:
            if target.exists():
                raise ValueError('绑定目标目录已存在')
            item.rename(target)
        return self.inspect_item(target.name)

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
    def _jpeg(path):
        with Image.open(path) as source:
            source.load()
            image = ImageOps.exif_transpose(source)
            if image.mode in ('RGBA', 'LA') or 'transparency' in image.info:
                rgba = image.convert('RGBA')
                rgb = Image.new('RGB', image.size, (255, 255, 255))
                rgb.paste(rgba, mask=rgba.getchannel('A'))
            else:
                rgb = image.convert('RGB')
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
        tx.snapshot(path)
        data = {'schema_version': 1, 'ordered_files': [mapping.get(n, n) for n in ordered] + list(append),
                'disabled_files': [mapping.get(n, n) for n in disabled]}
        _schema(data)
        # 保留原有 untracked 告警；转换与归档不能擅自确认用户尚未选择的新图。
        atomic_json(path, data)

    def convert_pngs(self, folder_name, files=None):
        item = self._item(folder_name)
        sources = [self._source(item, n) for n in files] if files is not None else [p for p in self._images(item) if p.suffix.lower() == '.png' and p.name != '尺码表.png']
        if len(set(sources)) != len(sources) or any(p.suffix.lower() != '.png' for p in sources):
            raise ValueError('请选择不重复的 PNG 文件')
        plans, used, rewrites = [], {}, {}
        for source in sources:
            if source.parent != item and (source.parent / '.order.json').exists():
                state = inspect_module_order(source.parent)
                if state['warnings'] and not state['untracked_files']:
                    raise ValueError('请先修复排序文件：' + '；'.join(state['warnings']))
            names = used.setdefault(source.parent, {p.name.casefold() for p in source.parent.iterdir()})
            target = self._unique(source.with_suffix('.jpg'), names)
            plans.append((source, target, self._jpeg(source)))
            rewrites.setdefault(source.parent, {})[source.name] = target.name
        with self._transaction(item) as tx:
            for source, target, content in plans:
                tx.backup(source)
                tx.write(target, content)
            for folder, mapping in rewrites.items():
                self._rewrite_order(tx, folder, mapping)
        return self.inspect_item(item.name)

    def route_loose_files(self, folder_name, assignments=None):
        item = self._item(folder_name)
        if assignments is None:
            assignments = [{'file': v['name'], 'target_module': v['recommended_module']}
                           for v in self.inspect_item(folder_name)['loose_files'] if 'recommended_module' in v]
        plans, seen, appends = [], set(), {}
        loose = {v['name'] for v in self.inspect_item(folder_name)['loose_files']}
        for assignment in assignments:
            name, module = assignment['file'], assignment['target_module']
            if name not in loose or name in seen:
                raise ValueError('只能归档不重复的款根散落图')
            seen.add(name)
            source = self._source(item, name)
            with Image.open(source) as image:
                image.load()
                if image.format not in ('JPEG', 'PNG'):
                    raise ValueError('归档只支持真实 JPG/PNG，请先转换不支持的图片格式')
            if module == 'long_image':
                if any((item / n).exists() for n in LONG_NAMES):
                    raise ValueError('已有长图，请人工确认，未覆盖')
                target = item / ('长图' + source.suffix.lower())
            elif module in ORDERED_MODULES:
                folder = self._module_folder(item, module)
                target_name = assignment.get('target_name') or source.name
                validate_filename(target_name)
                if Path(target_name).suffix.lower() != source.suffix.lower():
                    raise ValueError('归档不能通过修改扩展名转换图片格式，请先转换 PNG')
                target = folder / target_name
                appends.setdefault(folder, []).append(target_name)
            else:
                raise ValueError('不支持的归档模块')
            self._path(target)
            if target.exists() or any(str(t).casefold() == str(target).casefold() for _, t in plans):
                raise ValueError('归档目标已存在或重复，未覆盖')
            plans.append((source, target))
        with self._transaction(item) as tx:
            for source, target in plans:
                self._path(target.parent, directory=True).mkdir(exist_ok=True)
                tx.move(source, target)
            for folder, names in appends.items():
                self._rewrite_order(tx, folder, append=names)
        return self.inspect_item(item.name)

    def save_order(self, folder_name, module, ordered_files, disabled_files=()):
        item = self._item(folder_name)
        if module not in ORDERED_MODULES:
            raise ValueError('该模块不支持排序')
        write_order_manifest(self._module_folder(item, module), ordered_files, disabled_files)
        return self.inspect_item(item.name)

    def renumber_files(self, folder_name, module):
        item = self._item(folder_name)
        if module not in ORDERED_MODULES:
            raise ValueError('该模块不支持排序')
        renumber_ordered_files(self._module_folder(item, module))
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

    def apply_sku_mapping(self, folder_name, mappings):
        item = self._item(folder_name)
        folder = self._module_folder(item, 'sku_images')
        plans, seen, sources = [], set(), set()
        for mapping in mappings:
            color = self._color_name(mapping['color_name'])
            source = self._source(item, mapping['source_relpath'])
            if source.parent not in (item, folder) or source.name in LONG_NAMES + CHART_NAMES:
                raise ValueError('SKU 来源只允许 SKU图 或散落图')
            if color.casefold() in seen or source in sources:
                raise ValueError('本次映射存在重复颜色或重复源文件')
            seen.add(color.casefold())
            sources.add(source)
            target = self._path(folder / (color + '.jpg'))
            with Image.open(source) as image:
                image.load()
                kind = image.format
            if kind not in ('PNG', 'JPEG'):
                raise ValueError('SKU 来源只支持真实 JPG/PNG')
            content = source.read_bytes() if kind == 'JPEG' else self._jpeg(source)
            plans.append((source, target, content))
        self._path(folder, directory=True).mkdir(exist_ok=True)
        with self._transaction(item) as tx:
            # 先读取全部源、再备份全部受影响文件，支持 A/B 互换且不自覆盖。
            affected = set(sources) | {target for _, target, _ in plans if target.exists()}
            affected.update(p for p in folder.iterdir() if not system_file(p)
                            and p.suffix.lower() in IMAGE_EXTENSIONS and p.stem.casefold() in seen)
            for path in sorted(affected):
                tx.backup(path)
            for _, target, content in plans:
                tx.write(target, content)
        return self.inspect_item(item.name)

    def scan_size_chart_candidates(self, folder_name, *, ocr_runner=None):
        item = self._item(folder_name)
        if ocr_runner is None:
            from sizechart.ocr_engine import run_ocr
            ocr_runner = run_ocr
        detail = self._module_folder(item, 'detail')
        paths = [p for p in self._images(item) if p.parent == detail or (p.parent == item and p.name not in LONG_NAMES + CHART_NAMES)]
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

    def extract_size_chart(self, folder_name, source_relpath, *, crop_box=None):
        item = self._item(folder_name)
        source = self._source(item, source_relpath)
        from sizechart.image_crop import corrected_image, validate_processing
        image = corrected_image(source)
        if crop_box is not None:
            box = validate_processing({'version': 1, 'crop_box': crop_box, 'weight_jin_to_kg': False}, image.size)['crop_box']
            image = image.crop(box)
        output = io.BytesIO()
        image.save(output, format='PNG')
        with self._transaction(item) as tx:
            for name in CHART_NAMES + ('尺码表.json',):
                path = self._path(item / name)
                if path.exists():
                    tx.backup(path)
            tx.write(item / '尺码表.png', output.getvalue())
        return self.inspect_item(item.name)

    def recognize_size_chart(self, folder_name, *, parser=None, crop_box=None, weight_jin_to_kg=False):
        item = self._item(folder_name)
        screenshot = self._chart(item)
        from toolbox.gui.recognition import recognize_chart
        from sizechart.parse_chart import parse_image
        fingerprint = content_fingerprint(screenshot)
        review = self._path(item / '尺码表.json')
        identity = content_fingerprint(review) if review.exists() else None
        result = recognize_chart(screenshot, parser or parse_image, crop_box=crop_box,
                                 weight_jin_to_kg=weight_jin_to_kg, temporary_dir=item)
        if content_fingerprint(screenshot) != fingerprint:
            raise ValueError('识别期间尺码截图发生变化，请重新识别')
        chart = result.pop('chart')
        result.update(headers=list(chart.headers), rows=[list(r) for r in chart.rows],
                      suspects=[list(pair) for pair in sorted(chart.suspects)], screenshot_sha256=fingerprint,
                      review_identity={'sha256': identity})
        return result

    def _chart(self, item):
        files = [item / n for n in CHART_NAMES if (item / n).exists()]
        if len(files) != 1:
            raise ValueError('请保留唯一尺码表.png 或 尺码表.jpg 截图')
        return self._path(files[0])

    def save_size_chart_review(self, folder_name, headers, rows, *, screenshot_sha256,
                               review_identity, processing=None, confirmed=False):
        if confirmed is not True:
            raise ValueError('必须人工确认核对通过才能保存审核')
        item = self._item(folder_name)
        screenshot = self._chart(item)
        review = self._path(item / '尺码表.json')
        actual = {'sha256': content_fingerprint(review) if review.exists() else None}
        if not screenshot_sha256 or content_fingerprint(screenshot) != screenshot_sha256 or actual != review_identity:
            raise ValueError('截图或审核身份已变化，请重新识别并人工审核')
        # 复用所有审核强校验；先备份旧审核，错误时恢复，不放宽格值或截图校验。
        temporary = self._path(item / '尺码表.json.tmp')
        with self._transaction(item) as tx:
            if review.exists():
                tx.backup(review)
            if temporary.exists():
                tx.backup(temporary)
            tx.snapshot(temporary)
            tx.snapshot(review)
            save_reviewed_chart(screenshot, headers, rows, processing=processing)
            if content_fingerprint(screenshot) != screenshot_sha256:
                raise ValueError('保存期间截图变化，请重新审核')
        return self.inspect_item(item.name)
