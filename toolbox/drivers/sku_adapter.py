"""已探查的 SKU 颜色图添加与替换；不创建规格、不填写 SKU 搜索主图、不提交商品。"""
from copy import deepcopy
import inspect
import re
import time
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from toolbox.compat import sanitize
from toolbox.core.validation import validate_item_id
from toolbox.engine.driver import ATTENTION_KINDS, DriverError
from .image_adapter import image_file_key, validate_image_names
from .image_search import exact_image_card
from .page_evidence import read_current_field, require_anchored_menu, validate_anchored_menu
from toolbox.drivers.page_ops import (
    CARD_IMAGE_SOURCES_JS, guard_page, risk_widget_visible, selector_search,
    SELECTOR_IMAGE_SEARCH,
)


COLOR_INPUT = 'input[placeholder="主色(必选)"]'
FALLBACK_COLOR_INPUT = 'input:not([type]):not([placeholder*="备注"]),input[type="text"]:not([placeholder*="备注"])'
COLOR_ROW = '.sell-color-item-wrap:visible'
COLOR_UPLOAD = '.sell-color-option-image-upload:visible'
# 样式类不能证明图片身份；只在颜色行专用上传容器内读取活动图片，随后与模型核对。
COLOR_IMAGE = '.sell-color-option-image-upload:visible img:visible'
COLOR_EMPTY = '.sell-color-option-image-empty:visible'
COLOR_ENTRY = '.sell-color-option-image-upload:visible .sell-color-option-image-entry:visible'
COLOR_BADGE = '.sell-color-option-image-upload:visible .image-count-badge'
COLOR_PANEL = '.sell-color-option-image-dropdown:visible'
PANEL_CLOSING_RE = re.compile(r'(?:expandOut|fadeOut)')
IMAGE_MENU = 'ul.sell-component-material-item-media-operator'
COLOR_PROP = 'p-1627207'
SALE_PROP_RE = re.compile(r'^p-[1-9][0-9]*$')
EXIT_TEXT = '您本次执行的操作未提交生效，确认退出？'
INPUTS_JS = """es => es.filter(e => !e.closest('.next-drawer') && !e.closest('.next-select-search') && e.type !== 'hidden' && e.type !== 'file').map(e => ({
    name:e.name, type:e.type, placeholder:e.placeholder, value:e.value,
    checked:e.checked, disabled:e.disabled
}))"""
DRAWER_INPUTS_JS = """es => es.map(e => ({name:e.name,type:e.type,placeholder:e.placeholder,
    value:e.value,checked:e.checked,disabled:e.disabled}))"""
DRAWER_TRANSIENT_NONE_FIELDS = frozenset({'_originalIndex', 'skuSpecification', 'skuTitle', 'skuUniqueName'})


def _row_metadata(expected, actual, index, drawer):
    """共享主页面/抽屉新增字段归一化；索引只允许抽屉中的严格行号。"""
    allowed = DRAWER_TRANSIENT_NONE_FIELDS if drawer else DRAWER_TRANSIENT_NONE_FIELDS - {'_originalIndex'}
    return {field: actual[field] for field in set(actual) - set(expected) if field in allowed
            and (type(actual[field]) is int and actual[field] == index
                 if field == '_originalIndex' else actual[field] is None)}


def fail(message, kind='mismatch'):
    raise DriverError(kind, message, module='sku_images')


def _sale_properties(model):
    if not isinstance(model, list) or not model:
        fail('SKU 当前模型为空或不是已知列表结构')
    common, image_props = None, set()
    for row in model:
        if not isinstance(row, dict):
            fail('SKU 行结构无法识别')
        props = row.get('props')
        if not isinstance(props, list) or any(not isinstance(p, dict) for p in props):
            fail('SKU 规格属性无法识别')
        names = [p.get('name') for p in props]
        if (any(not isinstance(n, str) or not SALE_PROP_RE.fullmatch(n) for n in names)
                or len(set(names)) != len(names) or not names):
            fail('SKU 颜色属性身份缺失或不唯一')
        if common is not None and common != set(names):
            fail('SKU 颜色属性身份缺失或不唯一')
        common = set(names)
        image_props.update(p['name'] for p in props if 'img' in p or 'pix' in p)
    if not common or image_props - common:
        fail('SKU 颜色属性身份缺失或不唯一')
    if len(image_props) > 1:
        fail('SKU 模型存在多个带图销售属性，停止换图：' + '、'.join(sorted(image_props)))
    return common, image_props


def resolve_color_prop(model, *, prop_name=None, visible_names=None):
    """只接受行间一致且唯一的带图销售属性；不按属性顺序猜测。"""
    common, image_props = _sale_properties(model)
    if prop_name is not None:
        if not isinstance(prop_name, str) or prop_name not in common or image_props - {prop_name}:
            fail('SKU 颜色属性身份缺失或不唯一')
        return prop_name
    if image_props:
        return next(iter(image_props))
    if visible_names is not None:
        if not isinstance(visible_names, (set, frozenset, list, tuple)) or any(
                not isinstance(name, str) or not name for name in visible_names):
            fail('SKU 颜色属性身份缺失或不唯一')
        visible = set(visible_names)
        matches = []
        for name in common:
            texts = [p.get('text') for row in model for p in row['props'] if p['name'] == name]
            if visible and all(isinstance(t, str) and t for t in texts) and set(texts) == visible:
                matches.append(name)
        if len(matches) == 1:
            return matches[0]
        fail('SKU 颜色属性身份缺失或不唯一')
    if COLOR_PROP in common:
        return COLOR_PROP
    fail('SKU 颜色属性身份缺失或不唯一')


