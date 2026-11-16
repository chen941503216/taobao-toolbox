"""当前空间的离线商品索引；导入表格和历史留底均不访问网络。"""
import csv
import io
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from toolbox.core.validation import DEFAULT_MIN_ITEM_ID_DIGITS, validate_item_id, validate_min_item_id_digits
from toolbox.gui.data_layout import checked_path, atomic_json
from toolbox.materials.scan import _rows
from toolbox.report.baseline import _baseline_data


HEADERS = {
    'item_id': ('宝贝id', '商品id', 'num_iid', 'item_id', '淘宝商品id', '宝贝数字id'),
    'title': ('宝贝标题', '商品标题', '标题', '宝贝名称', '商品名称', 'title'),
    'outer_id': ('商家编码', '商品编码', '外部编码', '货号', '款号', 'outer_id'),
    'colors': ('颜色', '颜色分类', '主要颜色', 'sku颜色', 'colors', '销售属性', '销售属性名称', '销售属性值',
               'sku属性', 'sku规格', '规格名称', '规格', '宝贝规格'),
    'main_image_url': ('主图', '首图', '主图链接', 'pic_url'),
}

_COLOR_PROP_KEYS = frozenset({
    '主要颜色', '颜色分类', '颜色', '色号', '花色', '配色', '款式颜色', '颜色规格', '款式', '款式分类', '套装', '规格', '属性',
})
_NON_COLOR_PROP_KEYS = frozenset({
    '尺码', '尺寸', '大小', '身高', '参考身高', '适合身高', '号型', '鞋码', '码数', '规格尺码', '净含量',
    '容量', '重量', '度数', '套餐', '版本', '适用年龄', '腰围', '裤长',
})
_SIZE_PIDS = frozenset({'20509', '20518', '20549', '122216343'})


def public_image_url(value):
    if not isinstance(value, str):
        return ''
    if value.startswith('//'):
        value = 'https:' + value
    try:
        parts = urlsplit(value)
        if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password:
            return ''
        if any(ord(c) < 33 for c in value) or any(c in value for c in '<>"\\'):
            return ''
        return urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))
    except ValueError:
        return ''


def split_colors(value):
    result = []
    if isinstance(value, list):
        for part in value:
            if not isinstance(part, str):
                continue
            name = part.strip()
            match = re.match(r'^(\d+):(\d+):(.*)$', name)
            if match:
                name = match.group(3).strip()
            if name and name not in result:
                result.append(name)
        return result
    text = str(value or '')
    if not text.strip():
        return []
    if re.search(r'[:：]', text):
        segments = [seg.strip() for seg in re.split(r'[;；|\n\r]+', text) if seg.strip()]
        numeric_pids = set()
        for seg in segments:
            match = re.match(r'^(\d+):(\d+):(.*)$', seg)
            if match:
                numeric_pids.add(match.group(1))
        has_color_pid = '1627207' in numeric_pids
        for seg in segments:
            match = re.match(r'^(\d+):(\d+):(.*)$', seg)
            if match:
                pid, val = match.group(1), match.group(3).strip()
                if has_color_pid and pid != '1627207':
                    continue
                if not has_color_pid and pid in _SIZE_PIDS:
                    continue
                name = val
            else:
                prop_match = re.match(r'^([^:：]{1,12})[:：](.+)$', seg)
                if prop_match:
                    key, val = prop_match.group(1).strip(), prop_match.group(2).strip()
                    if key in _NON_COLOR_PROP_KEYS:
                        continue
                    name = val if key in _COLOR_PROP_KEYS else seg
                else:
                    name = seg
            if name and name not in result:
                result.append(name)
        return result
    for part in re.split(r'[;；,、|\n\r]+', text):
        name = part.strip()
        if name and name not in result:
            result.append(name)
    return result


