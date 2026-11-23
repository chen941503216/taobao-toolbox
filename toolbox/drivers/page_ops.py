"""编辑页及素材选择器的公共页面契约。"""
import asyncio
import random
import re
from typing import Any, Dict, List, Optional

ATTENTION_KINDS = ("captcha", "risk_control", "login_expired")
SUCAI_URL = "https://myseller.taobao.com/home.htm/sucai-tu/home"
FOLDER_NAME = "自动上架"

PageState = str  # 'login' | 'risk_control' | 'seller' | 'unknown'

_LOGIN_HOSTS = frozenset({
    'login.taobao.com',
    'login.tmall.com',
    'passport.taobao.com',
    'passport.tmall.com',
})

_SELLER_HOSTS = frozenset({
    'qn.taobao.com',
    'item.upload.taobao.com',
    'sell.taobao.com',
    'myseller.taobao.com',
})

_RISK_MARKERS = (
    'punish',
    'captcha',
    'sec.taobao.com',
    '安全验证',
    '请输入验证码',
    '滑块',
    '风险提示',
)


def classify_page(url: str, title: str = '') -> PageState:
    text = '{} {}'.format(url, title).lower()
    if any(marker.lower() in text for marker in _RISK_MARKERS):
        return 'risk_control'
    host = ''
    try:
        from urllib.parse import urlsplit

        host = (urlsplit(url).hostname or '').lower()
    except ValueError:
        host = ''
    if host in _LOGIN_HOSTS:
        return 'login'
    if host in _SELLER_HOSTS:
        return 'seller'
    return 'unknown'


class AttentionRequired(Exception):
    """需要人工介入（验证码/风控/登录过期）。不重试、不绕过。"""

    def __init__(self, kind: str, detail: str = ''):
        if kind not in ATTENTION_KINDS:
            raise ValueError(f'未知 attention kind: {kind!r}（合法集 {ATTENTION_KINDS}）')
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
EDIT_URL = 'https://upload.taobao.com/auction/publish/edit.htm?item_num_id={item_id}&auto=false&itemId={item_id}'

CAPTCHA_JS = """
    () => {
        const sels = ['#nc_wrapper', '#nc_1_n1z', '#baxia-dialog-content', '#puzzle-captcha-btn',
                      '.J_MIDDLEWARE_FRAME_WIDGET',   // 风控滑块层（2026-11-08 图片选择器里实测出现）
                      '#puzzle-captcha-question-img', '.captcha-question', '.captcha-img',
                      '.captcha-drag-icon', 'img[src*="/api/auth/accoun"]'];
        for (const s of sels) {
            const el = document.querySelector(s);
            if (el && (el.offsetParent !== null || el.getBoundingClientRect().height > 0)) return s;
        }
        return null;
    }
"""

_SLEPT = [0.0]   # 本模块所有固定等待的累计秒数（流程是单任务顺序跑，用全局累加即可）


async def _sleep(sec: float) -> None:
    """代替 asyncio.sleep：照常等待，同时累计固定等待时长，供分步计时拆出「死等」占比。"""
    _SLEPT[0] += float(sec or 0)
    await asyncio.sleep(sec)

ACCOUNT_CHANGED_RE = re.compile(r'当前登录账号发生变化|切换成正确的商家账号')