def model_colors(model, *, prop_name=None, visible_names=None):
    """按真实属性身份归并同色多尺码；不把隐藏表格行当成额外颜色。"""
    prop_name = resolve_color_prop(model, prop_name=prop_name, visible_names=visible_names)
    result = {}
    identities = set()
    for row in model:
        if not isinstance(row, dict):
            fail('SKU 行结构无法识别')
        identity = (str(row.get('skuId', '')), row.get('salePropKey'))
        if (not identity[0].isdigit() or int(identity[0]) <= 0
                or not isinstance(identity[1], str) or not identity[1]
                or identity in identities):
            fail('SKU ID 或规格键缺失、重复，停止换图')
        identities.add(identity)
        props = row.get('props')
        if not isinstance(props, list) or any(not isinstance(p, dict) for p in props):
            fail('SKU 规格属性无法识别')
        color_props = [p for p in props if p.get('name') == prop_name]
        if len(color_props) != 1:
            fail('SKU 颜色属性身份缺失或不唯一')
        prop = color_props[0]
        color = prop.get('text')
        url = prop.get('img')
        key = image_file_key(url)
        if not isinstance(color, str) or not color:
            fail('SKU 颜色名为空或无法识别')
        if url is not None and url != '' and not key:
            fail('颜色 {} 的原图片地址无法识别，不能视为空槽'.format(color))
        evidence = {'color': color, 'key': key, 'url': url, 'value': prop.get('value')}
        if color in result:
            if any(result[color][field] != evidence[field] for field in ('key', 'value')):
                fail('同色不同尺码的图片或属性身份不一致：' + color)
        else:
            result[color] = evidence
    return result


def _check_model(before, after, replacements, *, drawer=False, expected_pix=None, prop_name=None):
    """仅允许目标颜色 img 和与源文件一致的 pix 改变，保护其他原字段。"""
    prop_name = resolve_color_prop(before, prop_name=prop_name)
    prior, current = model_colors(before, prop_name=prop_name), model_colors(after, prop_name=prop_name)
    if set(prior) != set(current) or len(before) != len(after):
        fail('SKU 颜色或行数发生变化')
    if set(replacements) - set(prior):
        fail('替换颜色不在原 SKU 模型中')
    for index, (old, new) in enumerate(zip(before, after)):
        expected = deepcopy(old)
        for prop in expected['props']:
            if prop.get('name') == prop_name and prop['text'] in replacements:
                actual_prop = next(p for p in new['props'] if p.get('name') == prop_name)
                if image_file_key(actual_prop.get('img')) != replacements[prop['text']]:
                    fail('SKU 颜色图片未按目标回填：' + prop['text'])
                prop['img'] = actual_prop['img']
                color = prop['text']
                if expected_pix is not None and color in expected_pix and 'pix' in actual_prop:
                    pix = expected_pix[color]
                    if (not isinstance(pix, str) or not re.fullmatch(r'[1-9][0-9]*x[1-9][0-9]*', pix)
                            or actual_prop['pix'] != pix):
                        fail('SKU 目标图片尺寸元数据与本次素材不一致：' + color)
                    prop['pix'] = pix
        extra = set(new) - set(expected)
        # 三个可选空元数据可在回填后的异步渲染中补齐，主页面/抽屉共用。
        # 只允许从缺失到严格 None；已存在字段仍走下方完整比较。
        allowed = DRAWER_TRANSIENT_NONE_FIELDS if drawer else DRAWER_TRANSIENT_NONE_FIELDS - {'_originalIndex'}
        if extra - allowed:
            fail('SKU 出现未识别新增字段，停止：' + '、'.join(sorted(extra - allowed)))
        metadata = _row_metadata(expected, new, index, drawer)
        if extra - set(metadata):
            fail('SKU 新增字段不符合探查值：' + '、'.join(sorted(extra - set(metadata))))
        expected.update(metadata)
        if expected != new:
            fail('SKU ID、规格、价格、库存或其他原有字段发生变化')
    return True


def _diff_value(value):
    """先去除所有 URL 查询/片段，再脱敏，最后裁剪；不截断后再脱敏。"""
    from toolbox.report.diagnostics import diagnostic_data
    value = diagnostic_data(value)
    if isinstance(value, str):
        def clean_url(match):
            try:
                parts = urlsplit(match.group(0))
                return '{}{}{}'.format(parts.scheme + ':' if parts.scheme else '',
                                      '//' + parts.netloc.rsplit('@', 1)[-1], parts.path)
            except ValueError:
                return '[无效URL]'
        value = re.sub(r'(?:https?://|//)[^\s\"\'<>]+',
                       clean_url, value)
        return sanitize(value)[:300]
    if isinstance(value, dict):
        return {str(_diff_value(str(k))): _diff_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_diff_value(v) for v in value[:20]]
    return value


