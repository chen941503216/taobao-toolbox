"""装配原 preupload.py 的输入和路径；页面动作、节奏、重传均执行原代码。"""
import sys
from pathlib import Path
from types import ModuleType

from toolbox.engine.driver import DriverError
from toolbox.models import MODULE_ORDER

from .image_adapter import (IMAGE_CARDS, IMAGE_PREPARATION_MODULES, _image_info, image_file_key,
                            _validate_sku_material,
                            ledger_environment, own_data_path, validate_image_names)
from task_runner.executors import taobao_list_real as listing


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


# 2026-11-17 素材中心只读证据：查询身份在主区结果标题（提交后输入框被清空）。
# 只接受实测主区的直接空态，不把侧栏文件夹名或其它区域的“暂无”当作缺失。
LIBRARY_SEARCH_STATE_JS = r"""word => {
    const has = (el, prefix) => Array.from(el.classList).some(c => c.startsWith(prefix));
    const visible = el => !!el.getClientRects().length &&
        getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).display !== 'none';
    const norm = text => (text || '').replace(/\s+/g, ' ').trim();
    const unknown = {ready: false, empty: false};
    const roots = Array.from(document.querySelectorAll('[class]')).filter(el =>
        has(el, 'PicturesShow_PicturesShow_main__') && visible(el));
    if (roots.length !== 1) return unknown;
    const root = roots[0], nodes = [root, ...root.querySelectorAll('*')];
    if (nodes.some(el => visible(el) && (el.getAttribute('aria-busy') === 'true' ||
        /loading|spinner/i.test(el.className || '')))) return unknown;
    if (/失败|异常|加载中|请稍后|重试|网络错误/.test(root.innerText)) return unknown;
    const heading = '｜ 搜索结果：“' + word + '”相关结果';
    const titles = nodes.filter(el => visible(el) && norm(el.innerText) === heading &&
        !Array.from(el.children).some(child => norm(child.innerText) === heading));
    if (titles.length !== 1) return unknown;
    let titleBlock = titles[0];
    while (titleBlock.parentElement && titleBlock.parentElement !== root) titleBlock = titleBlock.parentElement;
    if (titleBlock.parentElement !== root) return unknown;
    const empties = Array.from(root.children).filter(el => has(el, 'Empty_empty__') && visible(el));
    if (!empties.length) return {ready: true, empty: false};
    if (empties.length !== 1) return unknown;
    const empty = empties[0];
    const descriptions = Array.from(empty.querySelectorAll('p')).filter(el =>
        has(el, 'Empty_description__') && visible(el) && norm(el.innerText) === '暂无图片');
    if (descriptions.length !== 1 || norm(empty.innerText) !== '暂无图片') return unknown;
    const headers = Array.from(root.children).filter(el => has(el, 'PicturesShow_PicturesShow_main-headSearch__'));
    if (headers.length !== 1) return unknown;
    // 空态插画是实测固定 PNG；结果图、其它空态或新增未知区域均不能证明全库无结果。
    const art = 'O1CN01HUSv4X1vIkbFwANRb_!!6000000006150-2-tps-400-400.png';
    const imgs = Array.from(empty.querySelectorAll('img'));
    if (imgs.length !== 1 || !(imgs[0].getAttribute('src') || '').endsWith('/' + art)) return unknown;
    if (Array.from(root.querySelectorAll('img')).some(img => visible(img) && !empty.contains(img) && !headers[0].contains(img))) return unknown;
    if (Array.from(root.children).some(el => visible(el) && el !== empty &&
        el !== titleBlock && el !== headers[0])) return unknown;
    return {ready: true, empty: true};
}"""

# 同一次只读 evaluate 取得查询状态和图片身份，避免两个 DOM 快照之间切换结果。
LIBRARY_REVALIDATE_JS = "args => { const state = (" + LIBRARY_SEARCH_STATE_JS + ")(args.word); const rows = (" + DUPLICATE_IMAGES_JS + ")({...args, searchScoped: true}); return {state, rows}; }"


def load_preupload_module(ledger_path, staging_dir):
    """每个实例独立命名空间，导入时就绑定正确的默认台账参数。

    原导入只增加 sys.path 并建立常量/定义，不启动浏览器、不读台账。
    执行未改动的原文件并恢复 sys.path；compile/exec 不写 scripts/__pycache__。
    __name__ 不是 __main__，绝不进入命令行入口、run、素材遍历或视频流程。
    """
    ledger_path, staging_dir = own_data_path(ledger_path), own_data_path(staging_dir)
    source = Path(__file__).resolve().parents[2] / 'scripts' / 'preupload.py'
    module = ModuleType('toolbox._isolated_preupload')
    module.__file__ = str(source)
    previous_paths = list(sys.path)
    try:
        with ledger_environment(ledger_path):
            exec(compile(source.read_text(encoding='utf-8'), str(source), 'exec'), module.__dict__)
    finally:
        sys.path[:] = previous_paths
    module.STAGING = staging_dir
    return module


