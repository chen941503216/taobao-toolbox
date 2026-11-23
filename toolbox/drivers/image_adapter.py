"""原生图片适配器与点取执行器；仅消费素材中心已预传图，禁止选择器内现场上传。"""
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlsplit, urlunsplit
from uuid import uuid4

from PIL import Image

from toolbox.core.paths import data_dir
from toolbox.core.validation import validate_item_id
from toolbox.engine.driver import DriverError, MissingPreuploadedError
from toolbox.materials.naming import fingerprint_files
from .image_search import exact_image_card, matching_cards

from toolbox.drivers.page_ops import AttentionRequired  # noqa: E402
from toolbox.drivers import page_ops as listing  # noqa: E402
from toolbox.materials.media_meta import (
    md5_of,
    detail_too_tall,
    image_code,
    image_name,
)


IMAGE_CARDS = {
    'images_34': ('3:4主图', 'm34'),
    'images_11': ('1:1主图', 'm11'),
    'long_image': ('宝贝长图', 'long'),
}
IMAGE_MODULES = frozenset(tuple(IMAGE_CARDS) + ('detail',))
# 本地准备/素材中心预传能力；不能用于放行尚未验证的编辑页操作。
IMAGE_PREPARATION_MODULES = IMAGE_MODULES | frozenset(('sku_images',))
# 上限只算主干（不含扩展名）：审核人 2026-11-12 澄清。13 位 ID 的详情图主干是 31 个字符。
MAX_IMAGE_NAME_LENGTH = 32


def own_data_path(path):
    """解析符号链接后再拒绝旧脚本目录；调用前不读取任何旧台账。"""
    target = Path(path).expanduser()
    root = Path(__file__).resolve().parents[2]
    root_lower = Path(*(part.lower() for part in root.parts))
    blocked = (root_lower / 'scripts', root_lower / 'docs' / 'archive' / 'autolist' / 'scripts')
    for candidate in (target.absolute(), target.resolve(strict=False)):
        lowered = Path(*(part.lower() for part in candidate.parts))
        if any(folder == lowered or folder in lowered.parents for folder in blocked):
            raise DriverError('invalid_material', '图片数据路径不能位于 scripts/，本工具不读写旧跑批台账')
    return target.resolve()


def _iter_ledger_records(path: Path, *, strict=False):
    target = Path(path)
    if not target.is_file():
        return
    for line in target.read_text(encoding='utf-8').splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            if strict and line.strip():
                raise ValueError('预传台账存在损坏记录，无法核对历史版本')
            continue
        if strict and (not isinstance(rec, dict) or
                       rec.get('type') == 'file' and not isinstance(rec.get('name'), str)):
            raise ValueError('预传台账记录格式不正确')
        if isinstance(rec, dict) and rec.get('type') == 'file' and rec.get('name'):
            yield rec


def load_ledger(path: Path, *, strict=False) -> Dict[str, Dict[str, Any]]:
    """读取台账中每个文件名最近一条 status='ok' 的文件记录。"""
    ok: Dict[str, Dict[str, Any]] = {}
    for rec in _iter_ledger_records(path, strict=strict):
        if rec.get('status') in ('ok', 'purged'):
            ok.pop(rec['name'], None)
        if rec.get('status') == 'ok':
            ok[rec['name']] = rec
    return ok


def load_ledger_history(path: Path, *, strict=False) -> Dict[str, List[Dict[str, Any]]]:
    """读取台账中每个文件名尚未核销的全部 status='ok' 副本记录。"""
    history: Dict[str, List[Dict[str, Any]]] = {}
    for rec in _iter_ledger_records(path, strict=strict):
        name = rec['name']
        if rec.get('status') == 'purged':
            history.pop(name, None)
        elif rec.get('status') == 'ok':
            copies = history.pop(name, [])
            copies.append(rec)
            history[name] = copies
    return history


