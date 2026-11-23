"""原生素材中心预传与同名副本查询；仅以 upload.api 上传回执（via='response' + fileKey）作为强依据。"""
import asyncio
import hashlib
import json
import random
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from toolbox.engine.driver import DriverError
from toolbox.materials.naming import FingerprintCache, fingerprint_digests
from toolbox.models import MODULE_ORDER

from .image_adapter import (
    IMAGE_CARDS,
    IMAGE_PREPARATION_MODULES,
    _image_info,
    _validate_sku_material,
    append_ledger,
    image_file_key,
    load_ledger,
    md5_of,
    own_data_path,
    validate_image_names,
)
from toolbox.drivers import page_ops as listing
from toolbox.materials.media_meta import image_code
from .page_ops import SUCAI_URL, FOLDER_NAME
from .image_search import QueryEvidence


ROOT_FOLDER_NAME = '全部图片'
MAX_RETRY_ROUNDS = 2
MAX_FILE_PAYLOAD_BYTES = 50 * 1024 * 1024
REJECT_CODE = 'PICTURE_NOT_SAFE'
CAPTCHA_JS = "() => !!document.querySelector('.baxia-dialog, .baxia-dialog-mask, #baxia-dialog-content')"


# 探查第 20 条允许的只读读取：不用猜图片卡 class，不翻页或点击图片。
# 首个有本模块文件名的祖先就是归属边界；边界不唯一时不能继续向上凑证据。
DUPLICATE_IMAGES_JS = r"""({prefix, names, searchScoped = false}) => {
    const escaped = prefix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const pattern = new RegExp('(?:^|[^A-Za-z0-9_.-])(' + escaped +
        '[0-9]+\\.jpg)(?![A-Za-z0-9_.-])', 'g');
    const wanted = new Set(names);
    const rows = [];
    const visible = el => !!el.getClientRects().length &&
        getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).display !== 'none';
    let scope = document;
    if (searchScoped) {
        const roots = Array.from(document.querySelectorAll('[class]')).filter(el => visible(el) &&
            Array.from(el.classList).some(c => c.startsWith('PicturesShow_PicturesShow_main__')));
        if (roots.length !== 1) return [];
        scope = roots[0];
    }
    for (const img of scope.querySelectorAll('img')) {
        if (searchScoped && !visible(img)) continue;
        for (let owner = img.parentElement;
             owner && owner !== scope && owner !== document.body && owner !== document.documentElement;
             owner = owner.parentElement) {
            if (searchScoped && !visible(owner)) break;
            const matches = Array.from((owner.innerText || '').matchAll(pattern), m => m[1]);
            if (!matches.length) continue;
            // 审核人 2026-11-12 依据探查第 20 条的原始数据修正：每张图片卡里除了缩略图，
            // 还有 4 个操作图标（地址形如 …_!!6000000006714-2-tps-72-72.png）。
            // 只把地址是 .jpg/.jpeg 的 img 当作候选缩略图（本工具上传的都是 JPEG）；
            // 卡内候选必须恰好一张，否则归属不清、不采用。
            const isPhoto = el => /\.jpe?g(?:[_?#]|$)/i.test(el.currentSrc || el.src || '');
            const photos = Array.from(owner.querySelectorAll('img')).filter(el =>
                isPhoto(el) && (!searchScoped || visible(el)));
            if (matches.length === 1 && wanted.has(matches[0]) &&
                photos.length === 1 && photos[0] === img) {
                rows.push({name: matches[0], src: img.currentSrc || img.src});
            }
            break;
        }
    }
    return rows;
}"""