def _entries_from_rows(rows, min_item_id_digits):
    validate_min_item_id_digits(min_item_id_digits)
    rows = iter(rows)
    header = next(rows, ())
    seen_headers = set()
    field_columns = {}
    for i, value in enumerate(header):
        key = str(value or '').strip().casefold()
        for field, names in HEADERS.items():
            if key in names:
                if (field, key) in seen_headers or (field == 'item_id' and field in field_columns):
                    raise ValueError('商品表存在重复的 {} 列'.format(field))
                seen_headers.add((field, key))
                field_columns.setdefault(field, []).append((names.index(key), i))
    if 'item_id' not in field_columns:
        raise ValueError('商品表缺少宝贝ID / 商品ID 列')
    positions = {field: [idx for _, idx in sorted(cols)] for field, cols in field_columns.items()}
    by_id, warnings = {}, []
    now = datetime.now(timezone.utc).isoformat()
    for number, row in enumerate(rows, 2):
        if not any(v is not None and str(v).strip() for v in row):
            continue
        data = {}
        for field, indices in positions.items():
            chosen = None
            for idx in indices:
                if idx < len(row):
                    candidate = row[idx]
                    if candidate is not None and str(candidate).strip():
                        chosen = candidate
                        break
            data[field] = chosen
        item_id = data.get('item_id')
        try:
            if isinstance(item_id, (int, float)) and not isinstance(item_id, bool):
                if (not math.isfinite(item_id) or int(item_id) != item_id or len(str(int(item_id))) > 15):
                    raise ValueError('数字型宝贝ID 超过 Excel 15 位精度或不是整数，请以文本重新导入')
                item_id = str(int(item_id))
            validate_item_id(item_id, min_item_id_digits)
        except ValueError as exc:
            warnings.append('第 {} 行：{}'.format(number, exc))
            continue
        entry = by_id.get(item_id)
        if entry is None:
            entry = {'item_id': item_id, 'title': '', 'outer_id': '',
                     'colors': [], 'main_image_url': '', 'updated_at': now}
            by_id[item_id] = entry
        title = str(data.get('title') or '')
        if not entry['title'] and title.strip():
            entry['title'] = title
        outer_id = str(data.get('outer_id') or '')
        if not entry['outer_id'] and outer_id.strip():
            entry['outer_id'] = outer_id
        image_url = public_image_url(data.get('main_image_url'))
        if not entry['main_image_url'] and image_url:
            entry['main_image_url'] = image_url
        for color in split_colors(data.get('colors')):
            if color not in entry['colors']:
                entry['colors'].append(color)
    return {'entries': merge_entries([], list(by_id.values())), 'warnings': warnings}


def import_catalog_table(path, *, min_item_id_digits=DEFAULT_MIN_ITEM_ID_DIGITS):
    path = Path(path).expanduser().absolute()
    checked_path(path.parent, path)
    return _entries_from_rows(_rows(path), min_item_id_digits)


def import_catalog_bytes(filename, content, *, min_item_id_digits=DEFAULT_MIN_ITEM_ID_DIGITS):
    """Web 上传在内存解析，不接受浏览器传入本机任意路径。"""
    suffix = Path(filename).suffix.lower()
    if suffix == '.csv':
        try:
            value = content.decode('utf-8-sig')
        except UnicodeDecodeError:
            value = content.decode('gb18030')
        return _entries_from_rows(csv.reader(io.StringIO(value, newline='')), min_item_id_digits)
    if suffix != '.xlsx':
        raise ValueError('商品表只支持 CSV/XLSX')
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
    try:
        return _entries_from_rows(book.active.iter_rows(values_only=True), min_item_id_digits)
    finally:
        book.close()


def merge_entries(existing, incoming):
    merged = {v['item_id']: dict(v) for v in existing}
    for entry in incoming:
        if not isinstance(entry, dict) or 'item_id' not in entry:
            raise ValueError('商品索引条目缺少宝贝ID')
        # 导入入口已应用可配置的最少位数；缓存仅复查 ID 语法，不另造位数规则。
        item_id = validate_item_id(entry['item_id'], min_item_id_digits=1)
        value = merged.setdefault(item_id, {'item_id': item_id, 'title': '', 'outer_id': '',
                                            'colors': [], 'main_image_url': '', 'updated_at': ''})
        for key in ('title', 'outer_id', 'main_image_url', 'updated_at'):
            if entry.get(key):
                if not isinstance(entry[key], str):
                    raise ValueError('商品索引 {} 必须是文本'.format(key))
                value[key] = entry[key]
        colors = split_colors(entry.get('colors', []))
        if colors:
            value['colors'] = colors
        value['main_image_url'] = public_image_url(value.get('main_image_url'))
    return list(merged.values())