def append_ledger(rec: Dict[str, Any], path: Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    entry = dict(rec)
    entry.setdefault('ts', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    with target.open('a+b') as handle:
        prefix = b''
        if handle.tell():
            handle.seek(-1, 2)
            if handle.read(1) != b'\n':
                prefix = b'\n'
        handle.write(prefix + (json.dumps(entry, ensure_ascii=False) + '\n').encode('utf-8'))


def image_file_key(url):
    """提取探查第 5 条的 O1CN 文件键；未知格式返回 None，不证明一致。"""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        filename = unquote(urlsplit(url.strip()).path.rsplit('/', 1)[-1])
    except ValueError:
        return None
    match = re.fullmatch(
        r'(O1CN[A-Za-z0-9_!\-]+\.(?:jpe?g|png|webp))(?:_.*)?',
        filename,
        re.IGNORECASE,
    )
    return match.group(1) if match else None


def original_image_url(source):
    """只还原已知 CDN 的原图，去除卡片缩略图变换；拒绝其他请求目标。"""
    if not isinstance(source, str):
        raise ValueError('图片原地址缺失')
    parts = urlsplit('https:' + source if source.startswith('//') else source)
    key = image_file_key(source)
    if (parts.scheme != 'https' or parts.netloc != 'img.alicdn.com'
            or not parts.path.startswith('/imgextra/') or not key):
        raise ValueError('图片原地址不是已知 CDN 文件')
    return urlunsplit(('https', parts.netloc, parts.path.rsplit('/', 1)[0] + '/' + key, '', ''))


def _image_info(item_id, material):
    validate_item_id(item_id, min_item_id_digits=1)
    fingerprint = material.fingerprint
    if not isinstance(fingerprint, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', fingerprint):
        raise DriverError('invalid_material', '图片素材缺少有效的模块内容指纹，请重新预检')
    code = '{}_{}'.format(item_id, fingerprint[:6])
    info = {'product_id': item_id, 'merchant_code': code}
    if image_code(info) != code:
        raise DriverError('invalid_material', '图片编码不符合 image_code 的字符规则')
    return info


def _validate_sku_material(material):
    try:
        if (getattr(material, 'module', None) != 'sku_images' or
                getattr(material, 'status', None) != 'ready' or not material.files):
            raise ValueError('SKU 图片必须先通过素材预检，且有可用文件')
        files = [Path(path) for path in material.files]
        colors = material.payload.get('colors') if isinstance(material.payload, dict) else None
        if (not isinstance(colors, list) or len(colors) != len(files) or
                any(not isinstance(color, str) or not color for color in colors)):
            raise ValueError('SKU colors 必须为与图片等长的非空颜色字符串列表')
        if any(color != path.stem for color, path in zip(colors, files)):
            raise ValueError('SKU 颜色必须逐项精确等于图片文件名主干，请重新预检')
        if len({color.casefold() for color in colors}) != len(colors):
            raise ValueError('SKU 颜色文件名重复（不区分大小写）')
        for path in files:
            with Image.open(path) as image:
                if image.format != 'JPEG':
                    raise ValueError('{}：SKU 预传只支持真实 JPEG 图片'.format(path.name))
                image.verify()
            with Image.open(path) as image:
                image.load()
        if fingerprint_files(files) != material.fingerprint:
            raise ValueError('SKU 图片内容或文件名已变动，与预检指纹不一致，请重新预检')
    except (OSError, ValueError, TypeError, SyntaxError, Image.DecompressionBombError) as exc:
        raise DriverError('invalid_material', str(exc), module='sku_images') from exc


def validate_image_names(item_id, module, material):
    """开页前可调用的本地校验；名字完全由原 image_name 生成。"""
    if module not in IMAGE_PREPARATION_MODULES:
        raise DriverError('not_implemented', str(module) + ' 尚未接入图片适配层')
    if module == 'sku_images':
        _validate_sku_material(material)
    info = _image_info(item_id, material)
    files = list(material.files)
    if not files:
        raise DriverError('invalid_material', '没有可上传的图片素材')
    if module == 'detail':
        if len(files) > 100:
            raise DriverError('invalid_material', '详情图片超过原函数的 100 张上限，不能截断上传')
        for path in files:
            if detail_too_tall(Path(path)):
                raise DriverError('invalid_material', '{} 高/宽 > 2，与预检过滤结果不一致，请重新预检'.format(path))
        kind = 'detail'
    elif module == 'sku_images':
        kind = 'sku'
    else:
        kind = IMAGE_CARDS[module][1]
    names = [image_name(info, kind, index) for index in range(1, len(files) + 1)]
    for name in names:
        stem = name.rsplit('.', 1)[0]
        if len(stem) > MAX_IMAGE_NAME_LENGTH:
            raise DriverError(
                'invalid_material',
                '{} 图片名主干为 {} 字符，超过 32 字符；不能截断宝贝ID、指纹或原图类'.format(name, len(stem)),
            )
    return names


DETAIL_PICK_JS = r"""
(p) => {
    const names = p.names;
    const keys = p.keys || {};
    const stem = v => v.replace(/\.(jpe?g|png|webp)$/i, '');
    const base = names.map(stem);
    const isTarget = t => names.includes(t) || base.includes(t);
    const expectedKey = t => keys[t] || keys[stem(t)] || null;
    const fileKey = src => {
        if (!src) return null;
        let part = src.split('?')[0].split('#')[0].split('/').pop() || '';
        try { part = decodeURIComponent(part); } catch (_) { return null; }
        const m = part.match(/^(O1CN[A-Za-z0-9_!\-]+\.(?:jpe?g|png|webp))(?:_.*)?$/i);
        return m ? m[1] : null;
    };
    const byTitle = {};
    const cards = [...document.querySelectorAll('[class*="PicList_PicturesShow_main-show"]')];
    for (const card of cards) {
        if (!card.offsetParent) continue;
        const t = (card.querySelector('[class*="tip_title"]')?.textContent || '').trim();
        if (!isTarget(t)) continue;
        const bucket = stem(t);
        const want = expectedKey(t);
        const img = card.querySelector('img');
        const got = img ? fileKey(img.getAttribute('src') || img.src || '') : null;
        if (want && got === want && !byTitle[bucket]) byTitle[bucket] = card;
    }
    const chosen = new Set(Object.values(byTitle));
    for (const card of cards) {
        if (!card.offsetParent || chosen.has(card)) continue;
        const cb = card.querySelector('input[type=checkbox]');
        if (cb && cb.checked) cb.click();
    }
    let n = 0;
    for (const key of Object.keys(byTitle).sort()) {
        const card = byTitle[key];
        const cb = card.querySelector('input[type=checkbox]');
        if (cb) {
            if (!cb.checked) cb.click();
            n++;
        } else {
            const lab = card.querySelector('label');
            if (lab) { lab.click(); n++; }
        }
    }
    return n;
}
"""


SELECTOR_FRAME_OPEN_JS = """(el) => {
    if (!el || !el.isConnected) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    let cur = el;
    while (cur && cur !== document.body && cur !== document.documentElement) {
        const cs = getComputedStyle(cur);
        if (cs.display === 'none' || cs.visibility === 'hidden'
                || Number(cs.opacity) === 0 || cs.pointerEvents === 'none') {
            return false;
        }
        if (cur.classList && cur.classList.contains('next-overlay-wrapper')
                && !cur.classList.contains('opened')) {
            return false;
        }
        cur = cur.parentElement;
    }
    return true;
}"""


class ImagePublisherAdapter:
    """原生编辑页图片操作执行器：无环境变量/字节码补丁，只点取已预传图片。"""

    def __init__(self, page, item_id, module, material=None, output_dir=None, log=None,
                 ledger_path=None, expected_keys=None, guard=None, sleep=None,
                 recent=None, confirm_missing=None):
        validate_item_id(item_id, min_item_id_digits=1)
        if module not in IMAGE_MODULES:
            raise DriverError('not_implemented', str(module) + ' 尚未接入图片适配层')
        self.page = page
        self.module = module
        self.files = [Path(path) for path in material.files] if material is not None else []
        self.names = validate_image_names(item_id, module, material) if material is not None else []
        self.info = _image_info(item_id, material) if material is not None else {'product_id': item_id}
        root = own_data_path(Path(output_dir) if output_dir is not None else data_dir() / 'image-uploads')
        self.out = root / item_id / module / uuid4().hex
        self.folder = self.out / 'input'
        self.ledger_path = own_data_path(ledger_path if ledger_path is not None else root / 'preupload_ledger.jsonl')
        self._expected_keys = list(expected_keys) if expected_keys is not None else None
        self._guard_fn = guard
        self._recent = recent
        self._confirm_missing = confirm_missing
        self._sleep_fn = sleep
        self._log = log or (lambda message: None)
        self.notes: List[Dict[str, str]] = []
        self.timings: List[Dict[str, Any]] = []

    def log(self, step: int, msg: str) -> None:
        self._log(f'[{step}] {msg}')

    async def _wait(self, seconds: float) -> None:
        if self._sleep_fn is not None:
            await self._sleep_fn(seconds)
        else:
            await listing._sleep(seconds)

    async def _guard(self) -> None:
        if self._guard_fn is not None:
            await self._guard_fn()
            return
        await listing.guard_page(self.page)
        hit = await listing.risk_widget_visible(self.page)
        if hit:
            raise AttentionRequired('captcha', f'图片操作出现验证码/风控元素（{hit}），请人工处理后继续')

    async def shot(self, name: str) -> None:
        """留证截图失败不能覆盖原图片/风控错误。"""
        try:
            self.out.mkdir(parents=True, exist_ok=True)
            await self.page.screenshot(path=str(self.out / f'{name}.png'))
        except Exception as exc:
            try:
                self._log('图片截图失败（不覆盖原错误）：' + str(exc))
            except Exception:
                pass

    async def _pick_failed(self, label: str, what: str) -> None:
        await self.shot(f'pick_fail_{label.replace(":", "")}')
        await self._guard()

    async def _card_tile_srcs(self, label: str) -> Optional[List[Optional[str]]]:
        """图片卡（3:4主图/1:1主图/宝贝长图）各槽的图址；卡不存在 → None。"""
        return await self.page.evaluate(
            """(label) => { for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
                if (!w.offsetParent) continue;
                const lab = w.querySelector('.sell-component-info-wrapper-label');
                const t = lab ? (lab.textContent || '').replace(/[*\\s]/g, '') : '';
                if (t !== label) continue;
                return [...w.querySelectorAll('.drag-item')].filter(x => x.offsetParent)
                    .map(x => { const i = x.querySelector('img'); return i ? (i.getAttribute('src') || '') : null; });
              } return null; }""",
            label,
        )

    async def _clear_card(self, label: str, limit: int = 12) -> bool:
        """逐张删除；先确认菜单属于目标首图，每次只允许该图减少且其他卡不变。"""
        page = self.page
        for _ in range(limit):
            await self._guard()
            before = await page.evaluate(listing.CARD_IMAGE_SOURCES_JS)
            if before is None or label not in before:
                return False
            if not before[label]:
                self.log(6, f'[{label}] 已清空')
                return True
            if await page.locator('.next-dialog:visible').count():
                return False
            await page.mouse.move(0, 0, steps=5)
            await page.keyboard.press('Escape')
            await self._wait(0.8)
            await self._wait(0.4)
            target = {'label': label, 'sources': before[label]}
            trigger_handle = await page.evaluate_handle(listing.CARD_IMAGE_TRIGGER_JS, target)
            try:
                trigger = trigger_handle.as_element()
                if trigger is None:
                    return False
                await trigger.hover()
            finally:
                await trigger_handle.dispose()
            await self._wait(1.0)
            await self._guard()
            handle = await page.evaluate_handle(listing.CARD_DELETE_MENU_JS, target)
            try:
                item = handle.as_element()
                if item is not None:
                    await item.click()
            finally:
                await handle.dispose()
            if item is None:
                self.log(6, f'[{label}] 未确认删除菜单归属，不点击')
                await page.mouse.move(0, 0, steps=5)
                await self._wait(0.8)
                continue
            await self._wait(1.0)
            await self._guard()
            dialogs = page.locator('.next-dialog:visible')
            dialog_count = await dialogs.count()
            if dialog_count > 1:
                return False
            if dialog_count:
                dialog = dialogs.first
                if '删除' not in await dialog.inner_text():
                    return False
                ok = dialog.locator('button').filter(has_text=re.compile(r'^确\s*定$'))
                if await ok.count() != 1 or not await ok.is_visible():
                    return False
                await ok.click()
                await self._wait(1.0)
            after = await page.evaluate(listing.CARD_IMAGE_SOURCES_JS)
            expected = dict(before)
            expected[label] = before[label][1:]
            if after != expected:
                self.log(6, f'[{label}] 删除后目标图槽或其他图片卡变化不符，停止清空')
                return False
            await page.mouse.move(0, 0, steps=5)
            await self._wait(0.6)
        final = await page.evaluate(listing.CARD_IMAGE_SOURCES_JS)
        return final is not None and label in final and not final[label]

    async def _wait_search_box(self, sel, attempts: int = 20):
        box = sel.locator(listing.SELECTOR_IMAGE_SEARCH + ':visible')
        for _ in range(attempts):
            await self._guard()
            if await box.count() == 1 and await box.is_visible() and await box.is_enabled():
                return box
            await self._wait(0.5)
        raise DriverError('timeout', '素材选择器图片搜索框未就绪', module=self.module)

    async def _select_card(self, sel, name: str, expected_key: str):
        for card, key, _src in await matching_cards(sel, name, image_file_key):
            if expected_key and key == expected_key:
                return card
        return None

    async def _search_card(self, sel, box, name, expected_key):
        return await exact_image_card(
            self.page, sel, box, name, expected_key, module=self.module, file_key=image_file_key,
            search=listing.selector_search, guard=self._guard, wait=self._wait,
            recent=self._recent, confirm_missing=self._confirm_missing)

    async def _upload_card_images(self, label: str, files: List[Path], kind: str) -> int:
        page = self.page
        if not files:
            return 0
        code = image_code(self.info)
        names = list(self.names) if len(self.names) == len(files) else [
            image_name(self.info, kind, j) for j in range(1, len(files) + 1)
        ]
        expected_keys = list(self._expected_keys or [])
        if len(expected_keys) != len(names) or any(not key or image_file_key(key) != key for key in expected_keys):
            raise DriverError('mismatch', '主图或长图文件键不完整，拒绝点取', module=self.module)

        async def _upload_text_xy():
            await page.evaluate(
                """(label) => { for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
                    if (!w.offsetParent) continue;
                    const lab = w.querySelector('.sell-component-info-wrapper-label');
                    const t = lab ? (lab.textContent||'').replace(/[*\\s]/g,'') : '';
                    if (t !== label) continue;
                    const up = w.querySelector('.upload-text');
                    if (up) { up.scrollIntoView({block: 'center'}); return; } } }""",
                label,
            )
            await self._wait(0.5)
            return await page.evaluate(
                """(label) => { let xy = null;
                    for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
                        if (!w.offsetParent) continue;
                        const lab = w.querySelector('.sell-component-info-wrapper-label');
                        const t = lab ? (lab.textContent||'').replace(/[*\\s]/g,'') : '';
                        if (t !== label) continue;
                        const up = w.querySelector('.upload-text');
                        if (up) { const r = up.getBoundingClientRect();
                            xy = {x: r.x + r.width/2, y: r.y + r.height/2}; break; }
                    } return xy; }""",
                label,
            )

        async def _tiles():
            return await page.evaluate(
                """(label) => { for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
                    if (!w.offsetParent) continue;
                    const lab = w.querySelector('.sell-component-info-wrapper-label');
                    const t = lab ? (lab.textContent||'').replace(/[*\\s]/g,'') : '';
                    if (t === label)
                        return [...w.querySelectorAll('.drag-item')].filter(x => x.offsetParent).map(x => !!x.querySelector('img'));
                } }""",
                label,
            )

        async def _open_selector(attempts: int = 3):
            await self._guard()
            xy = await _upload_text_xy()
            if not xy:
                return None
            await page.mouse.move(xy['x'], xy['y'])
            await self._wait(0.6)
            xy = await _upload_text_xy()
            if not xy:
                return None
            for _ in range(attempts):
                await self._guard()
                previous_frames = tuple(page.frames)
                await page.mouse.click(xy['x'], xy['y'])
                for _ in range(10):
                    await self._wait(1)
                    await self._guard()
                    candidates = [
                        fr for fr in page.frames
                        if 'sucai-selector-ng' in getattr(fr, 'url', '')
                        and not fr.is_detached()
                        and all(fr is not old for old in previous_frames)
                    ]
                    if len(candidates) == 1:
                        return candidates[0]
                    if len(candidates) > 1:
                        raise RuntimeError(f'[{label}] 本次打开了多个素材选择器，停止点取')
                await self._wait(2)
            return None

        async def _selector_open(sel) -> bool:
            if sel is None or sel.is_detached() or getattr(sel, 'closed', False):
                return False
            if all(sel is not fr for fr in page.frames):
                return False
            frame_el = getattr(sel, 'frame_element', None)
            if callable(frame_el):
                handle = None
                try:
                    handle = await frame_el()
                    return bool(handle and await handle.evaluate(SELECTOR_FRAME_OPEN_JS))
                except Exception:
                    return False
                finally:
                    if handle is not None and callable(getattr(handle, 'dispose', None)):
                        try:
                            await handle.dispose()
                        except Exception:
                            pass
            return True

        async def _close_selector(sel) -> None:
            if await _selector_open(sel):
                await page.keyboard.press('Escape')
                await self._wait(0.6)

        initial_selector = None
        active_selector = None
        filled = (await _tiles()) or []
        if not any(filled):
            sel = await _open_selector()
            if sel is None:
                await self._pick_failed(label, '选择器未开')
                raise RuntimeError(f'[{label}] 选择器未开')
            box = await self._wait_search_box(sel)
            await listing.selector_search(page, sel, f'{code}_{kind}_', search_box=box)
            self.log(2, f'[{label}] 已预传 {len(names)} 张，跳过上传直接点取')
            initial_selector = sel
            active_selector = sel

        for j, (name, expected_key) in enumerate(zip(names, expected_keys), 1):
            filled = (await _tiles()) or []
            if len(filled) >= j and filled[j - 1]:
                sources = await self._card_tile_srcs(label)
                if not sources or len(sources) < j or image_file_key(sources[j - 1]) != expected_key:
                    raise DriverError('mismatch', f'[{label}] 第 {j} 槽已填入非预期文件键', module=self.module)
                if active_selector is not None:
                    await _close_selector(active_selector)
                    active_selector = None
                continue
            await self._guard()
            before = await self._card_tile_srcs(label)
            if before is None or (len(before) >= j and before[j - 1]):
                raise RuntimeError(f'[{label}] 第 {j} 槽点取前图片状态已变化，停止')
            if initial_selector is not None:
                sel, initial_selector = initial_selector, None
                if not await _selector_open(sel):
                    raise RuntimeError(f'[{label}] 第 {j} 槽初始选择器已关闭，停止')
                await self._wait(1)
                active_selector = sel
                reused = False
            elif await _selector_open(active_selector):
                sel = active_selector
                reused = True
            else:
                sel = await _open_selector(attempts=1)
                if sel is None:
                    await self._pick_failed(label, f'第 {j} 槽新选择器未开')
                    raise RuntimeError(f'[{label}] 第 {j} 槽新选择器未开，不使用缓存的旧窗口')
                box = await self._wait_search_box(sel)
                await listing.selector_search(page, sel, f'{code}_{kind}_', search_box=box)
                active_selector = sel
                reused = False
            box = await self._wait_search_box(sel)
            selection_error = None
            self.log(2, f'[{label}] 第 {j} 槽点取 {name}')
            try:
                await self._wait(0.5 if reused else 1.5)
                card = await self._select_card(sel, name, expected_key)
                if card is None:
                    card = await self._search_card(sel, box, name, expected_key)
                await self._guard()
                await card.scroll_into_view_if_needed()
                await card.click()
                await self._wait(1.0)
                try:
                    okbtn = sel.locator('button', has_text='确定').first
                    if await okbtn.count():
                        await okbtn.scroll_into_view_if_needed()
                        await okbtn.click()
                except Exception as exc2:
                    if 'detached' not in str(exc2).lower():
                        raise
                    selection_error = exc2
                    active_selector = None
            except MissingPreuploadedError:
                raise
            except Exception as exc:
                if not isinstance(exc, AttentionRequired) and 'detached' in str(exc).lower():
                    selection_error = exc
                    active_selector = None
                else:
                    if not isinstance(exc, AttentionRequired):
                        await self._pick_failed(label, f'第 {j} 槽点图')
                    raise
            await self._wait(1.5)
            landed = False
            for poll in range(21):
                await self._guard()
                after = await self._card_tile_srcs(label)
                if after is not None:
                    width = max(len(before), len(after), j)
                    prior = list(before) + [None] * (width - len(before))
                    current = list(after) + [None] * (width - len(after))
                    if any(prior[k] != current[k] for k in range(width) if k != j - 1):
                        await self._pick_failed(label, f'第 {j} 槽改变了其他图片')
                        raise RuntimeError(f'[{label}] 第 {j} 槽点取后其他槽图片变化，停止')
                    if current[j - 1] and sum(bool(src) for src in current) == sum(bool(src) for src in prior) + 1:
                        if image_file_key(current[j - 1]) != expected_key:
                            raise DriverError('mismatch', f'[{label}] 第 {j} 槽回填文件键不符', module=self.module)
                        landed = True
                        break
                if poll < 20:
                    await self._wait(0.5)
            if not landed:
                await self._pick_failed(label, f'第 {j} 槽未回填')
                raise RuntimeError(f'[{label}] 第 {j} 槽 {name} 未回填，停止，不继续下一槽') from selection_error
            suffix = '（选择器关闭后已核实回填）' if selection_error else ''
            self.log(2, f'[{label}] 第 {j} 槽已回填{suffix}')
        await _close_selector(active_selector)
        tiles = (await _tiles()) or []
        got = sum(1 for t in tiles if t)
        self.log(2, f'[{label}] {got}/{len(files)} 槽')
        return got

    async def fill_detail(self) -> Dict[str, Any]:
        if not self.files:
            self.log(14, '无详情图素材，跳过（提交后平台用主图自动填充）')
            return {'skipped': 'no-material'}
        names = list(self.names)
        code = image_code(self.info)
        n_upload = len(names)
        expected_keys = list(self._expected_keys or [])
        expected_keys += [None] * (n_upload - len(expected_keys))
        key_map: Dict[str, str] = {}
        for name, key in zip(names, expected_keys):
            if key:
                key_map[name] = key
                key_map[name.rsplit('.', 1)[0]] = key

        page = self.page
        await self._guard()
        before_dialogs = await page.evaluate(
            "() => [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-dialog')]"
            ".filter(e => e.getBoundingClientRect().height > 60).length"
        )
        cleared = await page.evaluate(
            """
            () => {
                const desc = document.querySelector('#sell-field-descRepublicOfSell');
                if (!desc) return false;
                for (const b of desc.querySelectorAll('button, [role="button"]')) {
                    if (!b.offsetParent) continue;
                    if ((b.textContent || '').trim() === '清空') { b.click(); return true; }
                }
                return false;
            }
            """
        )
        if cleared:
            await self._wait(1)
            await self._guard()
            baseline = before_dialogs if isinstance(before_dialogs, int) else 0
            await page.evaluate(
                """
                (baseline) => {
                    const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-dialog')]
                        .filter(e => e.getBoundingClientRect().height > 60);
                    if (els.length <= baseline) return false;
                    const dlg = els[els.length - 1];
                    const btn = [...dlg.querySelectorAll('button')]
                        .filter(b => b.offsetParent)
                        .find(b => /确\\s*定/.test(b.textContent || ''));
                    if (btn) { btn.click(); return true; }
                    return false;
                }
                """,
                baseline,
            )
            await self._wait(1)
            await self._guard()
            self.log(14, '已清空预填详情')

        previous_frames = tuple(page.frames)
        clicked = await page.evaluate(
            """
            () => {
                const desc = document.querySelector('#sell-field-descRepublicOfSell');
                if (!desc) return false;
                for (const b of desc.querySelectorAll('button, [role="button"], span, div')) {
                    if (!b.offsetParent) continue;
                    if ((b.textContent || '').trim() === '图片' && b.children.length <= 1) { b.click(); return true; }
                }
                return false;
            }
            """
        )
        if not clicked:
            raise RuntimeError('详情「图片」入口未找到')
        sel = None
        for _ in range(15):
            await self._wait(1)
            await self._guard()
            candidates = [
                fr for fr in page.frames
                if 'sucai-selector-ng' in getattr(fr, 'url', '')
                and not fr.is_detached()
                and all(fr is not old for old in previous_frames)
            ]
            if len(candidates) == 1:
                sel = candidates[0]
                break
            if len(candidates) > 1:
                raise RuntimeError('详情本次打开了多个素材选择器，停止点取')
        if sel is None:
            raise RuntimeError('素材选择器 iframe 未出现')

        box = await self._wait_search_box(sel)
        prefix = f'{code}_detail_'
        await listing.selector_search(page, sel, prefix, search_box=box)
        # Snapshot the prefix grid before exact searches replace it.
        unchecked = [name for name in names if await self._select_card(sel, name, key_map[name]) is None]
        missing = []
        for name in unchecked:
            try:
                await self._search_card(sel, box, name, key_map[name])
            except MissingPreuploadedError as exc:
                missing.extend(exc.missing_names)
        if missing:
            raise MissingPreuploadedError('detail', missing)
        if unchecked:
            await listing.selector_search(page, sel, prefix, search_box=box)
        self.log(14, f'详情：已预传 {len(names)} 张，跳过上传直接勾选')

        clicked_n = 0
        for _ in range(6):
            await self._guard()
            clicked_n = await sel.evaluate(DETAIL_PICK_JS, {'names': names, 'keys': key_map})
            if clicked_n >= n_upload:
                break
            await self._wait(2)
        if clicked_n != n_upload:
            await page.keyboard.press('Escape')
            raise DriverError('add_failed', f'详情网格选中 {clicked_n}/{n_upload}，未选齐已确认的图片', module=self.module)

        confirmed = None
        for _ in range(15):
            await self._wait(1)
            await self._guard()
            text = await sel.evaluate(
                """
                () => {
                    for (const b of document.querySelectorAll('button')) {
                        if (!b.offsetParent || b.disabled) continue;
                        const t = (b.textContent || '').trim();
                        if (/^确定/.test(t)) { b.click(); return t; }
                    }
                    return null;
                }
                """
            )
            if text:
                confirmed = text
                break
        if not confirmed:
            await page.keyboard.press('Escape')
            raise RuntimeError('选择器「确定（N）」未出现或未启用')
        self.log(14, f'已确认选择 {confirmed}')
        await self._wait(1.5)
        await self._guard()

        split = await page.evaluate(listing.LONG_SPLIT_JS)
        if split:
            await self.shot('long_split_dialog')
            raise DriverError(
                'invalid_material',
                f'详情有超长图（高/宽>2），平台弹出「长图分割」对话框：{split}，未提交',
                module='detail',
                item_failure=True,
            )
        crop = await page.evaluate(listing.IMG_CROP_JS)
        if crop:
            await self.shot('img_crop_dialog')
            raise DriverError(
                'invalid_material',
                f'选完详情图后弹出图片裁剪浮层（img-crop）：{crop}，未提交（按规则不裁剪素材）',
                module='detail',
                item_failure=True,
            )
        await self._wait(4)
        await self._guard()
        closed = await page.evaluate("() => !document.querySelector('[class*=\"select_image\"]')")
        count = await page.evaluate("() => document.querySelectorAll('#sell-field-descRepublicOfSell img').length")
        if not closed:
            await page.keyboard.press('Escape')
            raise RuntimeError('选择器确认后未关闭')
        self.log(14, f'详情模块现 {count} 图')
        return {'uploaded': n_upload, 'picked': clicked_n, 'module_imgs': count}

    def verified_keys(self):
        if not self.files:
            raise DriverError('invalid_material', '没有可上传的图片素材', module=self.module)
        done = load_ledger(self.ledger_path)
        ledger_keys: List[str] = []
        for name, source in zip(self.names, self.files):
            record = done.get(name)
            key = image_file_key(record.get('url')) if isinstance(record, dict) and record.get('via') == 'response' else None
            if not record or not key:
                raise DriverError('mismatch', '图片尚未预传成功，不能进入点取：' + name, module=self.module)
            if record.get('md5') != md5_of(source):
                raise DriverError('mismatch', '图片内容与预传台账 md5 不一致：' + name, module=self.module)
            ledger_keys.append(key)
        if len(ledger_keys) != len(self.files) or (self._expected_keys is not None and self._expected_keys != ledger_keys):
            raise DriverError('mismatch', '预期文件键与预传回执键不一致', module=self.module)
        return ledger_keys

    async def upload(self):
        self._expected_keys = self.verified_keys()
        self.out.mkdir(parents=True, exist_ok=True)
        if self.module == 'detail':
            folder = self.folder / '详情图'
            folder.mkdir(parents=True, exist_ok=True)
            for index, source in enumerate(self.files, 1):
                shutil.copyfile(source, folder / '{:03d}.jpg'.format(index))
            return await self.fill_detail()
        label, kind = IMAGE_CARDS[self.module]
        return await self._upload_card_images(label, self.files, kind)