def parse_body(text: Optional[str]) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def attribute_responses(names: List[str], events: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """把本轮 upload.api 请求结果归到文件名上。"""
    out: Dict[str, Dict[str, Any]] = {}
    for index, ev in enumerate(events):
        body = parse_body(ev.get('body'))
        obj = (body or {}).get('object') or {}
        if body and body.get('success') and obj.get('fileName') in names:
            out[obj['fileName']] = {
                'status': 'ok',
                'fileId': obj.get('fileId'),
                'url': obj.get('url'),
                'folderId': obj.get('folderId'),
                'pix': obj.get('pix'),
                'via': 'response',
            }
            continue
        if index >= len(names) or names[index] in out:
            continue
        if body and body.get('errorCode') == REJECT_CODE:
            out[names[index]] = {
                'status': 'rejected',
                'reason': f"{REJECT_CODE} {body.get('message', '')}".strip(),
            }
        else:
            why = ev.get('failure') or (body or {}).get('errorCode') or (body or {}).get('message') or '无响应'
            out[names[index]] = {'status': 'unconfirmed', 'reason': str(why)[:80]}
    for name in names:
        out.setdefault(name, {'status': 'unconfirmed', 'reason': '无请求'})
    return out


def _product_verdict(missing: Dict[str, str]) -> Tuple[str, str]:
    if not missing:
        return 'ready', ''
    rejected = [name for name, why in missing.items() if why.startswith(REJECT_CODE)]
    status = 'rejected' if rejected else 'fail'
    head = '平台拒收' if rejected else '没传上'
    names = sorted(missing)
    note = f'{head} {len(missing)} 张，跳过该链接：' + '、'.join(names[:6]) + ('…' if len(names) > 6 else '')
    return status, note


def _is_strong_record(record: Optional[Dict[str, Any]], expected_md5: str) -> Optional[str]:
    if not isinstance(record, dict):
        return None
    if record.get('status') != 'ok' or record.get('via') != 'response':
        return None
    if record.get('md5') != expected_md5:
        return None
    return image_file_key(record.get('url'))


class _SucaiUploader:
    """原生素材中心交互器：登录/风控/验证码守卫、安全监听清理、有界轮询。"""

    def __init__(self, page, staging_dir: Path, log, sleep=None):
        self.page = page
        self.staging_dir = Path(staging_dir) if staging_dir is not None else None
        self.log = log
        self._sleep_fn = sleep
        self.events: List[Dict[str, Any]] = []
        self.listening = False
        self._response_tasks = []
        self._module: Optional[str] = None
        self._folder_create_attempted = False
        page.on('request', self._on_req)
        page.on('requestfinished', self._on_request_finished)
        page.on('requestfailed', self._on_fail)

    async def _sleep(self, seconds: float):
        sleeper = self._sleep_fn if self._sleep_fn is not None else listing._sleep
        await sleeper(seconds)

    async def _nap(self, low: float, high: float):
        await self._sleep(random.uniform(low, high))

    def detach(self) -> None:
        remover = getattr(self.page, 'remove_listener', None)
        if not callable(remover):
            return
        for event_name, handler in (
            ('request', self._on_req),
            ('requestfinished', self._on_request_finished),
            ('requestfailed', self._on_fail),
        ):
            try:
                remover(event_name, handler)
            except Exception:
                pass

    def _on_req(self, r) -> None:
        if self.listening and getattr(r, 'method', None) == 'POST' and 'stream-upload.taobao.com/api/upload.api' in getattr(r, 'url', ''):
            match = re.search(r'folderId=(\d+)', r.url)
            self.events.append({'req': r, 'folderId': match.group(1) if match else None})

    def _on_request_finished(self, request) -> None:
        if not self.listening:
            return
        for event in self.events:
            if event['req'] is request and not event.get('reading'):
                event['reading'] = True
                self._response_tasks.append(asyncio.create_task(self._on_done(request, event)))
                break

    async def _on_done(self, request, event) -> None:
        try:
            response = await request.response()
            event['status'] = response.status if response else None
            event['body'] = await response.text() if response else None
        except Exception as exc:
            event['failure'] = ('读响应失败 ' + str(exc))[:80]
        event['done'] = True

    def _on_fail(self, r) -> None:
        for ev in self.events:
            if ev['req'] is r:
                ev['failure'] = getattr(r, 'failure', None) or 'failed'
                ev['done'] = True

    async def _safe_shot(self) -> None:
        if self.staging_dir is None:
            return
        try:
            self.staging_dir.mkdir(parents=True, exist_ok=True)
            shot_path = self.staging_dir / f'captcha_{int(time.time())}.png'
            await self.page.screenshot(path=str(shot_path))
        except Exception as exc:
            try:
                self.log('验证码截图失败（不覆盖人工介入原因）：' + str(exc))
            except Exception:
                pass

    async def guard(self, where: str) -> None:
        if await self.page.evaluate(CAPTCHA_JS):
            await self._safe_shot()
            raise DriverError('captcha', f'出现人机验证（{where}），整批停下，请人工处理后重跑', module=self._module)
        await listing.guard_page(self.page)
        if await listing.risk_widget_visible(self.page):
            await self._safe_shot()
            raise DriverError('captcha', '素材中心出现验证码或风控滑块，请人工处理，整批停止', module=self._module)

    async def click(self, loc) -> None:
        bx = await loc.bounding_box()
        if (not bx or bx.get('y', 0) < 0 or bx.get('y', 0) > 850) and hasattr(loc, 'scroll_into_view_if_needed'):
            await loc.scroll_into_view_if_needed()
            bx = await loc.bounding_box()
        if bx:
            await self.page.mouse.move(
                bx['x'] + bx['width'] / 2 + random.uniform(-4, 4),
                bx['y'] + bx['height'] / 2 + random.uniform(-3, 3),
                steps=random.randint(8, 16),
            )
        await self._nap(0.3, 0.9)
        await loc.click()

    async def open_home(self) -> None:
        for attempt in range(3):
            try:
                await self.page.goto(SUCAI_URL, wait_until='domcontentloaded', timeout=45000)
                break
            except Exception as exc:
                self.log(f'  素材中心打开失败（{type(exc).__name__}），{30 * (attempt + 1)}s 后重试')
                await self._sleep(30 * (attempt + 1))
        else:
            raise DriverError('timeout', '素材中心连续 3 次打不开（网络？）', module=self._module)
        await self._nap(7, 11)
        await self.guard('打开素材中心')

    async def close_dialogs(self) -> None:
        for _ in range(3):
            close_btn = self.page.locator('.next-dialog .next-dialog-close:visible').first
            if not await close_btn.count():
                return
            await self.click(close_btn)
            await self._nap(1, 2)

    async def _dialog_head(self, dlg) -> str:
        return ' '.join((await dlg.inner_text()).split('\n')[:4])

    async def _open_upload_dialog(self):
        page = self.page
        await self.click(page.locator('button', has_text='上传文件').first)
        await self._nap(2.5, 4)
        dlg = page.locator('.next-dialog', has_text='上传至').last
        if not await dlg.count():
            raise DriverError('deterministic', '上传弹窗没出现', module=self._module)
        return dlg

    async def _select_folder_option(self, dlg) -> bool:
        await self.click(dlg.locator('.next-select, [class*=select]').first)
        await self._nap(1.5, 2.5)
        opt = self.page.locator('.next-overlay-wrapper.opened').get_by_text(FOLDER_NAME, exact=True).last
        if not await opt.count():
            return False
        await self.click(opt)
        await self._nap(1.2, 2.2)
        return True

    async def _create_root_folder(self, dlg):
        """在确认处于根目录「全部图片」的前提下，自动新建根目录文件夹「自动上架」并选中。"""
        page = self.page
        await page.keyboard.press('Escape')
        await self._nap(0.5, 1.0)
        dlg = page.locator('.next-dialog', has_text='上传至').last
        if not await dlg.count():
            dlg = await self._open_upload_dialog()
        head = await self._dialog_head(dlg)
        if FOLDER_NAME in head:
            return dlg
        if ROOT_FOLDER_NAME not in head:
            raise DriverError(
                'deterministic',
                f'当前「上传至」不在根目录「{ROOT_FOLDER_NAME}」，拒绝自动新建「{FOLDER_NAME}」以免建错层级',
                module=self._module,
            )
        new_btn = dlg.locator('button', has_text='新建文件夹').first
        if not await new_btn.count():
            raise DriverError(
                'deterministic',
                f'「上传至」下拉里没有「{FOLDER_NAME}」，且未找到「新建文件夹」按钮',
                module=self._module,
            )
        self.log(f'  未找到「{FOLDER_NAME}」文件夹，自动在根目录「{ROOT_FOLDER_NAME}」下新建')
        await self.click(new_btn)
        await self._nap(1.2, 2.2)
        await self.guard('打开新建文件夹')
        create_dlg = page.locator('.next-dialog', has_text='新文件夹名称').last
        if not await create_dlg.count():
            raise DriverError(
                'deterministic',
                f'点击「新建文件夹」后弹窗未出现，无法自动创建「{FOLDER_NAME}」',
                module=self._module,
            )
        if ROOT_FOLDER_NAME not in await create_dlg.inner_text():
            raise DriverError(
                'deterministic',
                f'新建文件夹上级目录不是「{ROOT_FOLDER_NAME}」，停止自动创建「{FOLDER_NAME}」',
                module=self._module,
            )
        name_input = create_dlg.locator(
            'input:not([type="hidden"]):not([type="file"]):not([type="checkbox"]):not([type="radio"]):not([role="combobox"]):visible'
        ).last
        if not await name_input.count():
            raise DriverError(
                'deterministic',
                f'新建文件夹弹窗未找到名称输入框，无法自动创建「{FOLDER_NAME}」',
                module=self._module,
            )
        await self.click(name_input)
        await self._nap(0.2, 0.5)
        await page.keyboard.press('ControlOrMeta+a')
        await page.keyboard.press('Backspace')
        for ch in FOLDER_NAME:
            await page.keyboard.type(ch)
            await self._nap(0.08, 0.22)
        await self._nap(0.4, 0.8)
        if hasattr(name_input, 'input_value') and (await name_input.input_value()).strip() != FOLDER_NAME:
            raise DriverError(
                'deterministic',
                f'新建文件夹名称未正确填入「{FOLDER_NAME}」，停止自动创建',
                module=self._module,
            )
        confirm_btn = create_dlg.locator('button', has_text='确定').first
        if not await confirm_btn.count():
            raise DriverError(
                'deterministic',
                f'新建文件夹弹窗未找到「确定」按钮，无法自动创建「{FOLDER_NAME}」',
                module=self._module,
            )
        await self.click(confirm_btn)
        await self._nap(2.0, 3.2)
        await self.guard('确认新建文件夹')
        if await page.locator('.next-dialog:visible', has_text='新文件夹名称').count():
            raise DriverError(
                'deterministic',
                f'自动创建文件夹「{FOLDER_NAME}」未完成（新建弹窗未关闭），停止上传',
                module=self._module,
            )
        dlg = page.locator('.next-dialog', has_text='上传至').last
        if await dlg.count():
            if FOLDER_NAME in await self._dialog_head(dlg):
                return dlg
            if await self._select_folder_option(dlg):
                return dlg
            await page.keyboard.press('Escape')
            await self._nap(0.4, 0.8)
        await self.close_dialogs()
        await self.open_home()
        dlg = await self._open_upload_dialog()
        if FOLDER_NAME not in await self._dialog_head(dlg):
            if not await self._select_folder_option(dlg):
                raise DriverError(
                    'deterministic',
                    f'自动新建文件夹「{FOLDER_NAME}」后，「上传至」下拉里仍没有「{FOLDER_NAME}」，停止上传',
                    module=self._module,
                )
        return dlg

    async def _ensure_upload_folder(self, dlg):
        if FOLDER_NAME not in await self._dialog_head(dlg):
            if not await self._select_folder_option(dlg):
                if self._folder_create_attempted:
                    raise DriverError(
                        'deterministic',
                        f'已尝试自动新建文件夹「{FOLDER_NAME}」，但「上传至」下拉里仍没有「{FOLDER_NAME}」，停止上传',
                        module=self._module,
                    )
                self._folder_create_attempted = True
                dlg = await self._create_root_folder(dlg)
            if FOLDER_NAME not in await self._dialog_head(dlg):
                raise DriverError('deterministic', f'「上传至」没切到「{FOLDER_NAME}」，不往别处传', module=self._module)
        return dlg

    async def upload_round(self, names, build_payloads, record_responses) -> List[Dict[str, Any]]:
        """开弹窗 → 上传至「自动上架」（缺失时自动在根目录新建并核对选中）→ 放入 files → 等请求全部结束。"""
        await self.close_dialogs()
        dlg = await self._open_upload_dialog()
        dlg = await self._ensure_upload_folder(dlg)
        await self._nap(1, 2.5)
        payloads = build_payloads()
        self.events, self._response_tasks, self.listening = [], [], True
        upload_error = None
        try:
            await dlg.locator('input[type=file]').first.set_input_files(payloads)
            t0 = last_new = time.monotonic()
            seen = 0
            ticks = 0
            idle_ticks = 0
            max_ticks = 60 + 3 * len(names)
            while True:
                await self._sleep(1)
                ticks += 1
                await self.guard('上传中')
                if len(self.events) != seen:
                    seen, last_new = len(self.events), time.monotonic()
                    idle_ticks = 0
                else:
                    idle_ticks += 1
                all_done = all(ev.get('done') for ev in self.events)
                if all_done and seen >= len(names):
                    break
                if all_done and (idle_ticks > 15 or time.monotonic() - last_new > 15):
                    break
                if ticks > max_ticks or time.monotonic() - t0 > max_ticks:
                    self.log(f'  上传超时：请求 {seen}/{len(names)}')
                    break
        except BaseException as exc:
            upload_error = exc
            raise
        finally:
            self.listening = False
            # Drain bodies of requestfinished events already observed for this batch.
            active = [task for task in self._response_tasks if not task.done()]
            if active:
                _, unfinished = await asyncio.wait(active, timeout=2)
                for task in unfinished:
                    task.cancel()
                if unfinished:
                    await asyncio.gather(*unfinished, return_exceptions=True)
            try:
                result = record_responses(names, payloads, self.events)
            except Exception:
                if upload_error is None:
                    raise
        await self._nap(1.5, 3)
        await self.close_dialogs()
        return result

    async def search_names(self, word: str, *, close_dialogs=True) -> str:
        """素材中心按名字只读查询，用于同名副本排查。"""
        page = self.page
        if close_dialogs:
            await self.close_dialogs()
        box = page.locator('input[placeholder*="搜索图片和文件夹"]').first
        await self.click(box)
        await self._nap(0.3, 0.7)
        await page.keyboard.press('ControlOrMeta+a')
        await page.keyboard.press('Backspace')
        for ch in word:
            await page.keyboard.type(ch)
            await self._nap(0.08, 0.22)
        await self._nap(0.4, 0.9)
        await page.keyboard.press('Enter')
        await self._nap(4, 6)
        await self.guard('搜索')
        return await page.evaluate("() => document.body.innerText")


class ImagePreuploader:
    def __init__(self, ledger_path, staging_dir, log=None, sleep=None, *, uploaded_receipts=None):
        self.ledger_path = own_data_path(ledger_path)
        self.staging_dir = own_data_path(staging_dir)
        self.log = log or (lambda message: None)
        self._sleep = sleep
        self.uploaded_receipts = uploaded_receipts if uploaded_receipts is not None else set()

    async def confirms_missing(self, page, module, name):
        """Require a successful exact query from the independent material center."""
        up = _SucaiUploader(page, self.staging_dir, self.log, sleep=self._sleep)
        up._module = module
        try:
            await up.open_home()
            stem = name.rsplit('.', 1)[0]
            with QueryEvidence(page, page.main_frame, stem) as evidence:
                await up.search_names(stem)
                return await evidence.total() == 0
        finally:
            up.detach()

    async def lookup_duplicates(self, page, item_id, module, material):
        """本模块只搜一次，只用当前可见结果作证；不读写台账，不上传或翻页。"""
        names = validate_image_names(item_id, module, material)
        prefix = names[0].rsplit('_', 1)[0] + '_'
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        up = _SucaiUploader(page, self.staging_dir, self.log, sleep=self._sleep)
        up._module = module
        try:
            await up.open_home()
            await up.search_names(prefix)
            rows = await page.evaluate(DUPLICATE_IMAGES_JS, {'prefix': prefix, 'names': names})
            await up.guard('读取同名副本后')
        finally:
            up.detach()
        result = {name: [] for name in names}
        for row in rows or []:
            if not isinstance(row, dict) or row.get('name') not in result:
                continue
            key = image_file_key(row.get('src'))
            if key is not None and key not in result[row['name']]:
                result[row['name']].append(key)
        return result

    def _plan(self, item_id, module, material, done, *, force_names=None):
        def changed():
            return DriverError('material_changed', '图片内容或命名与预检不一致，请重新预检',
                               module=module, item_failure=True)

        if not isinstance(material.payload, dict) or not material.files:
            raise DriverError('invalid_material', '图片预检数据不完整', module=module)
        digests = material.payload.get('file_sha256s')
        precheck_names = material.payload.get('names')
        ordered, planned = [], []
        try:
            for source in material.files:
                source = Path(source)
                sha, md5, size = hashlib.sha256(), hashlib.md5(), 0
                signature = FingerprintCache._signature(source)
                with source.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        sha.update(chunk)
                        md5.update(chunk)
                        size += len(chunk)
                if FingerprintCache._signature(source) != signature or size != signature[0]:
                    raise changed()
                ordered.append((source.name, sha.hexdigest()))
                planned.append({'src': source, 'sha256': sha.hexdigest(), 'md5': md5.hexdigest(), 'size': size})
        except OSError as exc:
            raise changed() from exc
        actual = [digest for _, digest in ordered]
        if (digests is not None and digests != actual or
                digests is None and fingerprint_digests(ordered) != material.fingerprint):
            raise changed()
        if precheck_names is not None and (not isinstance(precheck_names, list) or
                len(precheck_names) != len(actual) or any(
                not isinstance(name, str) or Path(name).stem.rsplit('_', 1)[-1] != digest[:8]
                for name, digest in zip(precheck_names, actual))):
            raise changed()
        names = validate_image_names(item_id, module, material)
        kind = {'detail': 'detail', 'sku_images': 'sku'}.get(module)
        if kind is None:
            kind = IMAGE_CARDS[module][1]
        forced = set(force_names) if force_names else set()
        items, todo, have, conflicts = [], [], [], []
        for name, item in zip(names, planned):
            item.update(name=name, kind=kind)
            items.append(item)
            previous = done.get(name)
            if previous is not None and previous.get('md5') != item['md5']:
                conflicts.append(item)
            elif name in forced or not _is_strong_record(previous, item['md5']):
                if item['size'] > MAX_FILE_PAYLOAD_BYTES:
                    raise DriverError('invalid_material', f'{name} 超过单张交付上限 50 MiB', module=module)
                todo.append(item)
            else:
                have.append(item)
        if module == 'sku_images':
            # MD5 读取期间源文件也可能改变，不能把旧指纹与新内容装成上传计划。
            _validate_sku_material(material)
        if conflicts:
            raise DriverError(
                'deterministic',
                '同名图片内容与预传台账 md5 不一致：' + '、'.join(item['name'] for item in conflicts),
                module=module,
                item_failure=True,
            )
        return {
            'product': item_id,
            'module': module,
            'code': image_code(_image_info(item_id, material)),
            'items': items,
            'todo': todo,
            'have': have,
            'require_response': bool(forced),
        }

    def _build_plans(self, item_id, materials, *, force_names=None):
        done = load_ledger(self.ledger_path)
        plans = [
            (module, self._plan(item_id, module, materials[module], done, force_names=force_names))
            for module in MODULE_ORDER
            if module in materials and module in IMAGE_PREPARATION_MODULES
        ]
        return done, plans

    def needs_upload(self, item_id, materials, *, force_names=None) -> bool:
        _, plans = self._build_plans(item_id, materials, force_names=force_names)
        return any(plan['todo'] for _, plan in plans)

    def cached_keys(self, item_id, materials) -> Dict[str, List[str]]:
        done, plans = self._build_plans(item_id, materials)
        keys: Dict[str, List[str]] = {}
        for module, plan in plans:
            keys[module] = []
            for item in plan['items']:
                key = _is_strong_record(done.get(item['name']), item['md5'])
                if not key:
                    raise DriverError('invalid_material', '缺少可核对的上传响应，需先预传：' + item['name'], module=module)
                keys[module].append(key)
        return keys

    def response_keys(self, item_id, module, material) -> List[str]:
        """页面替换所需的强身份；绝不接收 via='search' 或未知来源记录。"""
        done = load_ledger(self.ledger_path)
        plan = self._plan(item_id, module, material, done)
        keys: List[str] = []
        for item in plan['items']:
            key = _is_strong_record(done.get(item['name']), item['md5'])
            if not key:
                raise DriverError('invalid_material', '缺少可核对的上传响应，不进入 SKU 编辑：' + item['name'], module=module)
            keys.append(key)
        return keys

    def _payloads(self, stage, names, by_name, plan):
        payloads = []
        for name in names:
            item = by_name[name]
            try:
                with (stage / name).open('rb') as stream:
                    raw = stream.read(item['size'] + 1)
            except OSError:
                raw = b''
            if (len(raw) != item['size'] or hashlib.sha256(raw).hexdigest() != item['sha256']
                    or hashlib.md5(raw).hexdigest() != item['md5']):
                raise DriverError('material_changed', f'上传副本内容已变化：{name}',
                                  module=plan['module'], item_failure=True)
            payloads.append({'name': name, 'mimeType': 'image/jpeg', 'buffer': raw})
        return payloads

    def _record_batch(self, names, payloads, events, by_name, plan, responses):
        results = attribute_responses(names, events)
        invalid = []
        for payload in payloads:
            name = payload['name']
            receipt = results[name]
            if receipt['status'] != 'ok':
                continue
            key = image_file_key(receipt.get('url'))
            if receipt.get('via') != 'response' or not key:
                invalid.append(name)
                continue
            raw = payload['buffer']
            item = by_name[name]
            append_ledger({
                'type': 'file', 'name': name, 'product': plan['product'],
                'kind': item['kind'], 'src': str(item['src']), 'status': 'ok',
                'md5': hashlib.md5(raw).hexdigest(), 'size': len(raw),
                **{k: receipt.get(k) for k in ('fileId', 'url', 'folderId', 'pix', 'via')},
            }, self.ledger_path)
            self.uploaded_receipts.add((plan['product'], name, key))
            responses[name] = receipt
        if invalid:
            raise DriverError('mismatch', '预传响应缺少可识别的文件键：' + '、'.join(invalid),
                              module=plan['module'])
        return results

    async def _upload_module(self, up: _SucaiUploader, plan: Dict[str, Any]) -> Dict[str, Any]:
        stage = self.staging_dir / plan['code']
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True, exist_ok=True)
        by_name = {item['name']: item for item in plan['todo']}
        for item in plan['todo']:
            try:
                shutil.copyfile(item['src'], stage / item['name'])
            except OSError as exc:
                raise DriverError('material_changed', '无法读取计划中的源图：' + item['name'],
                                  module=plan['module'], item_failure=True) from exc
        pending = [item['name'] for item in plan['todo']]
        last_why: Dict[str, str] = {}
        rounds = 0
        responses: Dict[str, Dict[str, Any]] = {}
        require_response = plan.get('require_response', False)
        max_rounds = 0 if require_response else MAX_RETRY_ROUNDS
        while pending and rounds <= max_rounds:
            if rounds:
                await up._nap(20, 40)
            self.log(f'  第 {rounds + 1} 轮：放入 {len(pending)} 张')
            t0 = time.monotonic()
            res = {}
            batch, size = [], 0
            batches = []
            for name in pending:
                file_size = by_name[name]['size']
                if batch and size + file_size > MAX_FILE_PAYLOAD_BYTES:
                    batches.append(batch)
                    batch, size = [], 0
                batch.append(name)
                size += file_size
            batches.append(batch)
            for index, names in enumerate(batches):
                if index:
                    await up._nap(5, 15)
                res.update(await up.upload_round(names, lambda: self._payloads(stage, names, by_name, plan),
                                                 lambda names, payloads, events: self._record_batch(
                                                     names, payloads, events, by_name, plan, responses)))
            ok = [name for name in pending if res[name]['status'] == 'ok']
            rest = [name for name in pending if res[name]['status'] != 'ok']
            for name in rest:
                last_why[name] = res[name].get('reason', '')
            self.log(
                f'  第 {rounds + 1} 轮：成功 {len(ok)}，未确认 {len(rest)}（{time.monotonic() - t0:.0f}s）'
                + (f' 例：{rest[0]} {last_why[rest[0]]}' if rest else '')
            )
            pending = rest
            rounds += 1
        status, note = _product_verdict({name: last_why.get(name, '') for name in pending})
        result: Dict[str, Any] = {'status': status, 'note': note, 'missing': pending, 'rounds': rounds}
        if require_response:
            result['responses'] = responses
        return result

    async def prepare(self, page, item_id, materials, *, force_names: Optional[Iterable[str]] = None) -> Dict[str, List[str]]:
        done, plans = self._build_plans(item_id, materials, force_names=force_names)
        if not plans:
            return {}
        upload_plans = [(module, plan) for module, plan in plans if plan['todo']]
        if upload_plans:
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            self.staging_dir.mkdir(parents=True, exist_ok=True)
            up = _SucaiUploader(page, self.staging_dir, self.log, sleep=self._sleep)
            up._module = upload_plans[0][0]
            try:
                await up.open_home()
                for index, (current, plan) in enumerate(upload_plans):
                    up._module = current
                    if current == 'sku_images':
                        _validate_sku_material(materials[current])
                    result = await self._upload_module(up, plan)
                    if current == 'sku_images':
                        _validate_sku_material(materials[current])
                    append_ledger(
                        {
                            'type': 'product',
                            'product': item_id,
                            'module': current,
                            'code': plan['code'],
                            'total': len(plan['items']),
                            **result,
                        },
                        self.ledger_path,
                    )
                    if result.get('status') != 'ready' or result.get('missing'):
                        raise DriverError(
                            'deterministic',
                            '图片预传未全部成功：' + (result.get('note') or str(result)),
                            module=current,
                            item_failure=result.get('status') == 'rejected',
                        )
                    if plan.get('require_response'):
                        receipts = result.get('responses', {})
                        plan['responses'] = receipts
                        for item in plan['todo']:
                            receipt = receipts.get(item['name'], {})
                            if receipt.get('via') != 'response' or not image_file_key(receipt.get('url')):
                                raise DriverError('deterministic', '补传缺少本次上传回执：' + item['name'], module=current)
                    if index + 1 < len(upload_plans):
                        await up._nap(5, 15)
            finally:
                up.detach()

        done = load_ledger(self.ledger_path)
        keys: Dict[str, List[str]] = {}
        for module, plan in plans:
            if module == 'sku_images':
                _validate_sku_material(materials[module])
            keys[module] = []
            for item in plan['items']:
                record = done.get(item['name'])
                if record is None or record.get('md5') != item['md5']:
                    raise DriverError('deterministic', '预传成功记录缺失或 md5 不一致：' + item['name'], module=module)
                key = _is_strong_record(record, item['md5'])
                receipt = plan.get('responses', {}).get(item['name'])
                if receipt and (record.get('via') != 'response' or key != image_file_key(receipt.get('url'))):
                    raise DriverError('deterministic', '补传台账与本次响应不一致：' + item['name'], module=module)
                if not key:
                    raise DriverError('mismatch', '预传响应缺少可识别的文件键，不能核对：' + item['name'], module=module)
                keys[module].append(key)
        return keys