def explain_model_diff(before, after, replacements, *, drawer=False, expected_pix=None, prop_name=None):
    """逐字段解释不被许可的变化，行号从 1 开始，返回值可直接写入诊断文件。"""
    try:
        prop_name = resolve_color_prop(before, prop_name=prop_name)
    except DriverError:
        prop_name = None
    diffs = []
    missing = '[字段缺失]'
    def add(index, old_row, field, old, new):
        props = old_row.get('props', []) if isinstance(old_row, dict) else []
        props = props if isinstance(props, list) else []
        label = ' / '.join(str(p.get('text', '')) for p in props if isinstance(p, dict))
        private = re.search(r'cookie|token|password|passwd|pwd|secret|authorization|api.?key|session|credential|signature|(?:^|\.)(?:sign|key)$', field, re.I)
        old, new = ('***', '***') if private else (_diff_value(old), _diff_value(new))
        entry = dict(row_index=index + 1, sku_id=_diff_value(str(old_row.get('skuId', ''))) if isinstance(old_row, dict) else '',
                     spec_label=_diff_value(label), kind='field_changed', field=_diff_value(field), before=old, after=new)
        entry['summary'] = _diff_value('第 {row_index} 行 skuId={sku_id} [{spec_label}] {field}: {before!r} -> {after!r}'.format(**entry))
        diffs.append(entry)
    def walk(index, row, field, old, new):
        if type(old) is type(new) and old == new:
            return
        if isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(set(old) | set(new), key=str):
                walk(index, row, field + '.' + str(key) if field else str(key), old.get(key, missing), new.get(key, missing))
        elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
            for i, (left, right) in enumerate(zip(old, new)):
                walk(index, row, '{}[{}]'.format(field, i), left, right)
        else:
            add(index, row, field, old, new)
    left = before if isinstance(before, list) else [before]
    right = after if isinstance(after, list) else [after]
    for index in range(max(len(left), len(right))):
        old = left[index] if index < len(left) else {}
        new = right[index] if index < len(right) else {}
        expected = deepcopy(old)
        if isinstance(expected, dict) and isinstance(new, dict):
            props = expected.get('props')
            actual_props = new.get('props')
            for prop in props if isinstance(props, list) else []:
                if (prop_name is None or not isinstance(prop, dict) or prop.get('name') != prop_name
                        or not isinstance(prop.get('text'), str) or prop.get('text') not in replacements):
                    continue
                actual = next((p for p in (actual_props if isinstance(actual_props, list) else [])
                               if isinstance(p, dict) and p.get('name') == prop_name), {})
                color = prop['text']
                key = replacements[color]
                prop['img'] = actual.get('img') if image_file_key(actual.get('img')) == key else key
                if expected_pix is not None and color in expected_pix and 'pix' in actual:
                    prop['pix'] = expected_pix[color]
            expected.update(_row_metadata(expected, new, index, drawer))
        walk(index, old, '', expected, new)
    if not diffs:
        add(0, left[0] if left else {}, 'model_identity', before, after)
    return diffs


def check_model(before, after, replacements, *, drawer=False, expected_pix=None, prop_name=None):
    try:
        return _check_model(before, after, replacements, drawer=drawer, expected_pix=expected_pix, prop_name=prop_name)
    except DriverError as error:
        diffs = explain_model_diff(before, after, replacements, drawer=drawer,
                                   expected_pix=expected_pix, prop_name=prop_name)
        enriched = DriverError(error.kind, _diff_value(str(error)) + '（' + '；'.join(d['summary'] for d in diffs[:3]) + '）',
                               module='sku_images')
        enriched.details = {'module': 'sku_images', 'diffs': diffs}
        raise enriched from error


def expected_mapping(item_id, material, keys):
    names = validate_image_names(item_id, 'sku_images', material)
    colors = material.payload['colors']
    if (not isinstance(keys, (list, tuple)) or len(keys) != len(colors)
            or any(not isinstance(key, str) or image_file_key(key) != key for key in keys)):
        fail('SKU 图片缺少与素材逐项对应的有效预传文件键', 'invalid_material')
    if len(set(keys)) != len(keys):
        fail('不同颜色的预传文件键重复，无法证明颜色映射', 'invalid_material')
    result = {}
    for color, name, key, path in zip(colors, names, keys, material.files):
        with Image.open(path) as image:
            width, height = image.size
        result[color] = {'name': name, 'key': key, 'pix': '{}x{}'.format(width, height)}
    return result


