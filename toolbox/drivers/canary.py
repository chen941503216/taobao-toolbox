"""千牛编辑页及素材中心的只读契约巡检。"""
import time
from types import SimpleNamespace

from toolbox.compat import sanitize
from toolbox.core.validation import validate_item_id
from toolbox.engine.driver import DriverError
from toolbox.models import MODULE_LABELS
from .image_adapter import IMAGE_CARDS, ImagePublisherAdapter
from .page_ops import EDIT_URL, SUCAI_URL, block_state, guard_page, risk_widget_visible
from .real import FORM_READER, product_id, wait_publish_ready
from .sku_adapter import SkuImageAdapter
from .smart_discount import SmartDiscount


async def check_shop(page, expected_shop_name, timeout_ms=15000):
    await guard_page(page)
    if await risk_widget_visible(page):
        raise DriverError('captcha', '页面出现验证码或风控')
    shop = page.locator('[class*="UserArea_shopName"]')
    name = ''
    if timeout_ms > 0:
        try:
            started = time.monotonic()
            deadline = started + timeout_ms / 1000
            await shop.first.wait_for(state='visible', timeout=timeout_ms)
            for _ in range((timeout_ms + 199) // 200 + 1):
                remaining = timeout_ms - int((time.monotonic() - started) * 1000)
                if remaining <= 0 or await shop.count() != 1:
                    break
                text = (await shop.first.inner_text(timeout=min(2000, remaining)) or '').strip()
                if text:
                    name = text
                    break
                remaining = int((deadline - time.monotonic()) * 1000)
                if remaining <= 0:
                    break
                await page.wait_for_timeout(min(200, remaining))
        except Exception:
            name = ''
    if not name or name != expected_shop_name:
        raise DriverError('account_mismatch', '无法核对唯一店铺名或店铺与预期不一致')
    return name


async def run_readonly_canary(session, item_id, *, expected_shop_name, check_sucai=True, timeout_ms=30000):
    validate_item_id(item_id, min_item_id_digits=1)
    modules = {}
    report = dict(ok=False, item_id=item_id, shop_name='', modules=modules, checks={}, sucai=None,
                  limitations=['仅检查已挂载的页面结构。抽屉内未展示的信息、上传、真实保存及回读需要另行验收。'])
    page = await session.new_page()

    async def guard():
        name = await check_shop(page, expected_shop_name, timeout_ms)
        if product_id(page.url) != item_id:
            raise DriverError('target_mismatch', '编辑页宝贝 ID 与目标不一致')
        return name

    try:
        await page.goto(EDIT_URL.format(item_id=item_id), wait_until='domcontentloaded', timeout=timeout_ms)
        await guard_page(page)
        await wait_publish_ready(page)
        report['shop_name'] = await guard()
        report['checks']['json_model'] = await page.evaluate(
            "() => !!window.Json && typeof window.Json === 'object' && Object.keys(window.Json).length > 0")
        for module, (label, _) in IMAGE_CARDS.items():
            tiles = await ImagePublisherAdapter._card_tile_srcs(SimpleNamespace(page=page), label)
            modules[module] = dict(ok=bool(tiles), slots=len(tiles or []), filled=sum(map(bool, tiles or [])))
        detail = page.locator('#sell-field-descRepublicOfSell')
        modules['detail'] = dict(ok=await detail.count() == 1, images=await detail.locator('img').count())
        try:
            sku = await SkuImageAdapter(page, item_id, guard=guard).read(readonly=True)
            modules['sku_images'] = dict(
                ok=True, route=sku['route'], property=sku['color_prop'], rows=len(sku['colors']),
                filled=sum(bool(item.get('key') if isinstance(item, dict) else item) for item in sku['images']),
            )
        except DriverError as exc:
            if exc.kind not in ('no_entry', 'mismatch'):
                raise
            modules['sku_images'] = dict(ok=False, error=sanitize(exc))
        video = await block_state(page)
        modules['video'] = dict(ok=bool(video and (video.get('slots') or 0) > 0),
                                slots=(video or {}).get('slots'), filled=(video or {}).get('filled'))
        entry = await page.locator('button.upload-button').count()
        form = await page.evaluate(FORM_READER)
        modules['size_chart'] = dict(ok=entry == 1 and form is not None, entries=entry,
                                     rows=len((form or {}).get('rows', [])))
        discount = await SmartDiscount(page, guard).read()
        modules['smart_discount'] = dict(ok=True, present=discount is not None,
                                         selected=(discount or {}).get('selected'))
        await guard()
        if check_sucai:
            library = await session.new_page()
            try:
                await library.goto(SUCAI_URL, wait_until='domcontentloaded', timeout=timeout_ms)
                await check_shop(library, expected_shop_name, timeout_ms)
                search = library.locator('input[placeholder*="搜索图片和文件夹"]')
                await search.first.wait_for(state='visible', timeout=timeout_ms)
                report['sucai'] = dict(
                    main=await library.locator('[class*="PicturesShow_PicturesShow_main"]').count() == 1,
                    folder=await library.get_by_text('自动上架', exact=True).count() > 0,
                    upload=await library.get_by_text('上传文件', exact=True).count() > 0,
                    search=await search.count() == 1)
                await check_shop(library, expected_shop_name, timeout_ms)
            finally:
                await library.close()
        report['ok'] = (all(report['checks'].values()) and all(v['ok'] for v in modules.values())
                        and all((report['sucai'] or {}).values()))
    except Exception as exc:
        report.update(error=sanitize(exc), kind=getattr(exc, 'kind', 'read_failed'))
    finally:
        await page.close()
    return report


def format_canary_report(report):
    lines = ['只读巡检{}  宝贝 {}  店铺 {}'.format('通过' if report['ok'] else '未通过',
                                         report['item_id'], report['shop_name'] or '未确认')]
    for name, ok in report['checks'].items():
        lines.append(f'{name}  {"可读" if ok else "无法确认"}')
    for name, row in report['modules'].items():
        label = MODULE_LABELS.get(name, '智能优惠')
        lines.append(f'{label}  {"可读" if row["ok"] else row.get("error", "无法确认")}')
    for name, ok in (report['sucai'] or {}).items():
        lines.append(f'图片空间 {name}  {"可读" if ok else "无法确认"}')
    if 'error' in report:
        lines.append(report['kind'] + ' ' + report['error'])
    return '\n'.join(lines + report['limitations'])