async def guard_page(page) -> None:
    """每次打开页面后调用：登录过期 / 风控 → 人工介入；验证码 → 人工介入。

    编辑链此前只查验证码——登录过期时每个品都按普通失败处理、整批继续撞登录页
    （2026-11-07 评审 P0）。"""
    try:
        title = await page.title()
    except Exception:  # 导航中取标题失败：只按 URL 判定
        title = ''
    state = classify_page(page.url or '', title)
    if state == 'login':
        raise AttentionRequired('login_expired', '页面跳转到登录页：请在浏览器窗口完成登录后继续')
    if state == 'risk_control':
        raise AttentionRequired('risk_control', '页面触发风控/验证：请在浏览器窗口人工完成后继续')
    # 平台的账号异常页（2026-11-10 一号机实测）：URL 还是发布/编辑页，正文是「宝贝发布异常 /
    # 当前登录账号发生变化，请尝试刷新页面或切换成正确的商家账号」。以前认不出，后面报
    # 「无 创建/编辑规格 按钮」当普通失败、整批接着撞——按登录状态异常停批交人工。
    try:
        body = await page.evaluate("() => ((document.body && document.body.innerText) || '').slice(0, 3000)")
    except Exception:
        body = ''
    if body and ACCOUNT_CHANGED_RE.search(body):
        # 11-10 实测：宝贝已被删除（不在本店仓库）时编辑页也是这一页，不一定是登录问题
        raise AttentionRequired('login_expired', '平台提示「当前登录账号发生变化」（宝贝发布异常）：'
                                                 '可能是登录账号不对，也可能是这个宝贝已不在本店仓库（被删除）——'
                                                 '请人工确认（登录状态 / 仓库里搜这个宝贝）后再继续，不要刷新硬闯')
    try:
        hit = await page.evaluate(CAPTCHA_JS)
    except Exception:
        hit = None
    if hit:
        raise AttentionRequired('captcha', f'页面出现验证码/风控元素（{hit}）：请人工处理后继续')


def required_fields_from_errors(lines: List[str]) -> List[str]:
    """平台校验报错 → 缺的属性字段名（「适用人群为必填项，不能为空」「必填项品牌不能为空」）。
    SKU 行内报错（「麻色 - 2XL：裤长不能为空。」）不是属性，不收。去重保序。"""
    out: List[str] = []
    for line in lines:
        m = (re.match(r'\s*([^：:，,\s]{1,12}?)为必填项', line)
             or re.search(r'必填项([^：:，,\s]{1,12}?)不能为空', line))
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out

LONG_SPLIT_JS = """
    () => {
        const w = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-dialog, [class*="drawer"]')]
            .find(e => e.offsetParent !== null && /长图分割/.test(e.innerText || '') && /确认全部分割/.test(e.innerText || ''));
        if (!w) return null;
        const m = (w.innerText || '').match(/图片添加失败[^\\n]{0,60}/);
        return m ? m[0] : '长图分割';
    }
"""

IMG_CROP_JS = """
    () => {
        const f = [...document.querySelectorAll('.img-crop-footer')].find(e => e.offsetParent !== null);
        if (!f) return null;
        const w = f.closest('.next-overlay-wrapper') || f.parentElement;
        const text = (w.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
        const btns = [...w.querySelectorAll('button')].filter(b => b.offsetParent).map(b => (b.textContent || '').trim()).slice(0, 4);
        return text + (btns.length ? '［按钮：' + btns.join('/') + '］' : '');
    }
"""


def exact_title_pattern(stem: str) -> 're.Pattern[str]':
    """图卡 tip_title 精确匹配（可带图片扩展名）——子串匹配会让 X_sku_01 误中 AX_sku_01。"""
    return re.compile(rf'^\s*{re.escape(stem)}(\.(jpe?g|png|webp))?\s*$', re.I)


def exact_title_card(frame, stem: str):
    """素材选择器里 tip_title 与 stem 精确相等的第一张图卡。"""
    return frame.locator('[class*="PicList_PicturesShow_main-show"]').filter(
        has=frame.locator('[class*="tip_title"]', has_text=exact_title_pattern(stem))).first

SELECTOR_IMAGE_SEARCH = 'input[placeholder*="搜索图片名称"]'

SELECTOR_SEARCH_FALLBACK = 'input[placeholder*="搜索"], input[placeholder*="名称"]'


async def selector_search_box(sel):
    box = sel.locator(SELECTOR_IMAGE_SEARCH).first
    if await box.count():
        return box
    return sel.locator(SELECTOR_SEARCH_FALLBACK).first


