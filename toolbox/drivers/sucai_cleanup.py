"""按预检、任务状态、线上引用、共享资源、槽位与保留期盘点图片。人工删除后才能追加核销。"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
from pathlib import Path
import re

from toolbox.core.lock import SingleInstanceLock
from toolbox.core.paths import default_lock_path
from toolbox.core.validation import validate_min_item_id_digits
from toolbox.engine.driver import DriverError
from toolbox.gui.data_layout import checked_path
from toolbox.materials import precheck_task
from .canary import check_shop
from .image_search import QueryEvidence
from .image_adapter import (
    IMAGE_CARDS,
    IMAGE_PREPARATION_MODULES,
    append_ledger,
    image_file_key,
    load_ledger_history,
    own_data_path,
)
from .page_ops import FOLDER_NAME
from .preupload_adapter import _SucaiUploader


_HEX64_RE = re.compile(r'^[0-9a-f]{64}$', re.I)
_RUN_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,100}$')
_FILE_KEY_TEXT_RE = re.compile(r'O1CN[A-Za-z0-9_!\-]+\.(?:jpe?g|png|webp)', re.I)
_FULL_REPLACE_MODULES = frozenset(('images_34', 'images_11', 'long_image', 'detail'))


_BATCH_MODULES = {
    'm34': 'images_34',
    'm11': 'images_11',
    'long': 'long_image',
    'detail': 'detail',
    'sku': 'sku_images',
}
_FILE8_MODULES = {
    'm34': 'images_34',
    'm11': 'images_11',
    'lg': 'long_image',
    'dt': 'detail',
    'sku': 'sku_images',
}
_BATCH_NAME_RE = re.compile(
    r'([0-9]+)_([0-9a-f]{6})_(m34|m11|long|sku|detail)_([0-9]{2,3})\.(jpg|jpeg|png)',
    re.I | re.ASCII,
)
_FILE8_NAME_RE = re.compile(
    r'([0-9]+)_(m34|m11|lg|dt|sku)_([0-9]{2})_([0-9a-f]{8})\.(jpg|jpeg|png)',
    re.I | re.ASCII,
)


def _parse_toolbox_name(name):
    match = _BATCH_NAME_RE.fullmatch(name)
    if match:
        item_id, digest, kind, index = match[1], match[2].lower(), match[3].lower(), match[4]
        return {
            'format': 'batch6',
            'item_id': item_id,
            'module': _BATCH_MODULES[kind],
            'kind': kind,
            'digest': digest,
            'index': index,
            'search_prefix': f'{item_id}_{digest}_{kind}_',
        }
    match = _FILE8_NAME_RE.fullmatch(name)
    if match:
        item_id, kind, index, digest = match[1], match[2].lower(), match[3], match[4].lower()
        return {
            'format': 'file8',
            'item_id': item_id,
            'module': _FILE8_MODULES[kind],
            'kind': kind,
            'digest': digest,
            'index': index,
            'search_prefix': f'{item_id}_{kind}_',
        }
    return None


def _groups(names):
    groups = defaultdict(list)
    for name in names:
        parsed = _parse_toolbox_name(name)
        prefix = parsed['search_prefix'] if parsed else '_'.join(name.split('_')[:2]) + '_'
        groups[prefix].append(name)
    return dict(groups)


def _recent(stamp, cutoff):
    try:
        uploaded = datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).astimezone()
    except (ValueError, OverflowError, OSError):
        return True
    return uploaded >= cutoff


def _collect_baseline_keys(value, out):
    if isinstance(value, dict):
        for v in value.values():
            _collect_baseline_keys(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _collect_baseline_keys(v, out)
    elif isinstance(value, str):
        key = image_file_key(value)
        if key:
            out.add(key)
        for found in _FILE_KEY_TEXT_RE.findall(value):
            k = image_file_key(found)
            if k:
                out.add(k)


def _safe_regular_json(path, root=None):
    cur = path
    while True:
        if cur.is_symlink():
            return None
        if root is not None:
            if cur == root:
                break
            if cur.parent == cur:
                break
            cur = cur.parent
        else:
            if path.parent.is_symlink() or path.parent.parent.is_symlink():
                return None
            break
    if not path.is_file() or path.stat().st_nlink > 1:
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _iter_safe_subdirs(root_dir, *, max_depth=32):
    if max_depth <= 0 or not root_dir.is_dir() or root_dir.is_symlink():
        return
    skip_dirs = {'browser_profile', 'baselines', 'proofs', 'shots', 'staging'}
    visited = set()
    queue = [(root_dir, 0)]
    while queue:
        current, depth = queue.pop(0)
        try:
            st = current.stat()
        except OSError:
            continue
        ident = (st.st_dev, st.st_ino)
        if ident in visited:
            continue
        visited.add(ident)
        yield current
        if depth >= max_depth:
            continue
        try:
            entries = sorted(current.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if name.startswith('.') or name.lower() in skip_dirs:
                continue
            if entry.is_symlink() or not entry.is_dir():
                continue
            queue.append((entry, depth + 1))


def _candidate_run_dirs(store, run_dir=None):
    shop_dir = Path(store.path).expanduser().absolute().parent
    candidates = []
    if run_dir is not None:
        rd = Path(run_dir).expanduser().absolute()
        own_data_path(rd)
        if rd.is_symlink():
            raise DriverError('unsafe_ledger_path', '运行目录不能是符号链接：' + str(rd))
        if len(shop_dir.parts) >= 3 and shop_dir.parent.name.lower() == 'shops' and shop_dir.parent.parent.name.lower() == 'real':
            checked_path(shop_dir, rd, directory=True)
        candidates.extend(_iter_safe_subdirs(rd))
        if rd != shop_dir and rd.name.lower() == 'real':
            candidates.extend(_iter_safe_subdirs(rd.parent))
    candidates.append(shop_dir / 'runs')
    candidates.extend(_iter_safe_subdirs(shop_dir))
    dirs = []
    seen = set()
    for base in candidates:
        if base in seen or base.is_symlink() or not base.is_dir():
            continue
        seen.add(base)
        dirs.append(base)
    return dirs


def _run_driver(conn, run_id):
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        return None
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone() is None:
        return None
    row = conn.execute("SELECT fields FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        return None
    try:
        fields = json.loads(row['fields'] or '{}')
    except ValueError:
        return 'invalid'
    if not isinstance(fields, dict):
        return 'invalid'
    return fields.get('driver') or 'unknown'


def _valid_sku_images_snapshot(images):
    if isinstance(images, list):
        entries = images
    elif isinstance(images, dict):
        entries = list(images.values())
    else:
        return None
    if not entries:
        return None
    keys = set()
    for entry in entries:
        if isinstance(entry, dict):
            raw_key, raw_url = entry.get('key'), entry.get('url')
            if raw_key in (None, '') and raw_url in (None, ''):
                continue
            fk = image_file_key(raw_key) if raw_key not in (None, '') else image_file_key(raw_url)
            if not fk or (raw_url not in (None, '') and image_file_key(raw_url) != fk):
                return None
            keys.add(fk)
        elif isinstance(entry, str):
            if not entry:
                continue
            fk = image_file_key(entry)
            if not fk:
                return None
            keys.add(fk)
        elif entry is not None:
            return None
    return keys if keys else None


def _load_sku_readback_keys(store, item_id, source_run_id, *, run_dir=None):
    if not isinstance(source_run_id, str) or not _RUN_ID_RE.fullmatch(source_run_id):
        return None
    for runs_dir in _candidate_run_dirs(store, run_dir):
        for base in (runs_dir / source_run_id, runs_dir / 'real' / source_run_id):
            if base.is_symlink():
                continue
            after_path = base / 'proofs' / item_id / 'after.json'
            payload = _safe_regular_json(after_path, root=runs_dir)
            if not isinstance(payload, dict) or payload.get('simulated'):
                continue
            if payload.get('stage') != 'readback' or payload.get('item_id') != item_id or payload.get('warnings'):
                continue
            modules = payload.get('modules')
            sku = modules.get('sku_images') if isinstance(modules, dict) else None
            images = sku.get('images') if isinstance(sku, dict) else None
            keys = _valid_sku_images_snapshot(images)
            if keys:
                return keys
    return None


def _load_baseline_keys_by_module(store, *, run_dir=None):
    keys_by_module = defaultdict(set)
    seen_baselines = set()
    for runs_dir in _candidate_run_dirs(store, run_dir):
        for base_dir in (runs_dir / 'baselines', runs_dir / 'real' / 'baselines'):
            if base_dir in seen_baselines or base_dir.is_symlink() or not base_dir.is_dir():
                continue
            seen_baselines.add(base_dir)
            for path in base_dir.glob('*/*.json'):
                payload = _safe_regular_json(path, root=runs_dir)
                item_id = path.parent.name
                module = path.stem.split('-', 1)[0]
                if isinstance(payload, dict) and 'data' in payload:
                    _collect_baseline_keys(payload['data'], keys_by_module[(item_id, module)])
    return keys_by_module


def _authoritative_sku_readback_keys(store, item_id, row, *, run_dir=None):
    if row.get('action') == 'resolve':
        return None
    run_id = row.get('source_run_id')
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        return None
    conn = store.connection
    src_driver = _run_driver(conn, run_id)
    if src_driver is not None and src_driver != 'real':
        return None
    has_run_modules = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_modules'"
    ).fetchone() is not None
    if has_run_modules:
        rows = conn.execute(
            "SELECT run_id, status, fields FROM run_modules WHERE item_id=? AND module='sku_images' ORDER BY rowid DESC",
            (item_id,),
        ).fetchall()
        active_rows = [r for r in rows if r['status'] in ('done', 'unknown', 'attention')]
        if active_rows:
            found_source = False
            for r in active_rows:
                try:
                    r_fields = json.loads(r['fields'] or '{}')
                except ValueError:
                    return None
                if not isinstance(r_fields, dict):
                    return None
                eff_run_id = r_fields.get('source_run_id') or r['run_id']
                if r['status'] != 'done' or r_fields.get('action') == 'resolve' or eff_run_id != run_id:
                    return None
                if r['run_id'] == run_id:
                    found_source = True
                    break
            if not found_source:
                return None
    has_res = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='submission_resolutions'"
    ).fetchone() is not None
    has_runs = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'"
    ).fetchone() is not None
    if has_res and has_runs:
        later_saved = conn.execute(
            "SELECT sr.run_id, r.rowid AS run_rowid FROM submission_resolutions sr "
            "LEFT JOIN runs r ON r.run_id = sr.run_id "
            "WHERE sr.item_id=? AND sr.outcome='saved' AND sr.run_id != ?",
            (item_id, run_id),
        ).fetchall()
        if later_saved:
            src_run = conn.execute("SELECT rowid FROM runs WHERE run_id=?", (run_id,)).fetchone()
            remaining = []
            for sr in later_saved:
                if has_run_modules:
                    rm = conn.execute(
                        "SELECT status, fields FROM run_modules WHERE run_id=? AND item_id=? AND module='sku_images'",
                        (sr['run_id'], item_id),
                    ).fetchone()
                    if rm is not None and rm['status'] == 'done':
                        try:
                            rm_fields = json.loads(rm['fields'] or '{}')
                        except ValueError:
                            rm_fields = {}
                        if (isinstance(rm_fields, dict) and rm_fields.get('action') != 'resolve'
                                and rm_fields.get('source_run_id') == run_id):
                            continue
                remaining.append(sr)
            if remaining and (src_run is None or any(
                r['run_rowid'] is None or r['run_rowid'] >= src_run['run_rowid'] for r in remaining
            )):
                return None
    return _load_sku_readback_keys(store, item_id, run_id, run_dir=run_dir)


def _record_assets(copies):
    keys, fids = set(), set()
    for rec in copies:
        fk = image_file_key(rec.get('url'))
        if fk:
            keys.add(fk)
        fid = rec.get('fileId')
        if fid is not None and str(fid) != '':
            fids.add(str(fid))
    return keys, fids


def plan_sucai_cleanup(store, ledger_path, *, keep_days=7, now_dt=None, min_item_id_digits=9, run_dir=None):
    path = own_data_path(ledger_path)
    _candidate_run_dirs(store, run_dir)
    validate_min_item_id_digits(min_item_id_digits)
    if type(keep_days) is not int or keep_days < 0:
        raise ValueError('保留天数必须为非负整数')
    cutoff = (now_dt or datetime.now()).astimezone() - timedelta(days=keep_days)
    current_names, ready_modules = set(), {}
    protected = set(store.unresolved_submissions())
    protected.update(row['item_id'] for row in store.list_modules()
                     if row['status'] in ('pending', 'running', 'attention'))
    for task in store.list_tasks(include_archived=True):
        checks = precheck_task(task, {'min_item_id_digits': min_item_id_digits})
        if not task.material_dir.is_dir() or any(v.status == 'invalid' for v in checks.values()):
            protected.add(task.item_id)
        for module, check in checks.items():
            if check.status != 'ready':
                continue
            ready_modules[(task.item_id, module)] = str(check.fingerprint or '').lower()
            for name in check.payload.get('names', []):
                current_names.add(name.lower())
            if (module in IMAGE_PREPARATION_MODULES and check.files
                    and isinstance(check.fingerprint, str) and len(check.fingerprint) >= 6):
                kind = 'detail' if module == 'detail' else 'sku' if module == 'sku_images' else IMAGE_CARDS[module][1]
                prefix6 = check.fingerprint[:6].lower()
                for idx in range(1, min(len(check.files), 999) + 1):
                    current_names.add(f"{task.item_id}_{prefix6}_{kind}_{idx:0{3 if kind == 'detail' else 2}d}.jpg")

    confirmed_replaced, sku_readback_verified, live_batches, live_file8_modules, unknown_ref_modules = (
        set(), set(), set(), set(), set()
    )
    protected_file_keys, protected_file_ids = set(), set()
    for row in store.list_modules():
        item_id, module, status = row['item_id'], row['module'], row['status']
        fp = str(row.get('fingerprint') or '').strip().lower()
        local_fp = ready_modules.get((item_id, module), '')
        if status == 'done':
            if module in _FULL_REPLACE_MODULES:
                src_driver = _run_driver(store.connection, row.get('source_run_id'))
                is_real_source = src_driver is None or src_driver == 'real'
                if is_real_source and fp and _HEX64_RE.fullmatch(fp) and local_fp and fp == local_fp and item_id not in protected:
                    confirmed_replaced.add((item_id, module))
                else:
                    if not is_real_source or not fp:
                        unknown_ref_modules.add((item_id, module))
                    if fp:
                        if len(fp) >= 6:
                            live_batches.add((item_id, module, fp[:6]))
                        live_file8_modules.add((item_id, module))
            elif module == 'sku_images':
                readback_keys = None
                if fp and _HEX64_RE.fullmatch(fp) and local_fp and fp == local_fp and item_id not in protected:
                    readback_keys = _authoritative_sku_readback_keys(store, item_id, row, run_dir=run_dir)
                if readback_keys is not None:
                    sku_readback_verified.add(item_id)
                    protected_file_keys.update(readback_keys)
                else:
                    unknown_ref_modules.add((item_id, module))
                    if len(fp) >= 6:
                        live_batches.add((item_id, module, fp[:6]))
                    live_file8_modules.add((item_id, module))
    if store.connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_modules'"
    ).fetchone():
        for row in store.connection.execute(
            "SELECT item_id, module, status, fingerprint FROM run_modules WHERE status IN ('done', 'unknown', 'attention')"
        ):
            key = (row['item_id'], row['module'])
            if key in confirmed_replaced or (key[1] == 'sku_images' and key[0] in sku_readback_verified):
                continue
            fp = str(row['fingerprint'] or '').strip().lower()
            if not fp:
                unknown_ref_modules.add(key)
            else:
                if len(fp) >= 6:
                    live_batches.add((row['item_id'], row['module'], fp[:6]))
                live_file8_modules.add(key)

    for (item_id, module), keys in _load_baseline_keys_by_module(store, run_dir=run_dir).items():
        if (item_id, module) not in confirmed_replaced and not (module == 'sku_images' and item_id in sku_readback_verified):
            protected_file_keys.update(keys)

    copies_by_name = load_ledger_history(path, strict=True)
    eligible, last_slot_name = {}, {}
    summary = Counter()
    for name in copies_by_name:
        parsed = _parse_toolbox_name(name)
        if parsed is None or len(parsed['item_id']) < min_item_id_digits:
            summary['unknown_name'] += 1
            continue
        eligible[name] = parsed
        slot_key = (parsed['format'], parsed['item_id'], parsed['module'], int(parsed['index']))
        last_slot_name[slot_key] = name

    pending_candidates = []
    for name, parsed in eligible.items():
        item_id, module = parsed['item_id'], parsed['module']
        slot_key = (parsed['format'], item_id, module, int(parsed['index']))
        is_confirmed = ((item_id, module) in confirmed_replaced
                        or (module == 'sku_images' and item_id in sku_readback_verified))
        copies = copies_by_name[name]
        if name.lower() in current_names:
            reason = 'current'
        elif item_id in protected:
            reason = 'protected_item'
        elif (
            (item_id, module) in unknown_ref_modules
            or (parsed['format'] == 'batch6' and (item_id, module, parsed['digest']) in live_batches)
            or (parsed['format'] == 'file8' and (item_id, module) in live_file8_modules)
            or (module == 'sku_images' and item_id in sku_readback_verified
                and any(image_file_key(rec.get('url')) is None for rec in copies))
        ):
            reason = 'live_reference'
        elif not is_confirmed and name == last_slot_name.get(slot_key):
            reason = 'last_slot_version'
        elif keep_days and any(_recent(rec.get('ts'), cutoff) for rec in copies):
            reason = 'retention'
        else:
            pending_candidates.append((name, copies))
            continue
        summary[reason] += 1
        keys, fids = _record_assets(copies)
        protected_file_keys.update(keys)
        protected_file_ids.update(fids)

    stale = []
    for name, copies in pending_candidates:
        keys, fids = _record_assets(copies)
        if (keys & protected_file_keys) or (fids & protected_file_ids):
            summary['shared_asset'] += 1
            continue
        stale.append(name)
    return dict(
        stale_candidates=stale,
        groups=_groups(stale),
        protected_summary=dict(summary),
        limitations=['图片空间同名可见结果与预传台账均不能单独证明线上商品已解除引用，删除前须核实商品状态与留底。'],
    )


async def verify_cleanup_online(session, candidates, *, expected_shop_name):
    """只读核对图片空间内可见副本数量；不能证明线上商品已解除旧图引用。"""
    names = list(candidates)
    parsed = [_parse_toolbox_name(name) for name in names]
    if any(item is None for item in parsed):
        raise ValueError('候选文件名不符合预传格式')
    result = {}
    if not names:
        return result
    page = await session.new_page()
    try:
        up = _SucaiUploader(page, None, lambda message: None)
        try:
            await up.open_home()
            await check_shop(page, expected_shop_name)
            if await page.get_by_text(FOLDER_NAME, exact=True).count() < 1:
                raise ValueError('未找到自动上架目录')
            grid = page.locator('[class*="PicturesShow_PicturesShow_main"]:visible')
            for prefix, group in _groups(names).items():
                await check_shop(page, expected_shop_name)
                with QueryEvidence(page, page.main_frame, prefix) as evidence:
                    await up.search_names(prefix, close_dialogs=False)
                    if await evidence.total() is None:
                        raise ValueError('未取得本次搜索的响应，请人工核对')
                await check_shop(page, expected_shop_name)
                # 仅统计当前可见的完整文件名，不把空结果当作已删除凭据。
                if await grid.count() != 1:
                    raise ValueError('图片搜索结果区缺失或不唯一')
                for name in group:
                    labels = grid.get_by_text(name, exact=True)
                    copies = 0
                    for i in range(await labels.count()):
                        if await labels.nth(i).is_visible():
                            copies += 1
                    result[name] = dict(visible_copies=copies, status='visible' if copies else 'unconfirmed')
        finally:
            up.detach()
    finally:
        await page.close()
    return result


def mark_candidates_purged(store, ledger_path, names, *, keep_days=7,
                           reason='人工在千牛图片空间清理后核销', min_item_id_digits=9, run_dir=None):
    path = own_data_path(ledger_path)
    names = list(dict.fromkeys(names))
    with SingleInstanceLock(default_lock_path()):
        report = plan_sucai_cleanup(store, path, keep_days=keep_days,
                                    min_item_id_digits=min_item_id_digits, run_dir=run_dir)
        rejected = set(names) - set(report['stale_candidates'])
        if rejected:
            raise ValueError('拒绝核销非候选文件：' + '、'.join(sorted(rejected)))
        for name in names:
            append_ledger(dict(type='file', name=name, status='purged', reason=reason), path)
    return names