class SkuImageAdapter:
    def __init__(self, page, item_id, guard=None, log=None, *, recent=None, confirm_missing=None):
        validate_item_id(item_id, min_item_id_digits=1)
        self.page, self.item_id = page, item_id
        self.guard = guard
        self._recent, self._confirm_missing = recent, confirm_missing
        self._color_prop = None
        self.log = log or (lambda message: None)
        self.baseline = None
        self.drawer = None
        self.scope = None
        self._drawer_inputs = None
        self._mapping = None
        self._other_before = None

    async def _check(self):
        from uploader.verification import product_id
        if product_id(self.page.url) != self.item_id:
            fail('SKU 编辑页宝贝 ID 与目标不符', 'target_mismatch')
        if self.guard is not None:
            await self.guard()
        else:
            await guard_page(self.page)
            if await risk_widget_visible(self.page):
                fail('页面或选择器出现验证码，请人工处理', 'captcha')

    async def _inputs(self):
        return await self.page.locator('input,textarea').evaluate_all(INPUTS_JS)

    async def _wait_until(self, predicate, *, timeout_ms=10000, interval_ms=200,
                          check_guard=True, message='SKU 页面状态等待超时'):
        """先检查条件；墙钟和累计等待双重有界，兼容无真实等待的离线桩。"""
        deadline, waited = time.monotonic() + timeout_ms / 1000, 0
        while True:
            if check_guard:
                await self._check()
            value = predicate()
            if inspect.isawaitable(value):
                value = await value
            if value:
                return value
            remaining = min(timeout_ms - waited, int((deadline - time.monotonic()) * 1000))
            if remaining <= 0:
                fail(message, 'timeout')
            step = min(interval_ms, remaining)
            await self.page.wait_for_timeout(step)
            waited += step

    async def _button_ready(self, button):
        count = await button.count()
        if count > 1:
            fail('SKU 操作按钮不唯一')
        return (count == 1 and await button.is_visible() and await button.is_enabled()
                and 'next-btn-loading' not in (await button.get_attribute('class') or ''))

    async def _unique(self, locator):
        count = await locator.count()
        if count > 1:
            fail('SKU 页面出现多个目标浮层')
        return count == 1

    async def _color_filled(self, color, key):
        rows = await self._visible_rows(self.scope)
        return color in rows and rows[color]['key'] == key

    async def _other_media(self):
        cards = await self.page.evaluate(CARD_IMAGE_SOURCES_JS)
        if cards is None:
            fail('其他图片卡片的身份不唯一，无法保护原内容')
        # 与 RealDriver._image_snapshot 的只读详情区域来源相同。
        detail = await self.page.evaluate(r"""() => {
            if (!document.querySelector('#sell-field-descRepublicOfSell')) return null;
            return [...document.querySelectorAll('#sell-field-descRepublicOfSell img')]
                .filter(i => !/\.svg/i.test(i.src)).map(i => i.src);
        }""")
        video_count = await self.page.locator('#sell-field-auctionVideos').count()
        if video_count > 1:
            fail('视频字段不唯一，无法保护原内容')
        video = await read_current_field(self.page, 'auctionVideos') if video_count else None
        return {'cards': cards, 'detail': detail, 'video': video}

    async def _check_other_media(self):
        if await self._other_media() != self._other_before:
            fail('SKU 换图时主图、详情图或视频发生变化')

    async def _visible_rows(self, scope):
        rows = scope.locator(COLOR_ROW)
        found = {}
        for index in range(await rows.count()):
            row = rows.nth(index)
            color = row.locator(COLOR_INPUT)
            count = await color.count()
            if count > 1:
                fail('页面颜色行输入框不唯一，停止换图')
            if count == 0:
                # 尺码行也复用 wrapper；只有带图控件的行才参与通用文本输入回退。
                if not await row.locator(COLOR_UPLOAD).count() and not await row.locator(COLOR_EMPTY).count():
                    continue
                candidates = row.locator(FALLBACK_COLOR_INPUT)
                visible = [candidates.nth(i) for i in range(await candidates.count())
                           if await candidates.nth(i).is_visible()]
                if len(visible) > 1:
                    fail('页面颜色行输入框不唯一，停止换图')
                if not visible:
                    continue
                color = visible[0]
            if not await color.is_visible():
                continue
            name = await color.input_value()
            if not name or name in found:
                fail('页面颜色行为空或重复，停止换图')
            image = row.locator(COLOR_IMAGE)
            empty = row.locator(COLOR_EMPTY)
            image_count, empty_count = await image.count(), await empty.count()
            uploads = await row.locator(COLOR_UPLOAD).count()
            entries = await row.locator(COLOR_ENTRY).count()
            badges = await row.locator(COLOR_BADGE).all_text_contents()
            evidence = '（可见图片 {}、空槽 {}、图片容器 {}、入口 {}、张数标记 {}）'.format(
                image_count, empty_count, uploads, entries, [_diff_value(v.strip()) for v in badges])
            if uploads > 1 or entries > 1:
                fail('颜色 {} 的图片控件不唯一{}'.format(name, evidence), 'no_entry')
            # 新 entry 是带张数信息的控件；缺标记或多图不能按一张缩略图推断。
            # 活动容器内隐藏的徽标仍是数量证据，不能当成不存在。
            if ((badges and (len(badges) != 1 or badges[0].strip() != '1' or image_count != 1))
                    or (entries and image_count and not badges)):
                fail('颜色 {} 的图片数量未确认是单图{}'.format(name, evidence), 'no_entry')
            if image_count == 0 and empty_count == 1 and await empty.is_visible():
                src = None
            elif image_count == 1 and empty_count == 0 and await image.is_visible():
                src = await image.get_attribute('src')
                if not image_file_key(src):
                    fail('颜色 {} 的原图片身份无法确认'.format(name))
            else:
                fail('颜色 {} 的图片或空槽入口未验证{}'.format(name, evidence), 'no_entry')
            found[name] = {'row': row, 'image': image, 'empty': empty, 'url': src, 'key': image_file_key(src),
                           'image_route': 'panel' if entries else 'direct'}
        return found

    async def read(self, *, readonly=False):
        try:
            await self._check()
            field = self.page.locator('#sell-field-sku')
            if await field.count() != 1:
                fail('未找到唯一 SKU 字段', 'no_entry')
            if await self.page.locator('.next-drawer:visible').count():
                fail('存在未关闭的规格抽屉，停止读取主 SKU 结果')
            model = await read_current_field(self.page, 'sku')
            rows = await self._visible_rows(self.page)
            edit = field.get_by_text('编辑规格', exact=True)
            if rows:
                route = 'inline'
                prop = resolve_color_prop(model, prop_name=self._color_prop, visible_names=set(rows))
                colors = model_colors(model, prop_name=prop)
                self._check_rows(rows, colors)
            elif await edit.count() == 1 and await edit.is_visible():
                route = 'drawer'
                # 无 img/pix 且非默认属性时，必须从真实带图编辑行取得身份。
                try:
                    prop = resolve_color_prop(model, prop_name=self._color_prop)
                except DriverError:
                    common, image_props = _sale_properties(model)
                    if self._color_prop is not None or image_props or COLOR_PROP in common:
                        raise
                    if readonly:
                        fail('只读巡检无法打开规格抽屉识别带图属性', 'no_entry')
                    inputs = await self._inputs()
                    await self._open_drawer()
                    rows = await self._visible_rows(self.drawer)
                    prop = resolve_color_prop(model, visible_names=set(rows))
                    self._check_rows(rows, model_colors(model, prop_name=prop))
                    await self._cancel_drawer()
                    if await read_current_field(self.page, 'sku') != model or await self._inputs() != inputs:
                        fail('取消规格读取后原 SKU 或表单值发生变化')
                colors = model_colors(model, prop_name=prop)
            else:
                fail('当前 SKU 图片入口未接入；仅支持主页面颜色行或编辑规格抽屉', 'no_entry')
            self._color_prop = prop
            return {'entry': True, 'route': route, 'colors': list(colors), 'color_prop': prop,
                    'images': list(colors.values()), 'model': model, 'inputs': await self._inputs(),
                    'sku_inputs': await field.locator('input,textarea').evaluate_all(INPUTS_JS)}
        except DriverError as exc:
            if exc.kind not in ATTENTION_KINDS and exc.kind not in ('target_mismatch', 'timeout') and not exc.item_failure:
                raise DriverError(
                    exc.kind,
                    str(exc),
                    exc.screenshot_path,
                    module=exc.module or 'sku_images',
                    item_failure=True,
                ) from exc
            raise

    async def _open_drawer(self):
        edit = self.page.locator('#sell-field-sku').get_by_text('编辑规格', exact=True)
        await edit.scroll_into_view_if_needed()
        await self._wait_until(lambda: self._button_ready(edit), message='编辑规格入口未就绪')
        await edit.click()
        self.drawer = self.page.locator('.next-drawer:visible')
        await self._wait_until(lambda: self._unique(self.drawer), message='编辑规格未打开唯一抽屉')

    @staticmethod
    def _check_rows(rows, colors):
        if set(rows) != set(colors):
            fail('颜色编辑区与 SKU 模型的颜色集合不一致')
        if any(rows[color]['key'] != colors[color]['key'] for color in colors):
            fail('颜色编辑区图片与 SKU 模型不一致')

    async def prepare(self, material, expected_keys):
        mapping = expected_mapping(self.item_id, material, expected_keys)
        if self.baseline is not None:
            if mapping != self._mapping:
                fail('SKU 操作期间素材映射发生变化', 'invalid_material')
            return self.baseline
        baseline = await self.read()
        missing = set(mapping) - set(baseline['colors'])
        if missing:
            raise DriverError('invalid_material', '素材颜色未精确匹配页面：' + '、'.join(sorted(missing)),
                              module='sku_images', item_failure=True)
        self.baseline = baseline
        self._mapping = mapping
        self._other_before = await self._other_media()
        if baseline['route'] == 'drawer':
            await self._open_drawer()
            self.scope = self.drawer
            self._drawer_inputs = await self.drawer.locator('input,textarea').evaluate_all(DRAWER_INPUTS_JS)
        else:
            self.scope = self.page
        await self._check()
        rows = await self._visible_rows(self.scope)
        prop = resolve_color_prop(baseline['model'], prop_name=baseline.get('color_prop'), visible_names=set(rows))
        baseline['color_prop'] = self._color_prop = prop
        self._check_rows(rows, model_colors(baseline['model'], prop_name=prop))
        if await self._inputs() != baseline['inputs']:
            fail('打开规格编辑区时原表单值发生变化')
        await self._check_other_media()
        return baseline

    async def _new_selector(self, previous, *, batch=False, panel=False):
        async def fresh_selector():
            fresh = [frame for frame in self.page.frames if not frame.is_detached()
                     and 'sucai-selector-ng/index' in frame.url
                     and all(frame is not old for old in previous)]
            if len(fresh) > 1:
                fail('本次出现多个新图片选择器，无法确认目标')
            if fresh:
                frame = fresh[0]
                query = parse_qs(urlsplit(frame.url).query)
                known = (query.get('max') == ['1'] and query.get('type') == ['pic'])
                if batch:
                    known = (known and not frame.name and query.get('realTimeSelect') == ['true']
                             and query.get('realtime') == ['true'] and query.get('needClose') == ['false'])
                elif panel:
                    known = (known and frame.name == 'salePropsDropdownMain'
                             and query.get('realTimeSelect') == ['false']
                             and query.get('realtime') == ['true'] and query.get('needClose') == ['false'])
                else:
                    known = known and frame.name == 'saleProps' and query.get('realTimeSelect') == ['false']
                if not known:
                    fail('SKU 图片选择器参数不符合已探查路径')
                return frame
            return None
        return await self._wait_until(fresh_selector, message='SKU 图片选择器未新建')

    async def _search_wait(self, seconds):
        await self.page.wait_for_timeout(int(seconds * 1000))

    async def _pick_image(self, frame, expected):
        box = frame.locator(SELECTOR_IMAGE_SEARCH + ':visible')
        await self._wait_until(lambda: self._button_ready(box), message='SKU 图片搜索框未就绪')
        card = await exact_image_card(
            self.page, frame, box, expected['name'], expected['key'], module='sku_images',
            file_key=image_file_key, search=selector_search, guard=self._check,
            wait=self._search_wait, recent=self._recent, confirm_missing=self._confirm_missing)
        await card.click()

        async def selected():
            # 仅供独立卡片测试桩；真实页面总有外层定位上下文。
            if not hasattr(self.page, 'locator'):
                return image_file_key(await card.locator('img').get_attribute('src')) == expected['key']
            if parse_qs(urlsplit(frame.url).query).get('realTimeSelect') == ['true']:
                dialog = self.page.locator('.batch-fill-sku-image-dialog:visible')
                if not await self._unique(dialog):
                    return False
                focused = dialog.locator('.sku-item.focused .sku-text')
                if not await self._unique(focused):
                    return False
                color = await focused.text_content()
                rows = await self._batch_rows(dialog)
                return color in rows and rows[color]['key'] == expected['key']
            return await self._button_ready(frame.get_by_role('button', name='确定（1）', exact=True))
        await self._wait_until(selected, message='SKU 选图未生效')

    async def _check_color_change(self, color, expected, before):
        after = await self._visible_rows(self.scope)
        if set(before) != set(after) or after[color]['key'] != expected['key']:
            fail('SKU 目标颜色未正确回填：' + color)
        if any(before[key]['url'] != after[key]['url'] for key in before if key != color):
            fail('替换 SKU 图片时其他颜色被改变')
        if await self._inputs() != self.baseline['inputs']:
            fail('替换 SKU 图片时原表单值发生变化')
        if self.drawer is not None:
            if await self.drawer.locator('input,textarea').evaluate_all(DRAWER_INPUTS_JS) != self._drawer_inputs:
                fail('替换 SKU 图片时抽屉规格或勾选项发生变化')
            if await read_current_field(self.page, 'sku') != self.baseline['model']:
                fail('外层规格确认前主 SKU 模型意外变化')
        await self._check_other_media()
        self.log('SKU 颜色图已回填：' + color)

    async def _batch_rows(self, dialog):
        result = {}
        rows = dialog.locator('.sku-item')
        for index in range(await rows.count()):
            row = rows.nth(index)
            text = row.locator('.sku-text')
            if await text.count() != 1 or not await text.is_visible():
                fail('新增 SKU 弹窗颜色行无法可靠读取')
            name = await text.text_content()
            if not name or name in result:
                fail('新增 SKU 弹窗颜色为空或重复')
            slots = row.locator('.sku-images-area .sku-image-container')
            if await slots.count() != 1:
                fail('新增 SKU 弹窗图片槽不唯一')
            images, empty = slots.locator('img'), slots.locator('.image-placeholder')
            image_count, empty_count = await images.count(), await empty.count()
            if image_count == 0 and empty_count == 1:
                key = None
            elif image_count == 1 and empty_count == 0:
                key = image_file_key(await images.get_attribute('src'))
                if key is None:
                    fail('新增 SKU 弹窗原图身份不明')
            else:
                fail('新增 SKU 弹窗图片或空槽状态不明')
            result[name] = {'row': row, 'key': key}
        return result

    async def _add_empty_color(self, color, expected, before):
        """实测空槽路径：批量弹窗即时选图，外层确定才写回当前编辑页。"""
        dialog = self.page.locator('.batch-fill-sku-image-dialog:visible')
        if await dialog.count():
            fail('存在未关闭的 SKU 填图弹窗')
        model_before = await read_current_field(self.page, 'sku')
        previous = tuple(self.page.frames)
        target = before[color]['empty']
        await target.scroll_into_view_if_needed()
        await self._wait_until(lambda: target.is_visible(), message='SKU 空槽入口未就绪')
        current = await self._visible_rows(self.scope)
        if {k: v['url'] for k, v in current.items()} != {k: v['url'] for k, v in before.items()}:
            fail('打开新增入口前 SKU 图片状态已变化')
        await target.click()
        frame = await self._new_selector(previous, batch=True)
        if await dialog.count() != 1:
            fail('新增 SKU 未打开唯一批量填图弹窗')
        owner = dialog.locator('iframe')
        if await owner.count() != 1 or await owner.get_attribute('src') != frame.url:
            fail('新增 SKU 选择器不属于本次填图弹窗')
        pending = await self._batch_rows(dialog)
        if ({k: v['key'] for k, v in pending.items()}
                != {k: v['key'] for k, v in before.items()}):
            fail('新增 SKU 弹窗与原颜色图片不一致')
        await pending[color]['row'].click()
        focused = dialog.locator('.sku-item.focused .sku-text')
        if await focused.count() != 1 or await focused.text_content() != color:
            fail('新增 SKU 目标颜色未唯一选中')
        await self._pick_image(frame, expected)
        filled = await self._batch_rows(dialog)
        wanted = {k: v['key'] for k, v in before.items()}
        wanted[color] = expected['key']
        if {k: v['key'] for k, v in filled.items()} != wanted:
            fail('新增 SKU 弹窗填图未成功或其他颜色被改变')
        current = await self._visible_rows(self.scope)
        if {k: v['url'] for k, v in current.items()} != {k: v['url'] for k, v in before.items()}:
            fail('新增 SKU 在外层确认前意外写入页面')
        check_model(model_before, await read_current_field(self.page, 'sku'), {}, prop_name=self._color_prop)
        if await self._inputs() != self.baseline['inputs']:
            fail('新增 SKU 确认前原表单值发生变化')
        await self._check_other_media()
        confirm = dialog.get_by_role('button', name='确定', exact=True)
        await self._wait_until(lambda: self._button_ready(confirm), message='新增 SKU 外层确认按钮未就绪')
        await self._check()
        if {k: v['key'] for k, v in (await self._batch_rows(dialog)).items()} != wanted:
            fail('新增 SKU 确认前图片身份发生变化')
        check_model(model_before, await read_current_field(self.page, 'sku'), {}, prop_name=self._color_prop)
        if await self._inputs() != self.baseline['inputs']:
            fail('等待新增 SKU 确认时原表单值发生变化')
        await self._check_other_media()
        await confirm.click()
        async def applied():
            return not await dialog.count() and await self._color_filled(color, expected['key'])
        await self._wait_until(applied, message='新增 SKU 确认后弹窗未关闭或目标颜色未回填')
        await self._check_color_change(color, expected, before)

    async def _replace_color(self, color, expected):
        await self._check()
        before = await self._visible_rows(self.scope)
        entry = before[color]
        if entry['key'] is None:
            return await self._add_empty_color(color, expected, before)
        panel_mode = entry.get('image_route') == 'panel'
        target, source, body_before = entry['image'], entry['url'], None
        if panel_mode:
            target, source, body_before = await self._open_main_panel(color, entry['key'])
            if {k: v['url'] for k, v in (await self._visible_rows(self.scope)).items()} != {k: v['url'] for k, v in before.items()}:
                fail('打开 SKU 图片面板时颜色图片发生变化')
        menu = await require_anchored_menu(self.page, target, IMAGE_MENU, expected_src=source)
        previous = tuple(self.page.frames)
        await self._check()
        if panel_mode:
            _, current_src, current_body = await self._read_main_panel(color, entry['key'])
            if current_src != source or current_body != body_before:
                fail('SKU 主图菜单点击前面板内容发生变化')
        menu = await validate_anchored_menu(self.page, target, IMAGE_MENU, expected_src=source)
        action = menu.get_by_role('menuitem', name='替换', exact=True)
        if await action.count() != 1:
            fail('SKU 替换菜单项不唯一')
        await action.click()
        frame = await self._new_selector(previous, panel=True) if panel_mode else await self._new_selector(previous)
        await self._pick_image(frame, expected)
        pending = await self._visible_rows(self.scope)
        if {k: v['url'] for k, v in pending.items()} != {k: v['url'] for k, v in before.items()}:
            fail('SKU 图片在内层确认前意外变化')
        confirm = frame.get_by_role('button', name='确定（1）', exact=True)
        if await confirm.count() != 1:
            fail('SKU 图片选择器未出现唯一单图确认')
        await confirm.hover()
        await self._wait_until(lambda: self._button_ready(confirm), message='SKU 单图确认按钮未就绪')
        await confirm.click()
        async def applied():
            if not await self._color_filled(color, expected['key']):
                return False
            # 完整 frame 上还须确认选择器关闭；纯同步测试桩只提供回填模型。
            if hasattr(frame, 'is_detached'):
                return frame.is_detached() or frame not in self.page.frames
            return True
        await self._wait_until(applied, message='SKU 替换后选择器未关闭或目标颜色未回填')
        await self._check_color_change(color, expected, before)
        if panel_mode:
            _, _, body_after = await self._open_main_panel(color, expected['key'])
            if body_after != body_before:
                fail('替换 SKU 主图时上身图发生变化')

    async def _open_main_panel(self, color, expected_key):
        """按当前颜色控件分流；展开已探查的二级面板，不按店铺或失败回退猜测。"""
        await self._check()
        rows = await self._visible_rows(self.scope)
        if color not in rows or rows[color]['key'] != expected_key or rows[color].get('image_route') != 'panel':
            fail('SKU 图片面板入口身份已变化')
        trigger = rows[color]['row'].locator(COLOR_ENTRY)
        panel = self.page.locator(COLOR_PANEL)
        if hasattr(self.page, 'mouse'):
            await self.page.mouse.move(0, 0)

        async def settled():
            if not await panel.count():
                return True
            if await trigger.count() != 1 or await trigger.get_attribute('aria-expanded') != 'true':
                return False
            cls = await panel.first.get_attribute('class') or ''
            return not PANEL_CLOSING_RE.search(cls)

        await self._wait_until(settled, message='SKU 旧主图面板未收起')
        await trigger.scroll_into_view_if_needed()
        await trigger.hover()

        async def opened():
            if not await self._unique(panel):
                return False
            if await trigger.count() != 1 or await trigger.get_attribute('aria-expanded') != 'true':
                return False
            cls = await panel.get_attribute('class') or ''
            return not PANEL_CLOSING_RE.search(cls)

        await self._wait_until(opened, message='SKU 主图面板未打开')
        return await self._read_main_panel(color, expected_key)

    async def _read_main_panel(self, color, expected_key):
        """同一颜色入口展开、面板贴边、主图键一致三重证明；上身图只留底。"""
        await self._check()
        rows = await self._visible_rows(self.scope)
        if color not in rows or rows[color]['key'] != expected_key:
            fail('SKU 面板所属颜色图片已变化')
        trigger = rows[color]['row'].locator(COLOR_ENTRY)
        panel = self.page.locator(COLOR_PANEL)
        if await trigger.count() != 1 or await panel.count() != 1 or await trigger.get_attribute('aria-expanded') != 'true':
            fail('SKU 图片面板与当前颜色入口不匹配')
        a, b = await trigger.bounding_box(), await panel.bounding_box()
        if (not a or not b or min(a['width'], a['height'], b['width'], b['height']) <= 0
                or min(a['x'] + a['width'], b['x'] + b['width']) - max(a['x'], b['x']) <= 0
                or min(abs(a['y'] + a['height'] - b['y']), abs(b['y'] + b['height'] - a['y'])) > 24):
            fail('SKU 图片面板不在当前颜色入口锚点')
        sections = panel.locator(':scope > .dropdown-section')
        main, body = None, None
        for i in range(await sections.count()):
            section = sections.nth(i)
            title = section.locator(':scope > .dropdown-section-title')
            if await title.count() != 1:
                fail('SKU 图片面板分区标题不唯一')
            text = (await title.inner_text()).strip()
            if re.fullmatch(r'主图\s+1/1', text) and main is None:
                main = section
            elif re.fullmatch(r'上身图\s+[0-5]/5', text) and body is None:
                body = section
            else:
                fail('SKU 图片面板分区未知或重复：' + text)
        if main is None or body is None:
            fail('SKU 图片面板缺少唯一主图或上身图分区')
        slots = main.locator('.dropdown-section-images > .dropdown-image-item')
        image = slots.locator('img:visible')
        if await slots.count() != 1 or await image.count() != 1 or await slots.locator('.dropdown-image-item-empty:visible').count():
            fail('SKU 面板主图槽不是唯一已有图')
        source = await image.get_attribute('src')
        if image_file_key(source) != expected_key:
            fail('SKU 面板主图与当前颜色模型图片不一致')
        body_state = await body.evaluate(r'''e => ({title:e.querySelector('.dropdown-section-title').textContent.trim(),
            slots:[...e.querySelectorAll('.dropdown-section-images > .dropdown-image-item')].map(s=>({
                images:[...s.querySelectorAll('img')].map(i=>i.getAttribute('src')),
                empty:s.querySelectorAll('.dropdown-image-item-empty').length}))})''')
        return image, source, body_state

    async def replace(self, material, expected_keys):
        await self.prepare(material, expected_keys)
        applied = {}
        for color, expected in self._mapping.items():
            await self._replace_color(color, expected)
            applied[color] = expected['key']
            if self.drawer is None:
                check_model(self.baseline['model'], await read_current_field(self.page, 'sku'), applied,
                            prop_name=self.baseline.get('color_prop'),
                            expected_pix={name: item['pix'] for name, item in self._mapping.items()})
        if self.drawer is not None:
            await self._check()
            if await read_current_field(self.page, 'sku') != self.baseline['model']:
                fail('外层规格确认前主 SKU 模型意外变化')
            confirm = self.drawer.get_by_role('button', name='确认创建', exact=True)
            if await confirm.count() != 1:
                fail('未找到唯一的规格抽屉确认创建按钮')
            await confirm.hover()
            await self._wait_until(lambda: self._button_ready(confirm), message='规格确认创建按钮未就绪')
            await confirm.click()
            async def closed():
                return not await self.page.locator('.next-drawer:visible').count()
            await self._wait_until(closed, message='规格确认后抽屉未关闭')
            self.drawer = None
        if await self._inputs() != self.baseline['inputs']:
            fail('SKU 外层确认时其他表单值发生变化')
        await self._check_other_media()
        return await self.verify(material, expected_keys, self.baseline)

    async def verify(self, material, expected_keys, baseline=None):
        mapping = expected_mapping(self.item_id, material, expected_keys)
        current = await self.read()
        keys = {color: value['key'] for color, value in mapping.items()}
        before = baseline or self.baseline
        prop = (before or current).get('color_prop')
        colors = model_colors(current['model'], prop_name=prop)
        if any(color not in colors or colors[color]['key'] != key for color, key in keys.items()):
            fail('SKU 颜色图回读与预传身份不一致')
        if before is not None:
            check_model(before['model'], current['model'], keys, drawer=before['route'] == 'drawer',
                        prop_name=prop,
                        expected_pix={name: item['pix'] for name, item in mapping.items()})
            if before['sku_inputs'] != current['sku_inputs']:
                fail('SKU 换图后规格表单输入或勾选项发生变化')
        return True

    async def _cancel_drawer(self):
        if self.drawer is None:
            return
        await self._check()
        cancel = self.drawer.get_by_role('button', name='取消', exact=True)
        if await cancel.count() != 1:
            fail('规格抽屉取消按钮不唯一')
        await cancel.click()
        prompt = self.page.locator('.next-overlay-wrapper.opened:visible').filter(has_text=EXIT_TEXT)
        await self._wait_until(lambda: self._unique(prompt), message='未找到唯一的放弃规格修改提示')
        confirm = prompt.get_by_role('button', name='确定', exact=True)
        if await confirm.count() != 1:
            fail('放弃规格修改提示内的确定按钮不唯一')
        await confirm.click()
        async def closed():
            return not await self.page.locator('.next-drawer:visible').count() and not await prompt.count()
        await self._wait_until(closed, message='放弃规格修改后抽屉或提示未关闭')
        self.drawer = None

    async def cancel(self):
        """显式放弃规格抽屉；异常由调用者关掉本链接，不用全页首个确定。"""
        if self.drawer is None:
            return
        await self._cancel_drawer()
        result = await self.read()
        if result['model'] != self.baseline['model'] or result['inputs'] != self.baseline['inputs']:
            fail('取消规格修改后未恢复原 SKU 数据')
        await self._check_other_media()
        self.baseline = self.scope = self._mapping = self._drawer_inputs = self._other_before = None
