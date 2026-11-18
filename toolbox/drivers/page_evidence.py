"""已探查页面的只读状态及原生悬停菜单定位；不写 React 状态。"""
from toolbox.engine.driver import DriverError


CURRENT_FIELD_JS = r"""field => {
    const root = document.getElementById('sell-field-' + field);
    if (!root) return {error: 'field missing'};
    const key = Object.keys(root).find(k =>
        k.startsWith('__reactFiber$') || k.startsWith('__reactInternalInstance$'));
    let top = key && root[key], up = 0;
    while (top && top.return && up++ < 200) top = top.return;
    const currentRoot = top && top.stateNode && top.stateNode.current;
    if (!currentRoot) return {error: 'current root missing'};
    const stack = [currentRoot], seen = new Set();
    let current = null;
    while (stack.length && seen.size < 100000) {
        const node = stack.pop();
        if (!node || seen.has(node)) continue;
        seen.add(node);
        if (node.stateNode === root) { current = node; break; }
        if (node.sibling) stack.push(node.sibling);
        if (node.child) stack.push(node.child);
    }
    if (!current) return {error: 'field absent from current tree'};
    for (let n = 0, node = current; node && n < 9; n++, node = node.return) {
        const p = node.memoizedProps || {};
        if (!Array.isArray(p.value)) continue;
        const identity = p.name || p._id || p.id;
        if (identity !== field && identity !== 'sell-field-' + field)
            return {error: 'field identity mismatch'};
        return {currentTreeResolved: true, value: JSON.parse(JSON.stringify(p.value))};
    }
    return {error: 'current field value missing'};
}"""


async def read_current_field(page, field_id):
    field = field_id.removeprefix('sell-field-')
    if field not in ('sku', 'auctionVideos'):
        raise DriverError('mismatch', '不支持的当前页面字段：' + str(field))
    evidence = await page.evaluate(CURRENT_FIELD_JS, field)
    if not isinstance(evidence, dict) or evidence.get('currentTreeResolved') is not True:
        reason = evidence.get('error', 'unknown structure') if isinstance(evidence, dict) else 'no evidence'
        kind = 'no_entry' if reason == 'field missing' else 'mismatch'
        raise DriverError(kind, '{} 当前字段无法可靠读取：{}'.format(field, reason))
    value = evidence.get('value')
    if not isinstance(value, list):
        raise DriverError('mismatch', field + ' 当前字段不是列表')
    return value


def menu_is_anchored(target, menu, tolerance=12):
    """已探查的上下翻转菜单，水平中心须对齐；不接受邻槽残留菜单。"""
    if not target or not menu:
        return False
    if any(box.get(key, 0) <= 0 for box in (target, menu) for key in ('width', 'height')):
        return False
    horizontal = abs((target['x'] + target['width'] / 2) - (menu['x'] + menu['width'] / 2))
    gap = min(abs(menu['y'] - target['y'] - target['height']),
              abs(menu['y'] + menu['height'] - target['y']))
    return horizontal <= tolerance and gap <= tolerance


async def require_anchored_menu(page, target, menu_selector, expected_src=None):
    if await target.count() != 1 or not await target.is_visible():
        raise DriverError('mismatch', '目标图片/视频入口不唯一或不可见，停止操作')
    handle = await target.element_handle()
    if handle is None:
        raise DriverError('mismatch', '目标图片/视频入口已失效')
    try:
        await handle.scroll_into_view_if_needed()
        await page.wait_for_timeout(800)
        await handle.hover()
        await page.wait_for_timeout(1000)
        return await validate_anchored_menu(page, target, menu_selector, expected_src)
    finally:
        await handle.dispose()


async def validate_anchored_menu(page, target, menu_selector, expected_src=None):
    """守卫或素材检查耗时后、菜单点击紧前再次核对，不再改变悬停目标。"""
    if await target.count() != 1 or not await target.is_visible():
        raise DriverError('mismatch', '菜单点击前目标入口已变化')
    handle = await target.element_handle()
    if handle is None:
        raise DriverError('mismatch', '菜单点击前目标入口已失效')
    try:
        state = await handle.evaluate(r"""e => {
            const trigger = e.closest('[aria-haspopup="true"]');
            return {connected: e.isConnected, src: e.getAttribute('src'),
                    expanded: trigger && trigger.getAttribute('aria-expanded')};
        }""")
        menu = page.locator(menu_selector + ':visible')
        if (not state.get('connected') or state.get('expanded') != 'true'
                or (expected_src is not None and state.get('src') != expected_src)
                or await menu.count() != 1):
            raise DriverError('mismatch', '悬停菜单与目标入口或原图不匹配，停止操作')
        if not menu_is_anchored(await handle.bounding_box(), await menu.bounding_box()):
            raise DriverError('mismatch', '悬停菜单不在目标入口锚点，停止操作')
        return menu
    finally:
        await handle.dispose()