async def risk_widget_visible(page) -> Optional[str]:
    """主页面和各 iframe（含素材选择器）里有没有可见的验证码/风控层，命中返回选择器名。
    只读 DOM、不调平台接口。2026-11-09：11-08 晚 6 品主图 1:1 卡在「选择器未开 / 点图卡 30s 超时」，
    两两相隔几分钟、下一品又正常，疑似风控层挡住——以前这两处不查也不截图，无从判断。"""
    for fr in page.frames:
        try:
            hit = await fr.evaluate(CAPTCHA_JS)
        except Exception:  # noqa: BLE001 —— frame 正在销毁等，跳过
            continue
        if hit:
            return hit
    return None


async def selector_search(page, sel, word: str, wait: float = 2.5, *, search_box=None) -> None:
    """选择器内按图片名搜索（清空后输入 word 回车）。
    放慢、带随机停顿：2026-11-07 连续十几次快速搜索触发了图片搜索接口
    （picturecenter.console.file.query）的滑块验证。"""
    import random
    # 风控滑块层挡在选择器上时，点搜索框会空等 30s 超时、被当普通失败（2026-11-08 实测）→ 直接停批交人工
    if await sel.evaluate("() => { const w = document.querySelector('.J_MIDDLEWARE_FRAME_WIDGET, #baxia-dialog-content, #nc_wrapper');"
                          " return !!(w && w.getBoundingClientRect().height > 0); }"):
        raise AttentionRequired('captcha', '图片选择器上出现风控滑块：请在浏览器里人工处理后再继续，不要绕过')
    box = search_box if search_box is not None else await selector_search_box(sel)
    await _sleep(random.uniform(1.0, 2.5))
    await box.click()
    await page.keyboard.press('ControlOrMeta+a')
    await page.keyboard.press('Backspace')
    await page.keyboard.type(word, delay=random.randint(70, 130))
    await _sleep(random.uniform(0.3, 0.8))
    await page.keyboard.press('Enter')
    await _sleep(wait)

SELECTOR_TITLES_JS = """
    () => [...document.querySelectorAll('[class*="PicList_PicturesShow_main-show"]')]
        .filter(c => c.offsetParent)
        .map(c => (c.querySelector('[class*="tip_title"]')?.textContent || '').trim())
"""

CARD_IMAGE_SOURCES_JS = r"""() => {
    const cards = {};
    for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
        if (!w.offsetParent) continue;
        const label = (w.querySelector('.sell-component-info-wrapper-label')?.textContent || '').replace(/[*\s]/g, '');
        if (!['1:1主图', '3:4主图', '宝贝长图'].includes(label)) continue;
        if (Object.prototype.hasOwnProperty.call(cards, label)) return null;
        cards[label] = [...w.querySelectorAll('.drag-item')].filter(t => t.offsetParent)
            .map(t => t.querySelector('img')?.getAttribute('src')).filter(Boolean);
    }
    return cards;
}"""

CARD_IMAGE_TRIGGER_JS = r"""({label, sources}) => {
    const norm = t => (t || '').replace(/[*\s]/g, '');
    const cards = [...document.querySelectorAll('.sell-component-info-wrapper-wrap')]
        .filter(w => w.offsetParent && norm(w.querySelector('.sell-component-info-wrapper-label')?.textContent) === label);
    if (cards.length !== 1) return null;
    const tiles = [...cards[0].querySelectorAll('.drag-item')].filter(t => t.offsetParent && t.querySelector('img'));
    if (!tiles.length || JSON.stringify(tiles.map(t => t.querySelector('img').getAttribute('src'))) !== JSON.stringify(sources)) return null;
    const triggers = [...tiles[0].querySelectorAll('[aria-haspopup="true"]')].filter(t => t.querySelector('img'));
    return triggers.length === 1 ? triggers[0] : null;
}"""

