"""白名单诊断导出：重建文本/报告，绝不递归打包整个数据空间。"""
import json
from pathlib import Path
import platform
import re
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

from toolbox.compat import sanitize
from toolbox.gui.data_layout import checked_path
from toolbox.report.artifacts import atomic_target, image_bytes, run_directory
from toolbox.report.baseline import _baseline_data
from toolbox.report.excel import export_report_data, report_data
from toolbox.report.visual import build_visual_data, render_visual_report
from toolbox.state.store import safe_data, timestamp
from toolbox.version import VERSION


FORBIDDEN = frozenset(('browser_profile', 'cookies', 'cookie', 'local storage', 'session storage',
                       'indexeddb', 'taobao_state.json', 'settings.json', 'storage', 'storage_state.json'))


def _forbidden(path):
    return any(part.lower() in FORBIDDEN for part in Path(path).parts)


def diagnostic_data(value):
    """safe_data 的路径/指纹例外也逐值脱敏，URL 中短 Webhook key 同样遮蔽。"""
    value = safe_data(_baseline_data(value))
    def clean(entry):
        if isinstance(entry, dict):
            return {str(key): "***" if str(key).lower() in ('key', 'sign') else clean(v) for key, v in entry.items()}
        if isinstance(entry, list):
            return [clean(v) for v in entry]
        if isinstance(entry, str):
            return sanitize(_baseline_data(entry))
        return entry
    return clean(value)


def save_driver_details(root, run_id, item_id, error):
    """仅保存受支持的结构化 SKU 证据；拒绝目录穿越和链接资产。"""
    details = getattr(error, 'details', None)
    if not isinstance(details, dict) or details.get('module') != 'sku_images':
        return None
    if not re.fullmatch(r'[0-9]+', str(item_id)):
        raise ValueError('宝贝ID不合法')
    from toolbox.gui.data_layout import atomic_json
    directory = run_directory(root, run_id)
    target = checked_path(directory, directory / 'diagnostics' / (str(item_id) + '_sku_diff.json'))
    clean = diagnostic_data(details)
    # 同一品可能经历多次校验，保留每次失败，避免后一次覆盖首次原因。
    if target.exists():
        previous = json.loads(target.read_text(encoding='utf-8'))
        clean = dict(clean, previous=diagnostic_data(previous))
    atomic_json(target, clean)
    return target


def _json_diagnostics(directory):
    folder = checked_path(directory, directory / 'diagnostics', directory=True, recursive=True)
    if not folder.exists():
        return []
    result = []
    for path in sorted(folder.iterdir()):
        if re.fullmatch(r'[0-9]+_sku_diff\.json', path.name):
            checked_path(directory, path)
            result.append((path, diagnostic_data(json.loads(path.read_text(encoding='utf-8')))))
    return result


def _space_metadata(data_path, run):
    mode = 'real' if data_path.parent.name == 'shops' and data_path.parent.parent.name == 'real' else 'fake'
    metadata = {'mode': mode, 'shop_id': data_path.name if mode == 'real' else '',
                'display_name': '模拟空间' if mode == 'fake' else data_path.name}
    if mode == 'real':
        from toolbox.gui.shop_profiles import ShopProfiles
        root = data_path.parent.parent.parent
        profile = ShopProfiles(root).get(data_path.name)
        metadata['display_name'] = profile['display_name']
        metadata['bound_shop_name'] = profile['bound_shop_name']
    metadata.setdefault('bound_shop_name', (run or {}).get('shop_name', ''))
    return metadata


def _png_assets(directory, include_pixels):
    result = []
    for name in ('shots', 'proofs'):
        folder = checked_path(directory, directory / name, directory=True, recursive=True)
        if not folder.exists():
            continue
        # 递归检查仅用于拒绝链接；读取只接受一层数字商品目录的 PNG。
        for item in sorted(folder.iterdir()):
            if _forbidden(item) or not item.name.isdigit() or not item.is_dir():
                continue
            checked_path(directory, item, directory=True)
            for path in sorted(item.iterdir()):
                if (_forbidden(path) or not re.fullmatch(r'[A-Za-z0-9_-]+\.png', path.name)
                        or path.name == 'size_chart.png'):
                    continue
                checked_path(directory, path)
                if include_pixels and path.is_file():
                    result.append(path)
    return result


