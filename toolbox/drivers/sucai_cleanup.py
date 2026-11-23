"""按预检、任务状态、槽位和保留期盘点图片。人工删除后才能追加核销。"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import re

from toolbox.core.lock import SingleInstanceLock
from toolbox.core.paths import default_lock_path
from toolbox.core.validation import validate_min_item_id_digits
from toolbox.materials import precheck_task
from .canary import check_shop
from .image_search import QueryEvidence
from .image_adapter import append_ledger, load_ledger, own_data_path
from .page_ops import FOLDER_NAME
from .preupload_adapter import _SucaiUploader


NAME = re.compile(r'([0-9]+)_(m34|m11|lg|dt|sku)_([0-9]{2})_([0-9a-f]{8})\.(jpg|jpeg|png)', re.I | re.ASCII)


def _groups(names):
    groups = defaultdict(list)
    for name in names:
        groups['_'.join(name.split('_')[:2]) + '_'].append(name)
    return dict(groups)


def _recent(stamp, cutoff):
    try:
        uploaded = datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).astimezone()
    except (ValueError, OverflowError, OSError):
        return True
    return uploaded >= cutoff


def plan_sucai_cleanup(store, ledger_path, *, keep_days=7, now_dt=None, min_item_id_digits=9):
    path = own_data_path(ledger_path)
    validate_min_item_id_digits(min_item_id_digits)
    if type(keep_days) is not int or keep_days < 0:
        raise ValueError('保留天数必须为非负整数')
    cutoff = (now_dt or datetime.now()).astimezone() - timedelta(days=keep_days)
    slots, current_versions = set(), set()
    protected = set(store.unresolved_submissions())
    protected.update(row['item_id'] for row in store.list_modules()
                     if row['status'] in ('pending', 'running', 'attention'))
    for task in store.list_tasks(include_archived=True):
        checks = precheck_task(task, {'min_item_id_digits': min_item_id_digits})
        if not task.material_dir.is_dir() or any(v.status == 'invalid' for v in checks.values()):
            protected.add(task.item_id)
        for check in checks.values():
            for name in check.payload.get('names', []):
                match = NAME.fullmatch(name.lower())
                if match:
                    slots.add(match.groups()[:3])
                    current_versions.add(match.groups()[:4])
    records = load_ledger(path, strict=True)
    eligible, newest = {}, {}
    summary = Counter()
    for name in records:
        match = NAME.fullmatch(name)
        if not match or len(match[1]) < min_item_id_digits:
            summary['unknown_name'] += 1
            continue
        slot = (match[1], match[2].lower(), match[3])
        digest = match[4].lower()
        eligible[name] = (slot, digest)
        newest[slot] = digest
    stale = []
    for name, (slot, digest) in eligible.items():
        if slot + (digest,) in current_versions:
            reason = 'current'
        elif slot[0] in protected:
            reason = 'protected_item'
        elif slot not in slots and digest == newest[slot]:
            reason = 'last_slot_version'
        elif keep_days and _recent(records[name].get('ts'), cutoff):
            reason = 'retention'
        else:
            stale.append(name)
            continue
        summary[reason] += 1
    return dict(stale_candidates=stale, groups=_groups(stale), protected_summary=dict(summary))


async def verify_cleanup_online(session, candidates, *, expected_shop_name):
    names = list(candidates)
    if not all(NAME.fullmatch(n) for n in names):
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
            grid = page.locator('[class*="PicturesShow_PicturesShow_main"]:visible')
            folder = grid.get_by_text(FOLDER_NAME, exact=True)
            if await folder.count() != 1 or not await folder.is_visible():
                raise ValueError('无法唯一识别自动上架目录')
            await up.click(folder)
            location = page.locator('[aria-label="breadcrumb"], .next-breadcrumb, [class*="readcrumb"]')
            await location.get_by_text(FOLDER_NAME, exact=True).first.wait_for(state='visible', timeout=10000)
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
                           reason='人工在千牛图片空间清理后核销', min_item_id_digits=9):
    path = own_data_path(ledger_path)
    names = list(dict.fromkeys(names))
    with SingleInstanceLock(default_lock_path()):
        report = plan_sucai_cleanup(store, path, keep_days=keep_days, min_item_id_digits=min_item_id_digits)
        rejected = set(names) - set(report['stale_candidates'])
        if rejected:
            raise ValueError('拒绝核销非候选文件：' + '、'.join(sorted(rejected)))
        for name in names:
            append_ledger(dict(type='file', name=name, status='purged', reason=reason), path)
    return names