def load_catalog(space_path):
    space = Path(space_path).absolute()
    path = checked_path(space, space / 'catalog_cache.json')
    if not path.exists():
        return []
    value = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(value, dict) or type(value.get('schema_version')) is not int
            or value['schema_version'] != 1 or not isinstance(value.get('entries'), list)):
        raise ValueError('商品索引缓存格式不合格')
    return merge_entries([], value['entries'])


def save_catalog(space_path, entries):
    space = Path(space_path).absolute()
    path = checked_path(space, space / 'catalog_cache.json')
    atomic_json(path, {'schema_version': 1, 'entries': merge_entries([], entries)})
    return path


def update_catalog(space_path, incoming):
    entries = merge_entries(load_catalog(space_path), incoming)
    save_catalog(space_path, entries)
    return entries


def sync_catalog_from_space(space_path, store=None):
    space = Path(space_path).absolute()
    checked_path(space, space, directory=True)
    entries, warnings = [], []
    runs = checked_path(space, space / 'runs', directory=True)
    paths = []
    if runs.exists():
        for run in sorted(runs.iterdir()):
            checked_path(space, run, directory=run.is_dir())
            if not run.is_dir():
                continue
            base = checked_path(space, run / 'baselines', directory=True)
            if base.exists():
                # 同时兼容扁平旧留底与当前 baselines/<item_id>/<module>-N.json。
                for path in base.rglob('*'):
                    checked_path(space, path, directory=path.is_dir())
                    if path.is_file() and path.suffix == '.json':
                        paths.append(path)
    for path in sorted(paths, key=lambda p: (p.stat().st_mtime_ns, str(p))):
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
            item_id = validate_item_id(value.get('item_id'))
            data = value.get('data', value)
            if not isinstance(data, dict):
                continue
            colors = data.get('colors', [])
            sku = data.get('sku_images', {})
            if isinstance(sku, dict):
                colors = sku.get('colors', colors) or list(sku)
            elif isinstance(sku, list):
                colors = [v.get('color', v.get('color_name', '')) for v in sku if isinstance(v, dict)]
            if value.get('module') == 'sku_images' and not colors:
                colors = [v.get('color', '') for v in data.get('images', []) if isinstance(v, dict)]
            urls = data.get('sources', data.get('urls', data.get('image_urls', [])))
            image = data.get('main_image_url', urls[0] if isinstance(urls, list) and urls else '')
            if value.get('module') not in (None, 'images_34', 'images_11'):
                image = ''
            entries.append({'item_id': item_id, 'title': data.get('title', value.get('title', '')),
                            'colors': split_colors(colors), 'main_image_url': public_image_url(image),
                            'updated_at': value.get('captured_at', datetime.now(timezone.utc).isoformat())})
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            warnings.append('{}：{}'.format(path.name, _baseline_data(str(exc))))
    if store is not None:
        known_titles = {v['item_id'] for v in load_catalog(space) + entries if v.get('title')}
        entries.extend({'item_id': t.item_id, 'title': t.note}
                       for t in store.list_tasks() if t.note and t.item_id not in known_titles)
    result = update_catalog(space, entries)
    return {'entries': result, 'imported': len({v['item_id'] for v in entries}), 'warnings': warnings}


def search_catalog(entries, query, limit=20):
    query = str(query).casefold().strip()
    cleaned = re.sub(r'20\d{6}|20\d{2}[-_.]\d{1,2}[-_.]\d{1,2}|新图|升级|更新|素材', ' ', query)
    words = [w for w in re.split(r'[\s_\-]+', cleaned) if w]
    scored = []
    for i, entry in enumerate(entries):
        item_id, outer, title = (str(entry.get(k, '')).casefold() for k in ('item_id', 'outer_id', 'title'))
        score = 2000 if query and query in (item_id, outer) else 0
        for word in words:
            if word in (item_id, outer):
                score += 1000
            elif any(v and v.startswith(word) for v in (item_id, outer)):
                score += 300
            elif word in outer or word in title:
                score += 100
            else:
                overlap = len(set(word) & set(title))
                if overlap >= 2:
                    score += overlap
        if score:
            scored.append((score, -i, entry))
    return [v for _, _, v in sorted(scored, key=lambda row: row[:2], reverse=True)[:limit]]