CARD_DELETE_MENU_JS = r"""({label, sources}) => {
    const visible = e => !!e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
    const norm = t => (t || '').replace(/[*\s]/g, '');
    const cards = [...document.querySelectorAll('.sell-component-info-wrapper-wrap')].filter(visible);
    const targets = cards.filter(w => norm(w.querySelector('.sell-component-info-wrapper-label')?.textContent) === label);
    if (targets.length !== 1) return null;
    const tiles = [...targets[0].querySelectorAll('.drag-item')].filter(t => visible(t) && t.querySelector('img'));
    if (!tiles.length || JSON.stringify(tiles.map(t => t.querySelector('img').getAttribute('src'))) !== JSON.stringify(sources)) return null;
    const expanded = cards.flatMap(w => [...w.querySelectorAll('.drag-item [aria-haspopup="true"][aria-expanded="true"]')]).filter(visible);
    if (expanded.length !== 1 || expanded[0].closest('.drag-item') !== tiles[0]) return null;
    if ([...document.querySelectorAll('.next-dialog')].some(visible)) return null;
    const menus = [...document.querySelectorAll('ul.sell-component-material-item-media-operator')].filter(visible);
    if (menus.length !== 1) return null;
    const trigger = expanded[0].getBoundingClientRect(), menu = menus[0].getBoundingClientRect();
    const overlap = Math.min(trigger.right, menu.right) - Math.max(trigger.left, menu.left);
    const gap = Math.min(Math.abs(menu.top - trigger.bottom), Math.abs(menu.bottom - trigger.top));
    if (overlap <= 0 || gap > Math.max(20, trigger.height / 4)) return null;
    const items = [...menus[0].querySelectorAll('li')].filter(e => visible(e) && norm(e.textContent) === '删除');
    return items.length === 1 ? items[0] : null;
}"""


def missing_titles(names: List[str], titles: List[str]) -> List[str]:
    """names 里在选择器标题集中找不到的（标题可能带或不带 .jpg）。"""
    have = set(titles) | {re.sub(r'\.(jpe?g|png|webp)$', '', t, flags=re.I) for t in titles}
    return [n for n in names if n not in have and n.rsplit('.', 1)[0] not in have]
VIDEO_BLOCK = '#sell-field-auctionVideos'

SELECTOR_FRAME = 'videoSelector.htm'

VIDEO_SEARCH = 'input[placeholder*="搜索视频名称"]'

PUBLISH_API = 'mtop.taobao.seller.content.video.publish'

BLOCK_STATE_JS = r"""() => {
    const w = document.querySelector('#sell-field-auctionVideos');
    if (!w) return null;
    const slots = [...w.querySelectorAll('.sell-component-single-video')].filter(s => s.offsetParent);
    const filled = slots.filter(s => !s.classList.contains('emptyVideo'));
    return {slots: slots.length, filled: filled.length,
            text: (w.innerText || '').replace(/\s+/g, ' ').slice(0, 200)};
}"""

EMPTY_SLOT_XY_JS = r"""() => {
    const w = document.querySelector('#sell-field-auctionVideos');
    const up = w && w.querySelector('.sell-component-single-video.emptyVideo .placeholder, .sell-component-single-video.emptyVideo');
    if (!up) return null;
    up.scrollIntoView({block: 'center'});
    const r = up.getBoundingClientRect();
    return {x: r.x + r.width / 2, y: r.y + r.height / 2};
}"""

CARDS_JS = r"""() => [...document.querySelectorAll('[class*="VideoList--videoItem"]')]
    .filter(c => c.offsetParent)
    .map((c, k) => {
        const t = c.querySelector('[class*="card-title"]');
        const r = c.getBoundingClientRect();
        const cb = c.querySelector('input[type=checkbox]');
        return {k, title: t ? (t.textContent || '').trim() : '', text: (c.innerText || '').replace(/\s+/g, ' ').trim(),
                x: r.x + r.width / 2, y: r.y + r.height * 0.35, checked: !!(cb && cb.checked) ||
                /checked|selected|active/.test(String(c.className))};
    })"""


async def _risk_stop(page, where: str) -> None:
    hit = await risk_widget_visible(page)
    if hit:
        raise AttentionRequired('captcha', f'[商品视频] {where}时出现验证/风控层（{hit}）：请人工处理后再继续，不要绕过')


async def block_state(page) -> Optional[Dict[str, Any]]:
    return await page.evaluate(BLOCK_STATE_JS)


async def _nap(lo: float, hi: float):
    await _sleep(random.uniform(lo, hi))