class _GuardedPage:
    """沿原 Uploader.guard 的检查时机增加原有登录/风控守卫，并保留验证码异常。"""
    def __init__(self, page, legacy, log):
        self.page, self.legacy, self.log = page, legacy, log

    def __getattr__(self, name):
        return getattr(self.page, name)

    async def evaluate(self, expression, *args, **kwargs):
        result = await self.page.evaluate(expression, *args, **kwargs)
        if expression == self.legacy.CAPTCHA_JS and not result:
            await listing.guard_page(self.page)
            if await listing.risk_widget_visible(self.page):
                raise DriverError('captcha', '素材中心出现验证码或风控滑块，请人工处理，整批停止')
        return result

    async def screenshot(self, *args, **kwargs):
        try:
            return await self.page.screenshot(*args, **kwargs)
        except Exception as exc:
            # 原 guard 先截图再抛 CaptchaStop；截图失败不能把验证码降成普通故障。
            try:
                self.log('验证码截图失败（不覆盖人工介入原因）：' + str(exc))
            except Exception:
                pass
            return None


class ImagePreuploader:
    def __init__(self, ledger_path, staging_dir, log=None):
        self.ledger_path = own_data_path(ledger_path)
        self.staging_dir = own_data_path(staging_dir)
        self.log = log or (lambda message: None)
        self.legacy = load_preupload_module(self.ledger_path, self.staging_dir)

    async def lookup_duplicates(self, page, item_id, module, material):
        """本模块只搜一次，只用当前可见结果作证；不读写台账，不上传或翻页。"""
        names = validate_image_names(item_id, module, material)
        prefix = names[0].rsplit('_', 1)[0] + '_'
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        up = self.legacy.Uploader(_GuardedPage(page, self.legacy, self.log), self.log)
        try:
            await up.open_home()
            await up.search_names(prefix)
            rows = await page.evaluate(DUPLICATE_IMAGES_JS, {'prefix': prefix, 'names': names})
            await up.guard('读取同名副本后')
        except self.legacy.CaptchaStop as exc:
            raise DriverError('captcha', str(exc), module=module) from exc
        except RuntimeError as exc:
            if '素材中心连续 3 次打不开' in str(exc):
                raise DriverError('timeout', str(exc), module=module) from exc
            raise
        result = {name: [] for name in names}
        for row in rows or []:
            if not isinstance(row, dict) or row.get('name') not in result:
                continue
            key = image_file_key(row.get('src'))
            if key is not None and key not in result[row['name']]:
                result[row['name']].append(key)
        return result

    def _plan(self, item_id, module, material, done):
        names = validate_image_names(item_id, module, material)
        kind = {'detail': 'detail', 'sku_images': 'sku'}.get(module)
        if kind is None:
            kind = IMAGE_CARDS[module][1]
        items, todo, have, conflicts = [], [], [], []
        for name, source in zip(names, material.files):
            source = Path(source)
            item = {'name': name, 'src': source, 'kind': kind,
                    'md5': self.legacy.md5_of(source), 'size': source.stat().st_size}
            items.append(item)
            previous = done.get(name)
            if previous is None:
                todo.append(item)
            elif previous.get('md5') == item['md5']:
                have.append(item)
            else:
                conflicts.append(item)
        if module == 'sku_images':
            # MD5 读取期间源文件也可能改变，不能把旧指纹与新内容装成上传计划。
            _validate_sku_material(material)
        if conflicts:
            raise DriverError('deterministic', '同名图片内容与预传台账 md5 不一致：' +
                              '、'.join(item['name'] for item in conflicts), module=module)
        return {'product': item_id, 'code': listing.image_code(_image_info(item_id, material)),
                'items': items, 'todo': todo, 'have': have, 'conflicts': [], 'problems': []}

    def response_keys(self, item_id, module, material):
        """页面替换所需的强身份；不把旧查库/未知来源记录提升为上传回执。"""
        done = self.legacy.load_ledger()
        plan = self._plan(item_id, module, material, done)
        keys = []
        for item in plan['items']:
            record = done.get(item['name'])
            key = image_file_key(record.get('url')) if record else None
            if (not record or record.get('via') != 'response' or not key
                    or record.get('md5') != item['md5']):
                raise DriverError('invalid_material', '缺少可核对的上传响应，不进入 SKU 编辑：' + item['name'], module=module)
            keys.append(key)
        return keys

    async def _revalidate(self, up, module, plan, done, budget):
        """正向命中必须键一致；首页未命中只可用有上限的精确空态确认。"""
        if not plan['have']:
            return
        names = [item['name'] for item in plan['have']]
        prefix = names[0].rsplit('_', 1)[0] + '_'

        async def search(word):
            text = await up.search_names(word)
            snapshot = await up.page.evaluate(LIBRARY_REVALIDATE_JS,
                                              {'prefix': prefix, 'names': names, 'word': word})
            rows = snapshot.get('rows') if isinstance(snapshot, dict) else None
            state = snapshot.get('state') if isinstance(snapshot, dict) else None
            await up.guard('核对远端素材后')
            if (not isinstance(state, dict) or state.get('ready') is not True
                    or not isinstance(text, str) or not isinstance(rows, list)):
                raise DriverError('deterministic', '素材搜索结果不确定，停止预传', module=module)
            keys = {name: set() for name in names}
            for row in rows:
                if isinstance(row, dict) and row.get('name') in keys:
                    key = image_file_key(row.get('src'))
                    if key:
                        keys[row['name']].add(key)
            return state.get('empty') is True, keys

        def empty(confirmed, keys):
            return confirmed and not any(keys.values())

        text, keys = await search(prefix)
        all_missing = empty(text, keys)
        missing = []
        for item in plan['have']:
            name = item['name']
            if all_missing:
                missing.append(item)
                continue
            record = done[name]
            expected = image_file_key(record.get('url'))
            if expected and expected in keys[name]:
                continue
            # 旧 search 记录无强身份；不能把任意同名副本提升为原回执。
            if budget[0] <= 0:
                raise DriverError('deterministic', '远端素材精确查询已达上限，停止预传', module=module)
            budget[0] -= 1
            await self.legacy.nap(2, 5)
            text, exact = await search(name.rsplit('.', 1)[0])
            if expected and expected in exact[name]:
                continue
            # 同名异键可能分页，绝不把首页没看到旧键当删除；空白/未知空态也不算缺失。
            if not empty(text, exact):
                raise DriverError('deterministic', '无法确认远端图片是否缺失：' + name, module=module)
            missing.append(item)
        if missing:
            plan['have'] = [item for item in plan['have'] if item not in missing]
            plan['todo'].extend(missing)
            # 一次恢复只传一轮，必须拿到本轮响应；未知结果不继续堆同名副本。
            plan['require_response'] = True
            self.log('远端已确认缺失，补传 ' + str(len(missing)) + ' 张图片')

    async def prepare(self, page, item_id, materials):
        done = self.legacy.load_ledger()
        plans = [(module, self._plan(item_id, module, materials[module], done))
                 for module in MODULE_ORDER if module in materials and module in IMAGE_PREPARATION_MODULES]
        if not plans:
            return {}
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        up = self.legacy.Uploader(_GuardedPage(page, self.legacy, self.log), self.log)
        current = plans[0][0]
        budget = [self.legacy.MAX_SINGLE_SEARCH]
        try:
            await up.open_home()
            for current, plan in plans:
                await self._revalidate(up, current, plan, done, budget)
            for index, (current, plan) in enumerate(plans):
                if current == 'sku_images':
                    _validate_sku_material(materials[current])
                result = await self.legacy.upload_product(up, plan, self.log)
                if current == 'sku_images':
                    _validate_sku_material(materials[current])
                self.legacy.append_ledger({'type': 'product', 'product': item_id, 'module': current,
                                           'code': plan['code'], 'total': len(plan['items']), **result})
                if result.get('status') != 'ready' or result.get('missing'):
                    raise DriverError('deterministic', '图片预传未全部成功：' +
                                      (result.get('note') or str(result)), module=current)
                if plan.get('require_response'):
                    receipts = result.get('responses', {})
                    plan['responses'] = receipts
                    for item in plan['todo']:
                        receipt = receipts.get(item['name'], {})
                        if receipt.get('via') != 'response' or not image_file_key(receipt.get('url')):
                            raise DriverError('deterministic', '补传缺少本次上传回执：' + item['name'], module=current)
                if index + 1 < len(plans):
                    await self.legacy.nap(5, 15)
        except self.legacy.CaptchaStop as exc:
            raise DriverError('captcha', str(exc), module=current) from exc
        except RuntimeError as exc:
            if '「上传至」下拉里没有文件夹「自动上架」' in str(exc):
                raise DriverError('deterministic', '请先在图片空间建一个名为「自动上架」的文件夹。' + str(exc),
                                  module=current) from exc
            if '素材中心连续 3 次打不开' in str(exc):
                raise DriverError('timeout', str(exc), module=current) from exc
            raise
        done = self.legacy.load_ledger()
        keys = {}
        for module, plan in plans:
            keys[module] = []
            for item in plan['items']:
                record = done.get(item['name'])
                if record is None or record.get('md5') != item['md5']:
                    raise DriverError('deterministic', '预传成功记录缺失或 md5 不一致：' + item['name'], module=module)
                key = image_file_key(record.get('url')) if record.get('via') != 'search' else None
                receipt = plan.get('responses', {}).get(item['name'])
                if receipt and (record.get('via') != 'response' or key != image_file_key(receipt.get('url'))):
                    raise DriverError('deterministic', '补传台账与本次响应不一致：' + item['name'], module=module)
                if key is None and record.get('via') != 'search':
                    raise DriverError('mismatch', '预传响应缺少可识别的文件键，不能核对：' + item['name'], module=module)
                keys[module].append(key)
        return keys
