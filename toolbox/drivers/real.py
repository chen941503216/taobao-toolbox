"""按宝贝 ID 操作编辑副本；SKU 颜色图及视频可按用户授权提交。

页面操作来自旧实现或已记录的真实页面探查。
提交权限与真实验证证据分开；导入和构造不启动浏览器。
"""
import functools
import hashlib
from io import BytesIO
import json
import random
import time
from pathlib import Path
from uuid import uuid4

from PIL import Image

from toolbox.compat import sanitize, setup_legacy_paths
from toolbox.core.paths import data_dir, size_chart_template_path
from toolbox.core.validation import validate_item_id
from toolbox.engine.driver import ATTENTION_KINDS, DriverError
from toolbox.models import MODULE_ORDER
from toolbox.materials.naming import fingerprint_files

setup_legacy_paths()
from sizechart.parse_chart import Chart
from sizechart.xls_surgery import validate_chart, write_surgery
from uploader.states import (LoginExpiredError, ProductNotFoundError,
                             TemplateRejectedError, UploadError)
from uploader.verification import FORM_READER, product_id
from task_runner.executor_base import AttentionRequired
from task_runner.executors.taobao_list_real import (
    EDIT_URL, guard_page, risk_widget_visible, required_fields_from_errors,
    sniff_image,
)
from task_runner.executors.taobao_video import VIDEO_BLOCK
from .size_chart_verification import pending_result, confirm_saved, verify_filled, read_save_proof
from .size_chart_upload import bind_chart_to_page, validate_upload_chart
from .image_adapter import (IMAGE_CARDS, IMAGE_MODULES, ImagePublisherAdapter,
                            IMAGE_PREPARATION_MODULES, image_file_key, original_image_url,
                            own_data_path, validate_image_names)
from .preupload_adapter import ImagePreuploader
from .sku_adapter import SkuImageAdapter
from .video_adapter import VideoAdapter
from .video_material import prepare_video_material


MEDIA_MODULES = IMAGE_PREPARATION_MODULES | frozenset(('video',))

VALIDATION_TEXT_JS = r"""({excludeSelectors = [], excludeCardLabels = []} = {}) => { // toolbox-validation-text
    const root = document.documentElement && document.documentElement.querySelector('body');
    if (!root) return '';
    const norm = s => (s || '').replace(/[*\s]/g, '');
    const skipLabels = new Set(excludeCardLabels);
    const visible = el => {
        for (let cur = el; cur && cur.nodeType === 1; cur = cur.parentElement) {
            const st = getComputedStyle(cur);
            if (st.display === 'none' || st.visibility === 'hidden') return false;
        }
        return el.getClientRects().length > 0;
    };
    const excluded = el => {
        if (el.closest('script,style,noscript,template,input,textarea,select,option,[contenteditable="true"]')) {
            return true;
        }
        for (const sel of excludeSelectors) {
            try { if (el.closest(sel)) return true; } catch (e) {}
        }
        if (skipLabels.size) {
            const wrap = el.closest('.sell-component-info-wrapper-wrap');
            if (wrap) {
                const lab = wrap.querySelector('.sell-component-info-wrapper-label');
                if (lab && skipLabels.has(norm(lab.textContent))) return true;
            }
        }
        return false;
    };
    const blockOf = el => {
        let cur = el;
        while (cur && cur !== root) {
            const disp = getComputedStyle(cur).display;
            if (disp && !disp.startsWith('inline') && disp !== 'contents') return cur;
            cur = cur.parentElement;
        }
        return root;
    };
    const groups = new Map();
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
        const text = node.nodeValue;
        if (!text || !text.trim()) continue;
        const el = node.parentElement;
        if (!el || excluded(el) || !visible(el)) continue;
        const block = blockOf(el);
        if (!groups.has(block)) groups.set(block, []);
        groups.get(block).push(text);
    }
    const lines = [];
    for (const parts of groups.values()) {
        const line = parts.join('').replace(/\s+/g, ' ').trim();
        if (line) lines.push(line);
    }
    return lines.join('\n');
}"""


def map_error(exc):
    """映射已有证据，不猜账号异常页到底是错账号还是链接被删除。"""
    if isinstance(exc, DriverError):
        return exc
    message = sanitize(str(exc))
    if isinstance(exc, AttentionRequired):
        kind = {'risk_control': 'slider'}.get(exc.kind, exc.kind)
        if '当前登录账号发生变化' in str(exc):
            kind = 'account_mismatch'
        return DriverError(kind, message)
    if isinstance(exc, LoginExpiredError):
        return DriverError('login_expired', message)
    if isinstance(exc, ProductNotFoundError):
        return DriverError('missing_item', message)
    if isinstance(exc, TemplateRejectedError):
        return DriverError('template_rejected', message)
    if isinstance(exc, TimeoutError) or type(exc).__name__ == 'TimeoutError':
        return DriverError('timeout', message)
    return DriverError('add_failed', message)


def operation(fn):
    @functools.wraps(fn)
    async def wrapped(*args, **kwargs):
        try:
            result = await fn(*args, **kwargs)
            if fn.__name__ == 'confirm_saved' and result == 'failed' and args[0]._has_media_expectations():
                raise DriverError('save_failed', '平台明确提示保存失败；本次不再提交')
            return result
        except Exception as exc:
            driver = args[0]
            module = getattr(exc, 'module', None) or (
                args[1] if len(args) > 1 and isinstance(args[1], str) and args[1] in MEDIA_MODULES else None
            )
            error = map_error(exc)
            if error.module is None and module is not None:
                error.module = module
            if module in MEDIA_MODULES or driver._preuploaded_keys or driver._has_media_expectations():
                error = await driver._image_failure(error, fn.__name__, module=module)
            if error is exc:
                raise
            raise error from exc
    return wrapped


async def wait_publish_ready(page, clock=time.monotonic):
    """只读等待；来源 taobao_flow._open_publish_and_upload 的 90s/1500ms 循环。"""
    deadline = clock() + 90
    while clock() < deadline:
        url = page.url or ''
        if 'publish.htm' in url or 'edit.htm' in url:
            break
        await page.wait_for_timeout(1500)
    else:
        raise DriverError('timeout', '90 秒内未跳转到发布/编辑页')
    # 历史来源（H2 已退役）：sizechart-tool/uploader/taobao_flow.py::_open_publish_and_upload。
    await page.wait_for_load_state('domcontentloaded')