def export_diagnostic_bundle(store, data_path, output_zip_path, *, run_id=None, max_recent_events=500):
    directory = Path(data_path).expanduser().absolute()
    checked_path(directory, directory, directory=True)
    database = checked_path(directory, store.path)
    if database.parent != directory:
        raise ValueError('状态库必须属于当前数据空间')
    if type(max_recent_events) is not int or not 0 <= max_recent_events <= 10000:
        raise ValueError('事件数量必须为 0–10000')
    target = Path(output_zip_path).expanduser().absolute()
    if target.suffix.lower() != '.zip' or _forbidden(target):
        raise ValueError('诊断包必须为 browser_profile 以外的 .zip 文件')
    checked_path(target.parent, target)
    runs = store.list_runs()
    if run_id is None and runs:
        run_id = runs[-1]['run_id']
    run = store.get_run(run_id) if run_id else None
    if run_id and run is None:
        raise ValueError('找不到运行记录')
    run_dir = run_directory(directory / 'runs', run_id) if run_id else None
    manifest = diagnostic_data(dict(_space_metadata(directory, run), schema_version=1,
        generated_at=timestamp(), toolbox_version=VERSION, python_version=platform.python_version(), operating_system=platform.platform(),
        run_id=run_id, privacy='无登录档案、设置、预传原图或原始尺码；报告重新脱敏生成'))
    events = store.list_events(run_id)
    events = diagnostic_data(events[-max_recent_events:] if max_recent_events else [])
    summary = diagnostic_data(report_data(store, run_id)) if run_id else {'run': None, 'items': [], 'details': []}
    include_pixels = bool(run) and not run['plan']['modules']['size_chart']['enabled']
    assets = _png_assets(run_dir, include_pixels) if run_dir else []
    details = _json_diagnostics(run_dir) if run_dir else []
    # 校验被选报告路径但不复制原始 HTML / OOXML（其中可能夹带凭证/外链/尺码）。
    if run_dir:
        for name in ('report.xlsx', 'visual_report.html', 'summary.png'):
            checked_path(run_dir, run_dir / name)
    manifest['screenshots_omitted_for_size_privacy'] = bool(run) and not include_pixels
    with atomic_target(target) as temporary:
        with ZipFile(temporary, 'w', compression=ZIP_DEFLATED) as archive:
            for name, data in (('manifest.json', manifest), ('events.json', events), ('run_summary.json', summary)):
                archive.writestr(name, json.dumps(data, ensure_ascii=False, indent=2))
            if run_id:
                prefix = 'runs/' + run_id + '/'
                # 本地临时文件仅保存重建的脱敏 XLSX，不接触源报告。
                with tempfile.TemporaryDirectory(prefix='toolbox-diagnostic-', dir=str(target.parent)) as temp:
                    report = export_report_data(summary, Path(temp) / 'report.xlsx')
                    archive.writestr(prefix + 'report.xlsx', report.read_bytes())
                visual = diagnostic_data(build_visual_data(store, run_id, run_dir))
                # 原始尺码单元格已被 safe_data 清除；排除无附件的本地引用。
                available = {p.relative_to(run_dir).as_posix() for p in assets}
                for card in visual['cards']:
                    card['proofs'] = [p for p in card['proofs'] if p in available]
                    card['shots'] = [p for p in card['shots'] if p in available]
                    if card['source'] not in available:
                        card['source'] = ''
                archive.writestr(prefix + 'visual_report.html', render_visual_report(visual))
                # summary.png 也重新生成，防止原拼图包含原始尺码截图或 PNG 元数据。
                from toolbox.report.summary_image import export_summary_card
                with tempfile.TemporaryDirectory(prefix='toolbox-summary-', dir=str(target.parent)) as temp:
                    summary_path = export_summary_card(temp, visual)
                    if summary_path:
                        archive.writestr(prefix + 'summary.png', summary_path.read_bytes())
                for path in assets:
                    checked_path(run_dir, path)
                    archive.writestr(prefix + path.relative_to(run_dir).as_posix(), image_bytes(path))
                for path, data in details:
                    archive.writestr(prefix + path.relative_to(run_dir).as_posix(),
                                     json.dumps(data, ensure_ascii=False, indent=2))
    return target