class RealDriver:
    is_fake = False
    supports_edit_preflight = True
    implemented_modules = frozenset(('size_chart',)) | MEDIA_MODULES

    def __init__(self, session=None, *, output_dir=None, status_callback=None,
                 clock=time.monotonic, random_uniform=random.uniform, template_path=None):
        # 配置错误在创建会话或打开任何页面之前暴露。
        self.template_path = size_chart_template_path(template_path)
        if session is None:
            from toolbox.core.browser import BrowserSession
            session = BrowserSession(status_callback=status_callback)
        self.session = session
        self.output_dir = Path(output_dir) if output_dir is not None else data_dir() / 'size-chart-uploads'
        self.status_callback = status_callback
        self.clock = clock
        self.random_uniform = random_uniform
        self.page = None
        self.item_id = ''
        self.shop_name = ''
        self.expected_chart = None
        self.pending = None
        self.upload_path = ''
        self._submitted = False
        self._submit_prepared = False
        self._submit_button = None
        self._smart_discount = None
        self._guides_cleared = False
        self._before_errors = set()
        self.notes = []
        self.expected_image_keys = {}
        self._image_fingerprints = {}
        self._long_image_source = None
        self._old_image_keys = {}
        self.preupload_ledger_path = self.output_dir / 'preupload_ledger.jsonl'
        self.session_uploaded_receipts = set()
        self._material_recovery_available = True
        self.run_directory = self.output_dir / 'runs' / uuid4().hex
        self._preuploaded_keys = {}
        self._prepared_image_fingerprints = {}
        self._prepared_images = {}
        self._preupload_page = None
        self._duplicate_page = None
        self._duplicate_keys = {}
        self._sku_adapter_instance = None
        self._video_adapter_instance = None
        self._sku_baseline = None
        self._sku_expected = None
        self._sku_fingerprint = None
        self._video_prepared = None
        self._video_expected = None
        self._video_fingerprint = None
        self.video_ledger_path = self.output_dir / 'video_upload_ledger.jsonl'

    def set_run_directory(self, path):
        """由引擎指定本次运行目录；台账跨运行保留，截图和暂存按运行隔离。"""
        self.run_directory = own_data_path(path)
        self.session_uploaded_receipts.clear()

    def preparation_uses_page(self, materials):
        return any(module in IMAGE_PREPARATION_MODULES for module in materials)

    def _has_media_expectations(self):
        return bool(self.expected_image_keys or self._sku_expected or self._video_expected)

    async def _guard_media_page(self):
        """新适配器每次动作前核对账号、URL 和风控，不沿用开页时身份。"""
        self._target()
        await self._guard()
        expected = (getattr(getattr(self.session, 'settings', None), 'expected_shop_name', None)
                    or self.shop_name or '').strip()
        current = await self.read_shop_name(timeout_ms=2000)
        if not expected or not current or current != expected:
            raise DriverError('account_mismatch', '店铺身份无法核对或已变化，停止整批')
        self._target()

    async def _guard_image_picker(self):
        expected = (getattr(getattr(self.session, 'settings', None), 'expected_shop_name', None)
                    or self.shop_name or '').strip()
        if expected:
            await self._guard_media_page()
        else:
            self._target()
            await self._guard()

    def _sku_adapter(self):
        if self._sku_adapter_instance is None:
            self._sku_adapter_instance = SkuImageAdapter(
                self.page, self.item_id, guard=self._guard_media_page, log=self._say,
                recent=self._uploaded_this_run,
                confirm_missing=lambda name, key: self._confirm_image_missing('sku_images', name, key))
        return self._sku_adapter_instance

    def _video_adapter(self):
        if self._video_adapter_instance is None:
            self._video_adapter_instance = VideoAdapter(
                self.page, self.item_id, guard=self._guard_media_page, log=self._say,
                ledger_path=self.video_ledger_path, output_dir=self.run_directory / 'videos')
        return self._video_adapter_instance

    async def _image_failure(self, error, action, module=None, page=None):
        """先保留原错误，再尽力截图；截图失败绝不覆盖人工介入或原失败。"""
        error = map_error(error)
        if error.screenshot_path:
            return error
        page = page if page is not None else self.page
        if page is None:
            return error
        target = self.run_directory / 'shots' / self.item_id / '{}-{}-{}.png'.format(
            module or 'images', action, uuid4().hex)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(target))
        except Exception:
            # 原因/错误类型原样保留；此备注仅用于说明缺少截图，不冒充留证成功。
            try:
                self._say('图片失败截图未能保存；原错误：' + str(error))
            except Exception:
                pass
        else:
            error.screenshot_path = str(target)
            error.args = (str(error) + '；截图：' + str(target),)
        if error.module is None:
            error.module = module
        return error

    async def _guard_image_page(self, page):
        await guard_page(page)
        if await risk_widget_visible(page):
            raise DriverError('captcha', '页面或 iframe 出现验证码/风控元素：请人工处理后继续')

    async def _prepare_materials_impl(self, task, materials, *, force_names=None):
        """删图前在同一会话的新标签页预传；强缓存命中直接复用，不额外开页搜库。"""
        same_unmutated_edit = (
            not force_names
            and self.page is not None
            and self.item_id == task.item_id
            and not self._submitted
            and self.expected_chart is None
            and not self._has_media_expectations()
        )
        if ((not same_unmutated_edit and self.page is not None)
                or self._preupload_page is not None
                or self._duplicate_page is not None):
            raise DriverError('attention', '上一张操作页尚未关闭，停止准备素材')
        await self.validate_materials(task, {m: value for m, value in materials.items() if m in MEDIA_MODULES})
        self._long_image_source = None
        if any(module in MEDIA_MODULES for module in materials):
            self.item_id = task.item_id
            self._submitted = False
        self._video_prepared = (prepare_video_material(task, materials['video'])
                                if 'video' in materials else None)
        self._sku_expected = self._sku_baseline = self._sku_fingerprint = None
        self._video_expected = self._video_fingerprint = None
        images = {module: material for module, material in materials.items() if module in IMAGE_PREPARATION_MODULES}
        if not images:
            self._preuploaded_keys = {}
            self._prepared_image_fingerprints = {}
            self._prepared_images = {}
            self.expected_image_keys = {}
            self._image_fingerprints = {}
            return
        self.expected_image_keys = {}
        self._image_fingerprints = {}
        self._preuploaded_keys = {}
        self._prepared_image_fingerprints = {}
        self._prepared_images = {}
        self._duplicate_keys = {}
        # 构造适配器先验证独立路径，不能因环境变量或默认参数读写 scripts 台账。
        uploader = ImagePreuploader(self.preupload_ledger_path,
                                   self.run_directory / 'preupload-staging' / uuid4().hex,
                                   log=self._say, uploaded_receipts=self.session_uploaded_receipts)
        if not force_names:
            needs_upload = getattr(uploader, 'needs_upload', None)
            if callable(needs_upload):
                try:
                    must_upload = needs_upload(task.item_id, images)
                    if not must_upload:
                        keys = uploader.cached_keys(task.item_id, images)
                        if 'sku_images' in images:
                            keys['sku_images'] = uploader.response_keys(task.item_id, 'sku_images', images['sku_images'])
                        self._preuploaded_keys = keys
                        self._prepared_image_fingerprints = {m: value.fingerprint for m, value in images.items()}
                        self._prepared_images = dict(images)
                        return
                except Exception as exc:
                    failure = await self._image_failure(
                        exc, 'prepare_materials', module=getattr(exc, 'module', None), page=self.page,
                    )
                    raise failure from exc
        failure = None
        try:
            self._preupload_page = await self.session.new_page()
            await self.session.ensure_login(self._preupload_page)
            await self._guard_image_page(self._preupload_page)
            if force_names:
                keys = await uploader.prepare(self._preupload_page, task.item_id, images, force_names=force_names)
            else:
                keys = await uploader.prepare(self._preupload_page, task.item_id, images)
            if 'sku_images' in images:
                keys['sku_images'] = uploader.response_keys(task.item_id, 'sku_images', images['sku_images'])
            await self._guard_image_page(self._preupload_page)
            self._preuploaded_keys = keys
            self._prepared_image_fingerprints = {m: value.fingerprint for m, value in images.items()}
            self._prepared_images = dict(images)
        except Exception as exc:
            failure = await self._image_failure(exc, 'prepare_materials',
                                                module=getattr(exc, 'module', None), page=self._preupload_page)
        finally:
            if self._preupload_page is not None:
                try:
                    await self._preupload_page.close()
                except Exception as exc:
                    if failure is None:
                        failure = await self._image_failure(
                            DriverError('attention', '预传标签页关闭失败，请人工确认后继续：' + str(exc)),
                            'close_preupload', page=self._preupload_page)
                    else:
                        # 双重失败仍须停批，不能把未关闭的平台页留到下一链接才发现。
                        # 已识别的验证码/登录失效优先保留其种类，原失败原因和截图均保留。
                        failure = DriverError(
                            failure.kind if failure.kind in ATTENTION_KINDS else 'attention',
                            str(failure) + '；预传标签页关闭失败，请人工确认后继续：' + str(exc),
                            failure.screenshot_path, module=failure.module)
                else:
                    self._preupload_page = None
        if failure is not None:
            self._preuploaded_keys = {}
            self._prepared_image_fingerprints = {}
            self._prepared_images = {}
            raise failure

    async def prepare_materials(self, task, materials):
        return await self._prepare_materials_impl(task, materials)

    async def recover_missing_materials(self, task, materials, missing_names):
        if self.page is not None or self._preupload_page is not None or self._duplicate_page is not None:
            raise DriverError('attention', '上一张操作页尚未关闭，停止补传素材')
        if self._submitted:
            raise DriverError('unknown', '当前链接已提交，禁止补传')
        return await self._prepare_materials_impl(task, materials, force_names=list(missing_names))

    async def validate_materials(self, task, materials):
        """仅本地检查审核数据和图片，先于任何开页或删除。"""
        for module, material in materials.items():
            self._module(module)
            if module == 'size_chart':
                try:
                    validate_upload_chart(self._chart(material))
                except (ValueError, DriverError) as exc:
                    raise DriverError('invalid_material', str(exc), module=module) from exc
                continue
            if module == 'video':
                prepare_video_material(task, material)
                continue
            if module not in IMAGE_PREPARATION_MODULES:
                continue
            try:
                if material.module != module or material.status != 'ready' or not material.files:
                    raise ValueError('图片必须先通过素材预检，且有可用文件')
                for path in material.files:
                    with Path(path).open('rb') as stream:
                        kind = sniff_image(stream.read(12))
                    if kind != 'jpeg':
                        raise ValueError('{}：真实页面目前只支持 JPG，PNG 尚未验证（内容为 {}）'.format(
                            Path(path).name, kind or '未知格式'))
                validate_image_names(task.item_id, module, material)
            except DriverError as exc:
                if exc.module is None:
                    exc.module = module
                raise
            except (OSError, ValueError) as exc:
                raise DriverError('invalid_material', str(exc), module=module) from exc

    def _say(self, message):
        if self.status_callback is not None:
            self.status_callback(sanitize(message))

    def _module(self, module):
        if module not in MODULE_ORDER:
            raise DriverError('not_implemented', '未知模块：' + str(module))
        if module not in self.implemented_modules:
            raise DriverError('not_implemented', module + ' 尚未接入真实页面')

    def _target(self):
        if self.page is None:
            raise DriverError('add_failed', '没有打开编辑页')
        # 历史来源（H2 已退役同步壳）：taobao_flow._verify_product_target；复用 product_id 纯逻辑。
        # 这是 URL 证据，不声称已核对 DOM 中的宝贝 ID（旧代码无该读取入口）。
        try:
            actual = product_id(self.page.url)
        except UploadError as exc:
            raise DriverError('target_mismatch', str(exc)) from exc
        if not self.item_id or actual != self.item_id:
            raise DriverError('target_mismatch', '编辑页宝贝 ID 与目标不一致或无法核对，停止操作')

    async def _guard(self):
        # 直接调用原异步页面操作，包含原 CAPTCHA_JS 和账号异常文案。
        await guard_page(self.page)
        hit = await risk_widget_visible(self.page)
        if hit:
            raise DriverError('captcha', '页面或 iframe 出现验证码/风控元素：请人工处理后继续')

    async def _pause(self, lo, hi):
        # 历史来源（H2 已退役同步壳）：taobao_flow._pause；原拟人停顿范围、毫秒取整不变。
        await self.page.wait_for_timeout(int(self.random_uniform(lo, hi) * 1000))

    async def read_shop_name(self, timeout_ms=15000):
        """只读店铺名；无法读取时返回空，不暴露底层页面异常。"""
        if self.page is None or timeout_ms <= 0:
            return ''
        try:
            # 依据：真实页面探查记录第 7、11 条；构建哈希后缀不能写死。
            # 编辑页就绪不保证店铺区域已渲染，最多等 15 秒再读取。
            names = self.page.locator('[class*="UserArea_shopName"]')
            started = time.monotonic()
            deadline = started + timeout_ms / 1000
            await names.first.wait_for(state='visible', timeout=timeout_ms)
            for _ in range((timeout_ms + 199) // 200 + 1):
                remaining = timeout_ms - int((time.monotonic() - started) * 1000)
                if remaining <= 0:
                    break
                name = (await names.first.inner_text(timeout=min(2000, remaining)) or '').strip()
                if name:
                    return name
                remaining = int((deadline - time.monotonic()) * 1000)
                if remaining <= 0:
                    break
                await self.page.wait_for_timeout(min(200, remaining))
            return ''
        except Exception:
            return ''

    async def read_title(self):
        """复用旧 fill_title 的只读定位，不滚动、不点击、不填写。"""
        try:
            value = await self.page.evaluate("""() => {
                const labels = [...document.querySelectorAll('span,label,div')].filter(e =>
                    (e.textContent||'').trim().includes('宝贝标题') && e.children.length === 0 && e.offsetParent);
                for (const label of labels) {
                    let node = label.parentElement;
                    for (let i=0; i<5 && node; i++, node=node.parentElement) {
                        const input = node.querySelector && node.querySelector('input');
                        if (input && input.offsetParent) return input.value;
                    }
                }
                return '';
            }""")
            return value if isinstance(value, str) else ''
        except Exception:
            return ''

    async def capture_acceptance_proof(self, item_id, modules, proof_dir, stage='readback'):
        """仅当前已核对页取样；不走 operation 的业务失败截图/重试路径。"""
        from toolbox.gui.data_layout import checked_path
        from toolbox.report.artifacts import atomic_target
        if item_id != self.item_id or stage not in ('readback', 'dry_verify'):
            raise ValueError('验收证据身份或阶段不合法')
        self._target()
        proof_dir = checked_path(self.run_directory, proof_dir, directory=True)
        proof_dir.mkdir(parents=True, exist_ok=True)
        snapshots, warnings = {}, []
        for module in modules:
            try:
                if module in IMAGE_MODULES:
                    snapshots[module] = await self._image_snapshot(module, strict=False)
                elif module == 'sku_images':
                    snapshot = await self._sku_adapter().read()
                    snapshots[module] = {'images': snapshot['images'], 'protection_verified': True,
                                         'sku_summary': [{key: row[key] for key in ('skuId', 'salePropKey', 'skuPrice', 'skuStock')
                                                          if key in row} for row in snapshot['model']]}
                elif module == 'video':
                    snapshot = await self._video_adapter().read()
                    snapshots[module] = {key: snapshot[key] for key in ('videos', 'types', 'filled')}
                elif module == 'size_chart':
                    snapshots[module] = await self.page.evaluate(FORM_READER)
            except Exception:
                warnings.append('状态摘要采集不完整')
        # 容器来源均为现有适配器/探查记录；缺少唯一容器则只截当前视口。
        regions = []
        media = [m for m in modules if m in IMAGE_MODULES or m == 'video']
        for module in media:
            if module in IMAGE_CARDS:
                label = IMAGE_CARDS[module][0]
                locator = self.page.locator('.sell-component-info-wrapper-wrap').filter(
                    has=self.page.locator('.sell-component-info-wrapper-label', has_text=label))
            else:
                locator = self.page.locator('#sell-field-auctionVideos' if module == 'video' else '#sell-field-descRepublicOfSell')
            regions.append(('media' if len(media) == 1 else module, locator))
        if 'sku_images' in modules:
            regions.append(('sku', self.page.locator('#sell-field-sku')))
        if 'size_chart' in modules:
            regions.append(('size_chart', self.page.locator('.sell-component-info-wrapper-wrap').filter(
                has=self.page.locator('button.upload-button'))))
        for name, locator in regions:
            try:
                path = checked_path(proof_dir, proof_dir / (name + '.png'))
                with atomic_target(path) as temporary:
                    if await locator.count() == 1 and await locator.is_visible():
                        await locator.screenshot(path=str(temporary), type='png', timeout=3000)
                    else:
                        await self.page.screenshot(path=str(temporary), type='png', timeout=3000)
            except Exception:
                warnings.append('后台截图未能保存')
        return {'title': await self.read_title(), 'modules': snapshots, 'stage': stage,
                'warnings': sorted(set(warnings))}

    @operation
    async def open(self, item_id):
        validate_item_id(item_id)
        if self.page is not None:
            raise DriverError('add_failed', '已有未关闭编辑页，不能打开另一个链接')
        if self._duplicate_page is not None:
            raise DriverError('attention', '同名副本查库标签页尚未关闭，请人工确认后继续')
        # 构造后资源也可能被移走；每次开页前重新检查。
        size_chart_template_path(self.template_path)
        # 提交后重开必须保留刚填入的图片身份；新链接/未提交重试重新留底。
        if item_id != self.item_id or not self._submitted:
            self._smart_discount = None
            self.expected_image_keys = {}
            self._image_fingerprints = {}
            self._long_image_source = None
            self._duplicate_keys = {}
            self._sku_expected = self._sku_baseline = self._sku_fingerprint = None
            self._video_expected = self._video_fingerprint = None
        if item_id != self.item_id:
            self._preuploaded_keys = {}
            self._prepared_image_fingerprints = {}
            self._prepared_images = {}
            if self._video_prepared is not None and self._video_prepared['item_id'] != item_id:
                self._video_prepared = None
        self._sku_adapter_instance = self._video_adapter_instance = None
        self._old_image_keys = {}
        self.item_id = item_id
        self.shop_name = ''
        self.expected_chart = None
        self.pending = None
        self.upload_path = ''
        self._submitted = False
        self._submit_prepared = False
        self._submit_button = None
        self._guides_cleared = False
        self._before_errors = set()
        try:
            self.page = await self.session.new_page()
            if self._smart_discount is not None:
                self._smart_discount.page = self.page
            await self.session.ensure_login(self.page)
            await self._guard()
            # 来源：taobao_list_real.SkuFiller.open_edit；同一 EDIT_URL、导航等待与超时。
            await self.page.goto(EDIT_URL.format(item_id=item_id), wait_until='domcontentloaded', timeout=30000)
            # 先守卫，避免登录重定向被当作普通就绪超时。
            await self._guard()
            await wait_publish_ready(self.page, self.clock)
            self._target()
            # 必须在 check_page 清浮层和任何填表/选图操作之前核对账号。
            self.shop_name = await self.read_shop_name()
            if not self.shop_name:
                await self.page.wait_for_timeout(1000)
                await self._guard()
                self.shop_name = await self.read_shop_name()
            self._say('当前登录店铺：' + (self.shop_name or '未读取到'))
            settings = getattr(self.session, 'settings', None)
            expected_shop_name = (getattr(settings, 'expected_shop_name', None) or '').strip()
            if expected_shop_name and self.shop_name != expected_shop_name:
                raise DriverError('account_mismatch',
                                  '账号不对：预期店铺「{}」，当前登录店铺「{}」，停止整批'.format(
                                      expected_shop_name, self.shop_name or '未读取到'))
        except BaseException as exc:
            error = exc
            if isinstance(exc, Exception) and self._preuploaded_keys:
                error = await self._image_failure(exc, 'open')
            if self.page is not None:
                # 历史来源（H2 已退役同步壳）：taobao_flow.upload 的演练关闭；默认不触发 beforeunload、不保存。
                try:
                    await self.page.close()
                except Exception:
                    pass  # 保留原人工介入原因；引擎 finally 仍可重试关闭。
                else:
                    self.page = None
            if error is exc:
                raise
            raise error from exc

    @operation
    async def check_page(self, *, readonly=False):
        """自检只做原有守卫和目标核对；正式处理仍按原路径清理引导浮层。"""
        if self.page is None:
            raise DriverError('add_failed', '没有打开编辑页')
        await self._guard()
        self._target()
        if not readonly and not self._guides_cleared:
            await self._dismiss_overlays()
            self._guides_cleared = True

    async def _dismiss_overlays(self):
        # 历史来源（H2 已退役）：sizechart-tool/uploader/taobao_flow.py::_dismiss_overlays。
        # 选择器/等待原样保留；每次清障前额外调用既有 guard，绝不清掉已识别风控。
        page = self.page
        await page.wait_for_timeout(2000)
        for _ in range(3):
            await self._guard()
            if await page.locator('.next-overlay-wrapper.opened').count() == 0:
                return
            close_btns = page.locator(
                ".next-overlay-wrapper.opened button:has-text('关闭'),"
                " .next-overlay-wrapper.opened button:has-text('我知道了'),"
                " .next-overlay-wrapper.opened .next-dialog-close,"
                " .next-overlay-wrapper.opened .next-overlay-close"
            )
            if await close_btns.count() > 0:
                try:
                    await close_btns.first.click(timeout=2000, force=True)
                except Exception:
                    pass
            try:
                await page.keyboard.press('Escape')
            except Exception:
                pass
            await page.wait_for_timeout(800)
        await self._guard()
        await page.evaluate("document.querySelectorAll('.next-overlay-wrapper.opened').forEach(e => e.remove())")
        await page.wait_for_timeout(300)

    @operation
    async def preflight_item(self, task, materials, plan):
        """进入任何删改或素材预传前，在已打开的编辑页做完整只读兼容性 preflight。"""
        if self.page is None:
            raise DriverError('add_failed', '没有打开编辑页')
        self._target()
        await self._guard()
        await self.validate_materials(
            task, {m: value for m, value in materials.items() if m in MEDIA_MODULES or m == 'size_chart'}
        )
        from .smart_discount import SmartDiscount
        choice = plan.get('smart_discount', 'decline')
        await SmartDiscount(self.page, self._guard_media_page).check(choice)
        errors = await self._mandatory_messages(
            exclude_modules=tuple(materials),
            exclude_smart_discount=(choice == 'decline'),
        )
        if errors:
            raise DriverError('mandatory_fields', '\n'.join(sorted(errors)))
        executable = {}
        skipped = {}
        for module in MODULE_ORDER:
            if module not in materials:
                continue
            material = materials[module]
            try:
                if module in IMAGE_MODULES:
                    await self._image_snapshot(module, strict=False)
                elif module == 'sku_images':
                    snapshot = await self._sku_adapter().read()
                    page_colors = (
                        snapshot.get('colors')
                        if 'colors' in snapshot
                        else [
                            item['color']
                            for item in snapshot.get('images', [])
                            if isinstance(item, dict) and 'color' in item
                        ]
                    )
                    expected_colors = (material.payload or {}).get('colors') or []
                    missing = set(expected_colors) - set(page_colors)
                    if missing:
                        raise DriverError(
                            'invalid_material',
                            '素材颜色未精确匹配页面：' + '、'.join(sorted(missing)),
                            module='sku_images',
                            item_failure=True,
                        )
                elif module == 'video':
                    before = await self._video_adapter().read()
                    videos = before.get('videos', [])
                    types = before.get('types', ['宝贝讲解'] * len(videos))
                    slots = before.get('slots', 1)
                    if len(videos) > 1 or any(kind != '宝贝讲解' for kind in types):
                        raise DriverError(
                            'no_entry',
                            '当前只接入一个宝贝讲解视频，其他视频结构须另行探查',
                            module='video',
                            item_failure=True,
                        )
                    if not slots:
                        raise DriverError(
                            'no_entry',
                            '商品视频没有可用槽位',
                            module='video',
                            item_failure=True,
                        )
                elif module == 'size_chart':
                    await self._entry()
                    self._target()
                    chart = self._chart(material)
                    snapshot = await self.page.evaluate(FORM_READER)
                    self._target()
                    if snapshot is None:
                        raise DriverError('mismatch', '商品尺寸表现状无法读取，停止更换', module='size_chart', item_failure=True)
                    try:
                        bind_chart_to_page(chart, snapshot)
                    except ValueError as exc:
                        raise DriverError('invalid_material', str(exc), module='size_chart', item_failure=True) from exc
            except DriverError as exc:
                if exc.module is None:
                    exc.module = module
                if exc.kind == 'no_entry' and plan.get('no_entry') == 'skip_note':
                    skipped[module] = exc
                    continue
                raise
            else:
                executable[module] = material
        return executable, skipped

    async def _entry(self):
        self._target()
        await self._guard()
        # 历史来源（H2 已退役同步壳）：taobao_flow._open_publish_and_upload；保留等待真实入口 60000ms。
        button = self.page.locator('button.upload-button')
        try:
            await button.wait_for(state='visible', timeout=60000)
        except Exception as exc:
            await self._guard()
            raise DriverError('no_entry', '该商品类目可能没有「商品尺寸表」模块，无法上传尺码表') from exc
        return button

    @operation
    async def read_current(self, module):
        self._module(module)
        if module == 'sku_images':
            snapshot = await self._sku_adapter().read()
            self._sku_baseline = snapshot
            return dict(snapshot, count=sum(bool(image['key']) for image in snapshot['images']),
                        replacement='按颜色空槽添加或替换，保留规格和库存')
        if module == 'video':
            snapshot = await self._video_adapter().read()
            return dict(snapshot, count=len(snapshot['videos']))
        if module in IMAGE_MODULES:
            snapshot = await self._image_snapshot(module, strict=False)
            self._old_image_keys[module] = list(snapshot['file_keys'])
            if module in self._preuploaded_keys:
                snapshot['preuploaded_file_keys'] = list(self._preuploaded_keys[module])
                snapshot['verification_note'] = ('更换前逐槽核对预传回执文件键' if all(self._preuploaded_keys[module])
                                                 else '预传文件键不完整，禁止更换')
            if module == 'detail':
                snapshot['replacement'] = '由填写步骤先清空'
            return snapshot
        await self._entry()
        # 来源：verification.verify_filled 的 FORM_READER；留底与比较读同一表单。
        snapshot = await self.page.evaluate(FORM_READER)
        if snapshot is None:
            raise DriverError('mismatch', '商品尺寸表现状无法读取，停止更换')
        return dict(snapshot, replacement='由上传覆盖（未执行清空页面操作；待真实页面确认）')

    @operation
    async def delete(self, module):
        self._module(module)
        self._target()
        if module == 'sku_images':
            await self._guard_media_page()
            self._say('SKU 颜色图：由添加步骤按颜色直接替换，不删除颜色或规格')
            return
        if module == 'video':
            if self._video_prepared is None:
                raise DriverError('invalid_material', '视频未完成本地准备，禁止删除', module=module)
            adapter = self._video_adapter()
            adapter.prepare(self._video_prepared)
            return await adapter.delete()
        if module in IMAGE_MODULES:
            await self._guard()
            if module == 'detail':
                self.notes.append('详情页图片：由填写步骤先清空')
                self._say(self.notes[-1])
                return
            adapter = self._verified_image_adapter(module)
            if not await self._image_call(adapter._clear_card(IMAGE_CARDS[module][0])):
                raise DriverError('delete_failed', '图片卡没有删空，停止更换')
            if (await self._image_snapshot(module, strict=False))['count'] != 0:
                raise DriverError('delete_failed', '删除后回读图片卡仍有图片，停止更换')
            return
        # 旧尺寸表工具无删除操作；上传覆盖是否完整仍须真实页面确认。
        self.notes.append('商品尺寸表：由上传覆盖（没有执行清空页面操作）')
        self._say(self.notes[-1])

    def _image_adapter(self, module, material=None):
        return ImagePublisherAdapter(self.page, self.item_id, module, material,
                                     self.run_directory / 'images', log=self._say,
                                     ledger_path=self.preupload_ledger_path,
                                     expected_keys=self._preuploaded_keys.get(module),
                                     guard=self._guard_image_picker, recent=self._uploaded_this_run,
                                     confirm_missing=lambda name, key: self._confirm_image_missing(module, name, key))

    def _uploaded_this_run(self, name, key):
        return (self.item_id, name, key) in self.session_uploaded_receipts

    def set_material_recovery_available(self, available):
        self._material_recovery_available = available

    async def _confirm_image_missing(self, module, name, key):
        if not self._material_recovery_available or self._uploaded_this_run(name, key):
            return False
        if self._duplicate_page is not None:
            raise DriverError('attention', '上一张素材查询页未关闭', module=module)
        uploader = ImagePreuploader(self.preupload_ledger_path,
                                   self.run_directory / 'missing-query' / uuid4().hex, log=self._say)
        found_missing, failure = False, None
        try:
            self._duplicate_page = await self.session.new_page()
            await self.session.ensure_login(self._duplicate_page)
            await self._guard_image_page(self._duplicate_page)
            found_missing = await uploader.confirms_missing(self._duplicate_page, module, name)
        except Exception as exc:
            error = map_error(exc)
            if error.kind in ATTENTION_KINDS:
                failure = error
        finally:
            if self._duplicate_page is not None:
                try:
                    await self._duplicate_page.close()
                except Exception as exc:
                    failure = DriverError(failure.kind if failure else 'attention',
                                          (str(failure) + '；' if failure else '') + '素材查询页关闭失败：' + str(exc),
                                          failure.screenshot_path if failure else '', module=module)
                else:
                    self._duplicate_page = None
        if failure is not None:
            raise failure
        return found_missing

    @operation
    async def verify_delete_material(self, module, material):
        self._verified_image_adapter(module, material)

    def _verified_image_adapter(self, module, material=None):
        if module not in IMAGE_MODULES:
            return None
        material = material if material is not None else self._prepared_images.get(module)
        expected = self._preuploaded_keys.get(module)
        if (material is None or not expected or len(expected) != len(material.files)
                or any(not key or image_file_key(key) != key for key in expected)
                or self._prepared_image_fingerprints.get(module) != material.fingerprint):
            raise DriverError('mismatch', '缺少本次素材的完整预传文件键，停止更换', module=module)
        adapter = self._image_adapter(module, material)
        if adapter.verified_keys() != expected:
            raise DriverError('mismatch', '预期文件键与预传回执键不一致', module=module)
        return adapter

    def _image_key_evidence(self, module, actual):
        expected = self.expected_image_keys.get(module, self._preuploaded_keys.get(module))
        return '；应有文件键：{!r}；读到的文件键：{!r}'.format(expected, actual)

    async def _lookup_image_duplicates(self, module, material):
        """每模块至多查一次；同一会话开临时页，只复用原素材中心搜索。"""
        if module in self._duplicate_keys:
            return self._duplicate_keys[module]
        # 在任何 await 之前占位；失败或证据不足也不再搜索。
        self._duplicate_keys[module] = {}
        if self._duplicate_page is not None:
            raise DriverError('attention', '上一张同名副本查库页尚未关闭，请人工确认', module=module)
        uploader = ImagePreuploader(self.preupload_ledger_path,
                                   self.run_directory / 'duplicate-lookup' / uuid4().hex,
                                   log=self._say)
        failure, result = None, {}
        try:
            self._duplicate_page = await self.session.new_page()
            await self.session.ensure_login(self._duplicate_page)
            await self._guard_image_page(self._duplicate_page)
            result = await uploader.lookup_duplicates(self._duplicate_page, self.item_id, module, material)
            await self._guard_image_page(self._duplicate_page)
        except Exception as exc:
            error = map_error(exc)
            if error.kind not in ATTENTION_KINDS and self._duplicate_page is not None:
                # 搜索或读取抛普通错误时仍检查风控；已明确的人工介入不覆盖。
                try:
                    await self._guard_image_page(self._duplicate_page)
                except Exception as guard_error:
                    guarded = map_error(guard_error)
                    if guarded.kind in ATTENTION_KINDS:
                        error = guarded
            if error.kind not in ATTENTION_KINDS:
                error = DriverError('mismatch', '同名副本查库未取得足够证据，不提交：' + str(error), module=module)
            failure = await self._image_failure(error, 'lookup_duplicates', module, self._duplicate_page)
        finally:
            if self._duplicate_page is not None:
                try:
                    await self._duplicate_page.close()
                except Exception as exc:
                    message = '同名副本查库标签页关闭失败，请人工确认后继续：' + str(exc)
                    if failure is None:
                        failure = await self._image_failure(
                            DriverError('attention', message, module=module),
                            'close_duplicate_lookup', module, self._duplicate_page)
                    else:
                        failure = DriverError(
                            failure.kind if failure.kind in ATTENTION_KINDS else 'attention',
                            str(failure) + '；' + message, failure.screenshot_path, module=module)
                else:
                    self._duplicate_page = None
        if failure is not None:
            raise failure
        self._duplicate_keys[module] = result
        return result

    async def _image_call(self, action):
        # 旧图片方法并非所有失败分支都检查人工介入；不能把验证码/失效
        # 造成的普通错误或 False 记成可继续下一链接的失败。
        try:
            result = await action
        except (AttentionRequired, LoginExpiredError):
            raise  # 已有明确人工介入证据，不能被后续读页异常覆盖。
        except Exception:
            await self._guard()
            raise
        await self._guard()
        return result

    async def _image_snapshot(self, module, strict=True):
        # strict=False 只用于更换前的留底：原有老图的地址格式不保证能提取文件键，
        # 读不出来就留空并保留原地址，不能因此拒绝更换。新图一律 strict。
        self._target()
        await self._guard()
        if module in IMAGE_CARDS:
            # 原方法读所有槽；None 代表没有 img 的空槽，不是图片地址。
            sources = await self._image_adapter(module)._card_tile_srcs(IMAGE_CARDS[module][0])
            if sources is not None:
                sources = [src for src in sources if src is not None]
        else:
            # 只读来源：SkuFiller.verify_saved 的详情 img / SVG 过滤；
            # 探查第 5、6 条确认详情 img.src 可读文件键。缺区域与空区域分开。
            sources = await self.page.evaluate(r"""() => {
                if (!document.querySelector('#sell-field-descRepublicOfSell')) return null;
                return [...document.querySelectorAll('#sell-field-descRepublicOfSell img')]
                    .filter(i => !/\.svg/i.test(i.src)).map(i => i.src);
            }""")
        if sources is None:
            raise DriverError('no_entry', module + ' 没有图片入口')
        keys = [image_file_key(src) for src in sources]
        if strict and any(not key for key in keys):
            raise DriverError('mismatch', module + ' 图片地址无法提取文件键，无法核对' +
                              self._image_key_evidence(module, keys))
        return {'count': len(sources), 'sources': sources, 'file_keys': keys}

    async def _add_images(self, module, material):
        # 直接调用驱动时也不能绕过本地限制；引擎已在开页前做过同样检查。
        from toolbox.models import Task
        await self.validate_materials(Task(self.item_id, self.output_dir), {module: material})
        adapter = self._verified_image_adapter(module, material)
        expected = self._preuploaded_keys[module]
        self._target()
        await self._guard()
        if module in IMAGE_CARDS and (await self._image_snapshot(module, strict=False))['count']:
            raise DriverError('add_failed', '图片卡未完全清空，拒绝添加')
        result = await self._image_call(adapter.upload())
        snapshot = await self._image_snapshot(module)
        evidence = self._image_key_evidence(module, snapshot['file_keys'])
        if module == 'detail':
            if not isinstance(result, dict) or 'skipped' in result:
                raise DriverError('add_failed', '详情填写被跳过：' + str(result) + evidence)
        elif result != len(material.files):
            raise DriverError('add_failed', '图片填入张数不符：{}/{}'.format(result, len(material.files)) + evidence)
        if snapshot['count'] != len(material.files):
            raise DriverError('add_failed', '添加后图片张数不符：{}/{}'.format(snapshot['count'], len(material.files)) + evidence)
        if snapshot['file_keys'] != expected:
            raise DriverError('mismatch', module + ' 添加后的文件键或槽位顺序与预传不符' + evidence, module=module)
        self.expected_image_keys[module] = list(expected)
        self._image_fingerprints[module] = material.fingerprint
        if module == 'long_image':
            self._long_image_source = snapshot['sources'][0]
        note = module + '：每张图均按上传响应文件键核对'
        self.notes.append(note)
        self._say(note)
        if self._old_image_keys.get(module) == snapshot['file_keys']:
            self.notes.append(module + '：新旧文件键完全相同，素材和页面原有的是同一批图')
            self._say(self.notes[-1])
        self._say(module + ' 已填入并记录各槽文件键')

    async def _saved_long_image_matches(self, snapshot, material):
        """保存可能重写长图键；只认已验收源地址与回读原图的完整内容相同。"""
        expected_list = self.expected_image_keys.get('long_image', [])
        if (not self._long_image_source or len(material.files) != 1
                or len(expected_list) != 1 or not expected_list[0]
                or image_file_key(self._long_image_source) != expected_list[0]):
            return False
        expected_key = expected_list[0]
        receipts = self._preuploaded_keys.get('long_image')
        has_receipt = bool(receipts and len(receipts) == 1 and receipts[0] == expected_key)
        if not has_receipt:
            return False
        matched = False
        try:
            if fingerprint_files(material.files) != material.fingerprint:
                return False
            urls = [original_image_url(self._long_image_source),
                    original_image_url(snapshot['sources'][0])]
            with Image.open(material.files[0]) as local:
                size = local.size
            digests = []
            for url in urls:
                response = await self.page.request.get(url, timeout=30000, max_redirects=0)
                try:
                    if not response.ok:
                        raise ValueError('原图请求未成功')
                    content = await response.body()
                    if not content or len(content) > 32 * 1024 * 1024:
                        raise ValueError('原图响应长度异常')
                    with Image.open(BytesIO(content)) as image:
                        if image.size != size:
                            raise ValueError('原图像素尺寸与素材不符')
                        image.verify()
                    digests.append(hashlib.sha256(content).hexdigest())
                finally:
                    await response.dispose()
            matched = digests[0] == digests[1]
        except Exception as exc:
            self._say('long_image：无法证明保存后原图一致：' + str(exc))
            matched = False
        # 网络等待期间可能发生导航、风控或人工改图；再次读取，不接受旧快照。
        current = await self._image_snapshot('long_image')
        if not matched or current != snapshot:
            return False
        try:
            if fingerprint_files(material.files) != material.fingerprint:
                return False
            target = self.run_directory / 'readback' / self.item_id / 'long_image.json'
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(dict(
                item_id=self.item_id, fingerprint=material.fingerprint, urls=urls,
                expected_key=self.expected_image_keys['long_image'][0],
                saved_key=snapshot['file_keys'][0], sha256=digests[0], size=size,
            ), ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as exc:
            self._say('long_image：原图核对证据未能保存：' + str(exc))
            return False
        note = 'long_image：保存后文件键变化，两份 CDN 原图 SHA-256 完全一致，回读通过'
        self.notes.append(note)
        self._say(note)
        return True

    async def _verify_images(self, module, material, *, saved=False):
        self._verified_image_adapter(module, material)
        snapshot = await self._image_snapshot(module)
        expected = self.expected_image_keys.get(module)
        complete = (expected and expected == self._preuploaded_keys.get(module)
                    and len(expected) == len(material.files)
                    and all(key and image_file_key(key) == key for key in expected) and material.module == module and material.status == 'ready'
                    and self._image_fingerprints.get(module) == material.fingerprint
                    and snapshot['count'] == len(material.files))
        if complete and snapshot['file_keys'] == expected:
            return True
        if (complete and saved and module == 'long_image' and snapshot['count'] == 1
                and await self._saved_long_image_matches(snapshot, material)):
            return True
        raise DriverError('mismatch', module + ' 文件键、数量、顺序或素材指纹与应有内容不一致' +
                          self._image_key_evidence(module, snapshot['file_keys']))

    async def _enable_range_mode(self, chart):
        # 历史来源（H2 已退役）：sizechart-tool/uploader/taobao_flow.py::_enable_range_mode；脚本原样搬运。
        range_fields = []
        for j, h in enumerate(chart.headers):
            if j == 0:
                continue
            if any('-' in (r[j] if j < len(r) else '') for r in chart.rows):
                range_fields.append(h)
        if not range_fields:
            return
        await self.page.evaluate("""(fields) => {
      const btn = document.querySelector('button.upload-button');
      let box = btn;
      for (let i = 0; i < 8 && box; i++) {
        if (box.querySelectorAll('th').length) break;
        box = box.parentElement;
      }
      if (!box) return;
      box.querySelectorAll('th').forEach(th => {
        const label = (th.innerText || '').trim();
        if (fields.some(f => label.includes(f))) {
          const cb = th.querySelector('input[type=checkbox]');
          if (cb && !cb.checked) cb.click();
        }
      });
    }""", range_fields)

    @staticmethod
    def _chart(material):
        if material.module != 'size_chart' or material.status != 'ready':
            raise DriverError('add_failed', '尺寸表必须先通过离线预检与人工审核')
        try:
            chart = Chart(headers=list(material.payload['headers']),
                          rows=[list(row) for row in material.payload['rows']])
            validate_chart(chart)
        except (KeyError, TypeError, ValueError) as exc:
            raise DriverError('add_failed', '审核后的尺寸表数据不合格') from exc
        return chart

    async def _upload_messages(self):
        # 依据：探查第 13 条读取提示时使用的选择器；隐藏或旧提示不算本次失败。
        messages = self.page.locator('[role=alert], .next-message, .next-feedback')
        visible = set()
        for index in range(await messages.count()):
            message = messages.nth(index)
            if await message.is_visible():
                visible.add((await message.inner_text()).strip())
        return visible

    async def _check_upload_messages(self, before):
        for message in sorted(await self._upload_messages() - before):
            if '部分数据识别失败' in message:
                raise DriverError(
                    'template_rejected',
                    '平台报「{}」。请核对上传表格与页面的尺码和数据列是否一致。'.format(message))

    async def _wait_upload_dialog_closed(self, dlg, before):
        # 依据：探查第 12 条弹窗自动关闭，第 8 条确认 Escape 能关弹窗。
        deadline = self.clock() + 15
        while await dlg.is_visible():
            await self._guard()
            await self._check_upload_messages(before)
            remaining = deadline - self.clock()
            if remaining <= 0:
                await self.page.keyboard.press('Escape')
                try:
                    await dlg.wait_for(state='hidden', timeout=5000)
                except Exception as exc:
                    await self._guard()
                    await self._check_upload_messages(before)
                    raise DriverError('add_failed', '上传弹窗等待 15 秒并按 Esc 后仍未关闭，停止操作，不提交') from exc
                break
            await self.page.wait_for_timeout(min(500, max(1, int(remaining * 1000))))
        await self._guard()
        await self._check_upload_messages(before)
        if await dlg.is_visible():
            raise DriverError('add_failed', '上传弹窗仍未关闭，停止操作，不提交')

    @operation
    async def add(self, module, material):
        self._module(module)
        if module == 'sku_images':
            keys = self._preuploaded_keys.get(module)
            if (not keys or any(not key for key in keys) or len(keys) != len(material.files)
                    or self._prepared_image_fingerprints.get(module) != material.fingerprint):
                raise DriverError('invalid_material', 'SKU 图片缺少完整上传响应凭据或素材已变化', module=module)
            await self._sku_adapter().replace(material, keys)
            self._sku_expected = list(keys)
            self._sku_fingerprint = material.fingerprint
            return
        if module == 'video':
            if self._video_prepared is None or material.fingerprint != self._video_prepared['fingerprint']:
                raise DriverError('invalid_material', '视频未准备或素材已变化', module=module)
            from toolbox.models import Task
            current = prepare_video_material(Task(self.item_id, Path(self._video_prepared['source']).parent), material)
            adapter = self._video_adapter()
            adapter.prepare(current)
            record = await adapter.add()
            self._video_expected = str(record['contentId'])
            self._video_fingerprint = material.fingerprint
            return
        if module in IMAGE_MODULES:
            return await self._add_images(module, material)
        chart = self._chart(material)
        template = size_chart_template_path(self.template_path)
        page = self.page
        upload_btn = await self._entry()
        # 入口等待和表格读取均可能跨越导航；后续操作不能沿用等待前的身份。
        self._target()
        try:
            snapshot = await page.evaluate(FORM_READER)
            self._target()
            upload_chart = bind_chart_to_page(chart, snapshot)
        except ValueError as exc:
            raise DriverError('invalid_material', str(exc), module=module, item_failure=True) from exc
        # 以下页面步骤来自 taobao_flow._open_publish_and_upload；除下载外顺序/等待不变。
        await self._enable_range_mode(chart)
        await self._pause(1.2, 3.0)
        await upload_btn.scroll_into_view_if_needed()
        await self._guard()
        self._target()
        await upload_btn.click(force=True)
        dlg = page.locator('.next-dialog')
        await dlg.wait_for(state='visible', timeout=15000)
        file_input = dlg.locator('input[type=file][accept=".xls,.xlsx"]')
        await file_input.wait_for(state='attached', timeout=10000)
        await self._pause(0.8, 2.0)
        await self._guard()
        self._target()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        # 对旧流程的偏离：依据真实页面探查记录「更正第 10 条」及用户确认，
        # 官方模板可复用；只输出与页面绑定的审核行列，避免夹带模板占位行列。
        # 原始审核 chart 仍用于填入及保存核对，生成丢失字段或尺码仍停止。
        xls_path, dropped, unmatched = write_surgery(
            upload_chart, self.item_id or '尺码表', self.output_dir, template, exact_chart=True)
        if dropped or unmatched:
            raise DriverError('add_failed', '官方模板生成丢失字段或尺码，停止上传')
        await self._pause(1.5, 3.5)
        await self._guard()
        before_messages = await self._upload_messages()
        self._target()
        await file_input.set_input_files(str(xls_path))
        deadline = self.clock() + 60
        accepted = False
        while self.clock() < deadline:
            await self._guard()
            await self._check_upload_messages(before_messages)
            if await page.get_by_text('上传文件不符合模板').count() > 0:
                raise DriverError('template_rejected', '平台报「上传文件不符合模板」')
            if await page.get_by_text('上传成功').count() > 0 or await page.get_by_text('快马加鞭').count() > 0:
                accepted = True
                break
            await page.wait_for_timeout(1000)
        if not accepted:
            await self._guard()
            await self._check_upload_messages(before_messages)
            raise DriverError('timeout', '60 秒内未收到平台受理提示，请人工查看弹窗')
        await self._pause(0.8, 2.0)
        await self._guard()
        await self._check_upload_messages(before_messages)
        ok_btn = dlg.get_by_role('button', name='确定')
        visible_buttons = []
        for index in range(await ok_btn.count()):
            button = ok_btn.nth(index)
            if await button.is_visible():
                visible_buttons.append(button)
        if len(visible_buttons) > 1:
            raise DriverError('add_failed', '上传弹窗包含多个确定按钮，无法安全继续')
        if visible_buttons:
            self._target()
            await visible_buttons[0].click(force=True)
        deadline = self.clock() + 30
        while self.clock() < deadline:
            await self._guard()
            await self._check_upload_messages(before_messages)
            try:
                await verify_filled(page, chart)
                await self._check_upload_messages(before_messages)
                break
            except UploadError:
                pass
            await page.wait_for_timeout(500)
        else:
            await self._guard()
            await self._check_upload_messages(before_messages)
            raise DriverError('mismatch', '平台已受理，但未验证尺码表填入')
        await self._wait_upload_dialog_closed(dlg, before_messages)
        try:
            await verify_filled(page, chart)
        except UploadError as exc:
            await self._check_upload_messages(before_messages)
            raise DriverError('mismatch', '上传弹窗关闭后尺码表不一致：' + str(exc)) from exc
        await self._check_upload_messages(before_messages)
        self.expected_chart = chart
        self.upload_path = str(xls_path)
        self._say('尺码表已填入页面并逐格核对')

    @operation
    async def verify(self, module, material):
        self._module(module)
        if module == 'sku_images':
            if not self._sku_expected or self._sku_fingerprint != material.fingerprint:
                raise DriverError('mismatch', 'SKU 图片没有本次添加的完整身份凭据', module=module)
            return await self._sku_adapter().verify(material, self._sku_expected, baseline=self._sku_baseline)
        if module == 'video':
            if not self._video_expected or self._video_fingerprint != material.fingerprint:
                raise DriverError('mismatch', '视频没有本次添加的完整身份凭据', module=module)
            return await self._video_adapter().verify(self._video_expected, expected_type='宝贝讲解')
        if module in IMAGE_MODULES:
            return await self._verify_images(module, material)
        self._target()
        await self._guard()
        chart = self._chart(material)
        try:
            await verify_filled(self.page, chart)
        except UploadError:
            return False
        return True

    async def _mandatory_messages(self, text=None, *, exclude_modules=(), exclude_smart_discount=False):
        import re

        if text is None:
            exclude_selectors = ['#sell-field-descRepublicOfSell']
            if exclude_smart_discount:
                exclude_selectors.append('#sell-field-storeCoupons')
            exclude_labels = []
            for module in exclude_modules:
                if module in IMAGE_CARDS:
                    exclude_labels.append(IMAGE_CARDS[module][0])
                elif module == 'sku_images':
                    exclude_selectors.append('#sell-field-sku')
                elif module == 'video':
                    exclude_selectors.append(VIDEO_BLOCK)
            evaluated = await self.page.evaluate(
                VALIDATION_TEXT_JS,
                {'excludeSelectors': exclude_selectors, 'excludeCardLabels': exclude_labels},
            )
            body = evaluated if isinstance(evaluated, str) else await self.page.inner_text('body')
        else:
            body = text
        # 读取可见正文。只认明确校验句，不把“必填”标签或影响提示当错误。
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        explicit = re.compile(
            r'(?:[^\s:：，,。！？]{1,20}[:：]\s*|[^\s:：，,。！？]{1,20})?'
            r'(?:必填项未填(?:写)?(?:或填写错误)?|填写错误)'
            r'(?:[，,](?:请重新填写|请修改|请检查))?[。！!]?')
        errors = set()
        advisory = re.compile(r'^(?:请(?:避免|勿|注意|确保)|避免|不要|切勿|建议|注意[:：]|提示[:：])')
        for index, line in enumerate(lines):
            if advisory.match(line) or (line == '填写错误' and index and advisory.match(lines[index - 1])):
                continue
            if explicit.fullmatch(line):
                # 平台侧栏可能将字段名与错误拆成相邻两行，保留定位上下文。
                if line.rstrip('。！!') in ('必填项未填', '必填项未填写', '填写错误') and index:
                    previous = lines[index - 1]
                    if len(previous) <= 20 and not explicit.fullmatch(previous):
                        line = previous + '：' + line
                errors.add(line)
            elif required_fields_from_errors([line]) and (
                    '不能为空' in line or re.fullmatch(r'[^\s:：，,。！？]{1,12}为必填项[。！!]?', line)):
                errors.add(line)
        return errors

    @operation
    async def prepare_smart_discount(self, choice):
        from .smart_discount import SmartDiscount
        self._smart_discount = SmartDiscount(self.page, self._guard_media_page)
        self._say(await self._smart_discount.apply(choice))

    @operation
    async def verify_smart_discount(self):
        if self._smart_discount is not None:
            await self._smart_discount.verify()

    @operation
    async def verify_submission_fields(self):
        await self.verify_smart_discount()
        errors = await self._mandatory_messages()
        if errors:
            raise DriverError('mandatory_fields', '\n'.join(sorted(errors)))

    async def inspect_pending_submit(self):
        pending, page = self.pending, self.page
        if pending is None or page is None:
            return 'unknown'
        try:
            if page is not pending.page:
                return 'unknown'
            proof = await read_save_proof(page)
            if (not proof or proof.get('token') != pending.verification_token
                    or proof.get('url') != pending.edit_url or page.url != pending.edit_url):
                return 'unknown'
            if proof.get('clicked') is True:
                return 'clicked'
            if proof.get('clicked') is False:
                return 'unclicked'
        except Exception:
            pass
        return 'unknown'

    async def capture_pending_submit_issue(self, reason):
        error = await self._image_failure(DriverError('attention', reason), 'save-proof')
        return error.screenshot_path

    async def _prepare_submit(self):
        self._target()
        await self._guard()
        await self.verify_smart_discount()
        if self._submitted:
            raise DriverError('unknown', '这个编辑副本已经尝试提交，禁止重复提交')
        if self.expected_chart is None and not self._has_media_expectations():
            raise DriverError('add_failed', '没有已填入且核对过的尺寸表，拒绝提交')
        self._before_errors = await self._mandatory_messages()
        if self._before_errors:
            raise DriverError('mandatory_fields', '\n'.join(sorted(self._before_errors)))
        # 保存监听在点击前安装，旧提示不算本次保存。
        if self.pending is None:
            self.pending = await pending_result(self.page, self.expected_chart, self.upload_path, '等待本次保存确认')
        elif await self.inspect_pending_submit() != 'unclicked':
            raise DriverError('unknown', '原保存监听已记录点击或已失配，禁止重建监听')
        # 历史来源（H2 已退役同步壳）：taobao_flow.upload(submit=True)，只保留一次点击，绝无补填/重提。
        button = self.page.get_by_role('button', name='提交宝贝信息')
        await button.scroll_into_view_if_needed()
        self._submit_button = button
        self._submit_prepared = True

    async def _click_submit(self):
        if self._submitted:
            raise DriverError('unknown', '这个编辑副本已经尝试提交，禁止重复提交')
        if not self._submit_prepared or self._submit_button is None:
            raise DriverError('add_failed', '提交前检查未完成，拒绝直接点击提交')
        button = self._submit_button
        self._submit_button = None
        self._submit_prepared = False
        self._target()
        state = await self.inspect_pending_submit()
        self._submitted = True
        if state == 'clicked':
            return  # 保留监听，交给提交收尾读取人工点击证据。
        if state != 'unclicked':
            raise DriverError('attention', '点击前保存监听无法核对，未自动点击，需人工确认')
        try:
            await button.click()
        except Exception as exc:
            raise DriverError('unknown', '已尝试提交但点击结果无法确认，必须回读，禁止重提') from exc

    @operation
    async def prepare_submit(self):
        return await self._prepare_submit()

    @operation
    async def click_submit(self):
        return await self._click_submit()

    @operation
    async def submit(self):
        await self._prepare_submit()
        await self._click_submit()

    @operation
    async def confirm_saved(self):
        if self.pending is None or not self._submitted:
            return 'unknown'
        # 历史来源（H2 已退役同步壳）：taobao_flow.upload 提交后的 30s/500ms 轮询；原 confirm_saved 的证据判定。
        deadline = self.clock() + 30
        while self.clock() < deadline:
            if self.page is None or self.page.is_closed() or self.page.url != self.pending.edit_url:
                return 'unknown'
            await self._guard()
            try:
                proof = await read_save_proof(self.page)
                current_click = (proof and proof.get('token') == self.pending.verification_token
                                 and proof.get('url') == self.pending.edit_url and proof.get('clicked'))
                if current_click:
                    # 当前明确校验错误都阻塞保存，不因点击前已出现而忽略。
                    errors = await self._mandatory_messages()
                    if errors:
                        raise DriverError('mandatory_fields', '\n'.join(sorted(errors)))
                    if proof.get('error'):
                        if await self._mandatory_messages(proof['error']):
                            raise DriverError('mandatory_fields', proof['error'])
                        return 'failed'
                await confirm_saved(self.pending)
                return 'success'
            except UploadError:
                pass
            await self.page.wait_for_timeout(500)
        return 'unknown'

    @operation
    async def readback(self, module, material):
        self._module(module)
        await self.verify_smart_discount()
        if module in ('sku_images', 'video'):
            return await self.verify(module, material)
        if module in IMAGE_MODULES:
            return await self._verify_images(module, material, saved=True)
        await self._entry()
        return await self.verify(module, material)

    @operation
    async def close(self):
        if self._duplicate_page is not None:
            await self._duplicate_page.close()
            self._duplicate_page = None
        if self._preupload_page is not None:
            await self._preupload_page.close()
            self._preupload_page = None
        if self.page is not None:
            # 历史来源（H2 已退役同步壳）：taobao_flow.upload 演练关闭；只关闭本驱动新建的标签页，不保存。
            await self.page.close()
            self.page = None
        self._submit_prepared = False
        self._submit_button = None
        self._sku_adapter_instance = self._video_adapter_instance = None
        self.pending = None

    async def shutdown(self):
        """CLI/拥有会话的调用方在批次结束时释放会话，不影响已有 CDP 标签页。"""
        try:
            await self.close()
        finally:
            await self.session.close()
