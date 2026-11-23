"""taobao_list 真实执行器（docs/software-autolist.md 工作包，2026-11）。

把会话中验证过的自动上架流程搬进软件（10品上架 10/10 SKU 补齐）：
publish_v7 发布全流程（以图发品 tab → 表单 → 补齐重试提交）+ sku_edit_v3/v4
SKU 补齐（A/B 打字路线、C 创建规格抽屉）+ category_matrix 类目驱动
（必填候选注入 / sku_variant_live 变体判定）。用户在软件里点按钮，任务由
本执行器驱动系统 Chrome（持久 profile）完成——不经 AI 会话、零 token。

红线（与 scripts 同源，不放松）：
- 验证码/风控/登录过期 → AttentionRequired → 任务 waiting_user，人工处理后
  resume 续跑（executor_base 检查点跳过已完成步）；绝不绕过（§16.9/16.10）。
- 真实提交前必须有全表验证（verify_all 源数据逐行比对），未过不提交。
- 不重试已提交商品：autofix_submit 检查点记录 item_id，跨进程重启后凭
  item_id 直跳 sku 补齐（编辑页按 item_id 重开），绝不重复发布。
- 出站仅 http/https 且 host 校验（security.outbound_guard）；日志过
  security.log_sanitizer 脱敏。

步骤编排（seq = 商品序号*100 + 步号，doc §落点1）：
  1 scan_products   素材根目录扫描 + 矩阵匹配（变体/必填候选）
  2 ensure_login    打开持久 Chrome → 卖家页登录判定（login → waiting_user）
  商品 i：101/201/… open_publish → fill_form → autofix_submit(→item_id)
           …+4 sku_fill（v3/v4 按变体；含全表验证与提交）…+99 失败标记
  末 writeback      批次汇总（success/failures/item_id）

跨进程重启语义：open_publish/fill_form 的页面状态无法随检查点恢复——冷启动
（新进程首轮）时对无 autofix_submit 检查点（未提交、无 item_id）的商品丢弃
这两步的旧检查点，整品重跑（提交只发生在 autofix_submit 内部，重跑安全）；
已提交商品凭 item_id 续跑 sku 链。同进程 attention 重放不清理（页面仍活着）。
"""
from __future__ import annotations

import asyncio
import functools
import json
import time
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from security.log_sanitizer import sanitize
from security.outbound_guard import assert_url_allowed
from yundian_contracts import TAOBAO_SELLER_ON_SALE_URL

from .. import protocol
from ..browser.config import build_config
from ..browser.login import classify_page
from ..executor_base import AttentionRequired, Executor, RunContext, StepFailed

# 会话验证过的入口（scripts/publish_v7.py、sku_edit_v3.py）；host 出站校验在管线启动时执行
PUBLISH_URL = 'https://item.upload.taobao.com/sell/ai/category.htm?source=biz-cyd&type=image'
EDIT_URL = 'https://upload.taobao.com/auction/publish/edit.htm?item_num_id={item_id}&auto=false&itemId={item_id}'
# 发货地是设置项（A.6，2026-11-07）：RealPublisher(region=...) / 任务参数 ship_region='省/市'
# 覆盖；不传用默认。REGION 名保留兼容旧引用。
DEFAULT_REGION = ('浙江', '湖州')
REGION = DEFAULT_REGION

# 品牌规则（用户 2026-11-07 确认）：先搜 HERLAND/她地，有结果就选；没有选「其他」；
# 类目里连「其他」都没有（皮衣 50008904 实测）→ 选「无品牌/无注册商标」（用户同日定）。兜底都登记备注。
BRAND_PRIMARY = 'HERLAND/她地'
BRAND_FALLBACK = '其他'
BRAND_NO_BRAND = '无品牌/无注册商标'
# 只认本店品牌本身（避免点中「HERLANDxx」「她地yy」之类别家品牌）
BRAND_PRIMARY_RE = r'^HERLAND\s*/\s*她地$|^HERLAND$|^她地$'
# 兜底：(搜索词, 全等选项...) 依次尝试
BRAND_FALLBACKS = (
    ('其他', (BRAND_FALLBACK, '其它')),
    ('无品牌', (BRAND_NO_BRAND, '无品牌')),
)
BRAND_SEARCH_WAIT = 6.0   # 品牌是远程搜索：每个词最多等这么久（每 0.8s 看一次）

# 下拉里的占位伪选项（选了等于没填）——「选第一个真实选项」时跳过
PLACEHOLDER_OPTION = re.compile(r'^(请选择|请输入|暂不可选择|暂无|无可选项)$')

# 主图卡最多 5 张
MAX_MAIN_IMAGES = 5

# 步骤号（商品维度 seq = idx*STRIDE + 步号）
SIZE_TABLE_MAX_CELLS = 400   # 尺寸表最多填多少格（2026-11-09：原写死 60，新模板 64 格）
SEQ_STRIDE = 100
SUB_OPEN, SUB_FILL, SUB_SUBMIT, SUB_SKU, SUB_FAIL = 1, 2, 3, 4, 99

UPLOAD_WAIT = re.compile(r'上传中|处理中|解析中|转码中')
UPLOAD_FAIL = re.compile(r'上传失败|处理失败|解析失败|转码失败')

# 默认值表 FIELD_DEFAULTS 已取消（A.6，2026-11-07）：非必填项信息表没有就不填；
# 必填且为空 → 选页面第一个真实选项并登记备注（A.5）。

# 源数据键 → 页面可能字段名（不同类目叫法不同）
FIELD_ALIASES = {
    '版型分类': ['版型分类', '版型'],
    '衣长类型': ['衣长类型', '衣长'],
    '领型设计': ['领型设计', '领口设计', '领型'],
    '袖长类型': ['袖长类型', '袖长规格', '袖长'],
    '袖型': ['袖型设计', '袖型'],
    '适用对象': ['适用对象', '适用体型'],
    '里料材质': ['里料材质', '里料'],
    '是否连帽': ['是否连帽', '是否带帽子'],
    '是否带帽子': ['是否带帽子', '是否连帽'],
    '工艺': ['工艺', '服装口袋样式'],
}

# 验证码/风控可见元素（docs/original-contracts.md §16.9 A 级选择器组；
# 命中 → AttentionRequired('captcha') → waiting_user 人工处理，不自动打码）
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



# ── 分步计时（2026-11-07 第三阶段提速）：每步耗时 + 其中固定等待（_sleep）占多少 ──
_SLEPT = [0.0]   # 本模块所有固定等待的累计秒数（流程是单任务顺序跑，用全局累加即可）


async def _sleep(sec: float) -> None:
    """代替 asyncio.sleep：照常等待，同时累计固定等待时长，供分步计时拆出「死等」占比。"""
    _SLEPT[0] += float(sec or 0)
    await asyncio.sleep(sec)


def _timed(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        timings = self.__dict__.setdefault('timings', [])
        depth = self.__dict__.get('_tdepth', 0)
        self._tdepth = depth + 1
        t0, s0, ok = time.monotonic(), _SLEPT[0], False
        try:
            result = await fn(self, *args, **kwargs)
            ok = True
            return result
        finally:
            self._tdepth = depth
            rec = {'step': name, 'sec': round(time.monotonic() - t0, 1),
                   'sleep': round(_SLEPT[0] - s0, 1), 'depth': depth, 'ok': ok}
            timings.append(rec)
            try:
                self._log(f"[计时] {'  ' * depth}{name} {rec['sec']}s（其中固定等待 {rec['sleep']}s）"
                          + ('' if ok else ' ✗'))
            except Exception:
                pass
    return wrapper


async def poll(check: Callable[[], Any], timeout: float, interval: float = 0.25) -> Any:
    """每 interval 秒调一次 check()，返回真值就立即返回它；超时返回最后一次的结果。
    提速阶段 2（2026-11-08）：把「固定等 N 秒」换成「等到条件满足就走」，上限照旧兜底。"""
    waited, res = 0.0, None
    while True:
        res = await check()
        if res or waited >= timeout:
            return res
        await _sleep(interval)
        waited += interval


class _Sections:
    """一段流程内按环节累计耗时和其中固定等待（2026-11-08 提速阶段 0：只记录，不改行为）。
    flush 写进 owner.timings（depth = 当前调用层），台账 timings.sub 里能看到。"""

    def __init__(self) -> None:
        self.acc: Dict[str, List[float]] = {}

    @staticmethod
    def mark() -> Tuple[float, float]:
        return time.monotonic(), _SLEPT[0]

    def add(self, name: str, start: Tuple[float, float]) -> Tuple[float, float]:
        t0, s0 = start
        a = self.acc.setdefault(name, [0.0, 0.0, 0])
        a[0] += time.monotonic() - t0
        a[1] += _SLEPT[0] - s0
        a[2] += 1
        return self.mark()

    def flush(self, owner: Any, prefix: str) -> str:
        depth = owner.__dict__.get('_tdepth', 0)
        tl = owner.__dict__.setdefault('timings', [])
        for name, (sec, sl, n) in self.acc.items():
            tl.append({'step': f'{prefix}:{name}', 'sec': round(sec, 1), 'sleep': round(sl, 1),
                       'depth': depth, 'ok': True, 'n': int(n)})
        return ' '.join(f'{k} {v[0]:.1f}s/{int(v[2])}次' for k, v in self.acc.items())


def instrument_timings(cls: type, names: List[str]) -> type:
    """给类的若干 async 方法套上分步计时；嵌套调用记 depth，汇总只加 depth=0。"""
    for n in names:
        fn = cls.__dict__.get(n)
        if fn is not None and not getattr(fn, '_timed', False):
            w = _timed(n, fn)
            w._timed = True
            setattr(cls, n, w)
    return cls


def timing_summary(timings: List[Dict[str, Any]]) -> Dict[str, Any]:
    """台账用的精简计时：顶层步骤 [名, 秒, 固定等待秒]，加总计。"""
    top = [t for t in timings if t.get('depth', 0) == 0]
    return {'steps': [[t['step'], t['sec'], t['sleep']] + ([] if t['ok'] else ['fail']) for t in top],
            'sub': [[t['step'], t['sec'], t['sleep'], t['depth']] for t in timings if t.get('depth', 0) > 0],
            'total': round(sum(t['sec'] for t in top), 1),
            'sleep': round(sum(t['sleep'] for t in top), 1)}


class SubmitOutcomeUnknown(RuntimeError):
    """已点「提交宝贝信息」但无法确认结果（超时 / 成功页无 primaryId / 提交后异常）。

    宝贝可能已进仓库——调用方必须在台账记 unknown，**禁止自动重发**，
    先去仓库按商家编码对账（2026-11-07 P0：防重复发布）。
    """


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


# 库存扣减方式：读当前选中值（单选组读选中项，下拉读触发器文本）。
# 旧实现用 wrapper.textContent.includes(mode) 判「已是目标值」——单选组两个选项的
# 文字始终都在页面上，恒为真，于是从不点击（2026-11-07 评审 P0）。
STOCK_MODE_JS = """
    () => {
        const norm = t => (t || '').replace(/\\s/g, '');
        const isLabel = e => norm(e.textContent).replace(/\\*/g, '') === '库存扣减方式';
        // 取最内层匹配的容器（文档序最后一个）：外层 wrapper 可能包住别的字段的单选组
        const hits = [...document.querySelectorAll('.sell-component-info-wrapper-wrap, .sell-catProp-item, .next-form-item')]
            .filter(w => w.offsetParent && [...w.querySelectorAll('label, [class*="label"]')].some(isLabel));
        const w = hits.length ? hits[hits.length - 1] : null;
        if (w) {
            const sel = w.querySelector('[class*="next-select-trigger"]');
            if (sel) return {kind: 'select', value: norm(sel.textContent), options: []};
            // 2026-11-07 实测结构：span.radio-item > label > [label.next-radio-wrapper（圆点，无文字）
            // + span.item-label（「拍下减库存」）]。按 .radio-item 取文字和选中态；没有再退旧读法。
            const isOn = r => !!r && (/(^|\\s)(checked|is-checked)(\\s|$)/.test(String(r.className || '')) ||
                         r.getAttribute('aria-checked') === 'true' || !!r.querySelector('input:checked'));
            const items = [...w.querySelectorAll('.radio-item')].filter(e => e.offsetParent);
            const radios = items.length ? items : [...w.querySelectorAll('label.next-radio-wrapper, [role="radio"], label[class*="radio"]')]
                .filter(e => e.offsetParent);
            const options = radios.map(r => ({
                text: norm(r.textContent),
                checked: isOn(r.matches('.radio-item') ? r.querySelector('.next-radio-wrapper, [role="radio"]') : r),
            }));
            const on = options.find(o => o.checked);
            return {kind: 'radio', value: on ? on.text : '', options};
        }
        return null;
    }
"""


STOCK_MODE_CLICK_JS = """
    (p) => {
        const norm = t => (t || '').replace(/\\s/g, '');
        const isLabel = e => norm(e.textContent).replace(/\\*/g, '') === '库存扣减方式';
        const hits = [...document.querySelectorAll('.sell-component-info-wrapper-wrap, .sell-catProp-item, .next-form-item')]
            .filter(w => w.offsetParent && [...w.querySelectorAll('label, [class*="label"]')].some(isLabel));
        const w = hits.length ? hits[hits.length - 1] : null;
        if (!w) return false;
        if (p.part === 'trigger') {
            const sel = w.querySelector('[class*="next-select-trigger"]');
            if (!sel) return false;
            sel.scrollIntoView({block: 'center'}); sel.click(); return true;
        }
        const item = [...w.querySelectorAll('.radio-item')].find(e => e.offsetParent && norm(e.textContent).includes(p.mode));
        const opt = (item && item.querySelector('label.next-radio-wrapper, [role="radio"]')) ||
            [...w.querySelectorAll('label.next-radio-wrapper, [role="radio"], label[class*="radio"]')]
            .find(e => e.offsetParent && norm(e.textContent).includes(p.mode));
        if (!opt) return false;
        opt.scrollIntoView({block: 'center'});
        const inp = opt.querySelector('input[type="radio"]');
        (inp || opt).click();
        return true;
    }
"""


async def read_stock_mode(page) -> Optional[Dict[str, Any]]:
    """返回 {kind, value, options} 或 None（表单无此字段）。value=当前选中项文本。"""
    return await page.evaluate(STOCK_MODE_JS)


def sku_row_matches(r: Dict[str, Any], want: Tuple[str, ...]) -> bool:
    """单行是否与源一致：库存、编码相等；源有价格时价格按数值相等（A.6）。"""
    if str(r.get('qty')) != str(want[0]) or str(r.get('code')) != str(want[1]):
        return False
    price = want[2] if len(want) > 2 else ''
    return not price or same_price(r.get('price'), price)


def diff_sku_rows(rows: List[Dict[str, Any]],
                  data: Dict[Tuple[str, str], Tuple[str, ...]]) -> Dict[str, Any]:
    """SKU 表逐行比对（纯函数，便于单测）。rows=ROWS_JS 输出（可含滚动重复读到的同一行），
    data={(色, 码): (库存, 编码[, 价格])}；价格为空的行不比价格。

    返回 ok（与源一致的行数，按行去重）、bad（值不一致）、miss（源有页面无）、
    extra（页面有源无——旧实现直接忽略，之前跑错加进去的颜色会一直留在表里）。
    色码都为空的行不是 SKU 行（不计 extra）。"""
    last: Dict[Tuple[str, str], Dict[str, Any]] = {}
    extra = []
    for r in rows:
        k = (str(r.get('c') or ''), str(r.get('s') or ''))
        if k in data:
            last[k] = r
        elif any(k) and k not in extra:
            extra.append(k)
    bad = [f'{k[0][:4]}|{k[1]}' for k, r in last.items() if not sku_row_matches(r, data[k])]
    miss = [f'{k[0][:4]}|{k[1]}' for k in data if k not in last]
    return {'ok': len(last) - len(bad), 'bad': bad, 'miss': miss,
            'extra': [f'{c[:4]}|{s}' for c, s in extra]}


# 属性下拉弹层是否已打开 / 是否已出现匹配 want 的选项（提速阶段 2 轮询用；选择器与 popup_pick 一致）
POPUP_OPEN_JS = """() => [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
    .some(e => e.getBoundingClientRect().height > 30 && e.offsetParent !== null)"""
POPUP_HAS_JS = """(want) => {
    const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
        .filter(e => e.getBoundingClientRect().height > 30 && e.offsetParent !== null);
    if (!els.length) return false;
    const e = els[els.length - 1];
    return [...e.querySelectorAll('*')].some(k => k.children.length === 0 && (k.textContent || '').trim().includes(want));
}"""
FIND_CTRL = """
(keys) => {
    const norm = t => (t||'').replace(/[*\\s]/g, '').replace(/重要$/, '');
    const grab = (host) => {
        const sel = host.querySelector('[class*="next-select-trigger"]');
        const inp = host.querySelector('input[maxlength], input[placeholder]:not([placeholder=""])');
        const ctrl = sel || inp;
        if (!ctrl) return null;
        ctrl.scrollIntoView({block: 'center'});
        const r = ctrl.getBoundingClientRect();
        return {x: r.x + r.width/2, y: r.y + r.height/2,
                val: (sel ? sel.textContent.trim() : inp.value).slice(0, 20),
                kind: sel ? 'sel' : 'inp'};
    };
    // 结构A（AI 识图流程表单）：wrapper-wrap 叶子行
    const wraps = [...document.querySelectorAll('.sell-component-info-wrapper-wrap')].filter(w =>
        w.offsetParent && !w.querySelector('.sell-component-info-wrapper-wrap'));
    for (const w of wraps) {
        const labEl = w.querySelector('[class*="label-container"]');
        const label = labEl ? norm(labEl.textContent) : '';
        if (!label || label.length > 12) continue;
        if (!keys.includes(label)) continue;
        const hit = grab(w);
        if (hit) return hit;
    }
    // 结构B（catId 直连表单，2026-11-05 真发实测发现）：sell-catProp-item 行
    for (const item of document.querySelectorAll('.sell-catProp-item')) {
        if (!item.offsetParent) continue;
        const lab = item.querySelector('label.label, label');
        const label = lab ? norm(lab.textContent) : '';
        if (!label || label.length > 12) continue;
        if (!keys.includes(label)) continue;
        const hit = grab(item);
        if (hit) return hit;
    }
    return null;
}
"""


def label_keys(key: str) -> List[str]:
    return FIELD_ALIASES.get(key, [key])


def truncate_width(text: str, max_width: int) -> str:
    """按平台字符宽度截断（汉字等全角算 2、半角算 1）——导购标题 30 字符（15 汉字）上限。"""
    out, width = [], 0
    for ch in text:
        w = 2 if ord(ch) > 127 else 1
        if width + w > max_width:
            break
        out.append(ch)
        width += w
    return ''.join(out)


def make_note(source: str, field: str, value: str, detail: str = '') -> Dict[str, str]:
    """登记备注（三层记录的第三层）。source ∈ 源数据|默认规则|推导|人工|系统。
    非信息表来的值都要登记，检查页把它们列为必看项（A.4 第 2 条）。"""
    return {'source': source, 'field': field, 'value': str(value), 'detail': detail}


_W_PART = re.compile(r'\s*(.+?)\s*(\d+(?:\.\d+)?)\s*%')


def material_from_w(raw: Any) -> str:
    """W 列材质「莱赛尔纤维(莱赛尔)38.1% 聚酯纤维26.9%」→ Y 列写法「莱赛尔纤维(莱赛尔) 38.1、聚酯纤维 26.9」。
    每段都得是「名称+百分比」，有一段解析不了就返回 ''（不猜）。"""
    text = str(raw or '').strip()
    if not text:
        return ''
    parts = re.findall(r'.+?\d+(?:\.\d+)?\s*%', text)
    if not parts or ''.join(parts).replace(' ', '') != text.replace(' ', ''):
        return ''
    out = []
    for part in parts:
        m = _W_PART.fullmatch(part)
        if not m or not m.group(1).strip():
            return ''
        out.append(f'{m.group(1).strip()} {m.group(2)}')
    return '、'.join(out)


def title_option(options: List[str], title: str) -> str:
    """候选项里和标题对得上的那个（「弯刀裤」↔ 标题含「弯刀」）；先比全称，再比去掉末尾「裤/型/款/风/式」的
    词根（至少 2 字）。对不上返回 ''。页面里 pick_first_option 的 JS 用同一规则。"""
    t = re.sub(r'\s+', '', title or '')
    if not t:
        return ''
    for o in options:
        if len(o) >= 2 and o in t:
            return o
    for o in options:
        core = re.sub(r'(裤|型|款|风|式)$', '', o)
        if len(core) >= 2 and core in t:
            return o
    return ''


SKIP_NO_ATTRS = '类目属性为空（信息表 Y 列），跳过：不靠猜填必填属性（用户 11-10 定）'


def video_skip_reason(folder: Path, info: Dict[str, Any]) -> str:
    """源表有主图视频但缺文件/不合规 → 跳过原因（整个链接不发，用户 11-10 定）；可发返回 ''。"""
    from task_runner.executors.taobao_video import SKIP_VIDEO_BLOCKED, video_status
    st, why = video_status(folder, info)
    return SKIP_VIDEO_BLOCKED.format(why=why) if st == 'blocked' else ''


def source_attrs_missing(info: Dict[str, Any]) -> bool:
    """信息表 Y 列（类目属性）一项有值的都没有 → True。2026-11-10 三号机近期新品导出表 Y 列为空
    （新品属性还没同步到导出工具），用户定：这种品先跳过，不按标题/第一个选项猜着填必填属性。"""
    for part in str(info.get('attributes') or '').split('，'):
        if '：' in part and part.split('：', 1)[1].strip():
            return False
    return True


def parse_attrs(info: Dict[str, Any], notes: Optional[List[Dict[str, str]]] = None) -> Dict[str, str]:
    """信息表 attributes → {字段: 值}。只收有值的项；不再注入任何默认值（A.6）。"""
    pairs: Dict[str, str] = {}
    for part in (info.get('attributes') or '').split('，'):
        if '：' in part:
            k, v = part.split('：', 1)
            k, v = k.strip(), v.strip()
            if k and v:
                pairs[k] = v
    # 2026-11-10 三号机：新品任务表 Y 列（类目属性）全空，材质只在 W 列（material，
    # 「聚酯纤维26.9% 桑蚕丝3.8%」写法）。Y 列没有材质成分 → 用 W 列，转成 Y 列写法。
    if not pairs.get('材质成分'):
        w = material_from_w(info.get('material'))
        if w:
            pairs['材质成分'] = w
            if notes is not None:
                notes.append(make_note('源数据', '材质成分', w, '类目属性（Y 列）无材质成分，取信息表「材质」列（W 列）'))
    # 面料空 → 从材质成分首个成分推导（如"醋酸纤维 90、聚酯纤维 10"→醋酸纤维），登记「推导」
    if not pairs.get('面料') and pairs.get('材质成分'):
        first = re.split(r'[、,，]', pairs['材质成分'])[0]
        mat = re.sub(r'\s*\d+(\.\d+)?%?$', '', first).strip()
        if mat:
            pairs['面料'] = mat
            if notes is not None:
                notes.append(make_note('推导', '面料', mat, f'信息表面料为空，取材质成分第一项（{pairs["材质成分"][:30]}）'))
    return pairs


_SKU_SPEC = re.compile(r'(?:主要)?颜色(?:分类)?:(.+?);尺(?:码|寸):(.+)')


def parse_skus(info: Dict[str, Any]) -> List[Tuple[str, str, str, str]]:
    out: List[Tuple[str, str, str, str]] = []
    for s in info.get('skus', []) or []:
        m = _SKU_SPEC.match(s.get('spec', ''))
        if m:
            out.append((m.group(1), m.group(2), str(s['stock']), str(s['code'])))
    return out


def sku_key(color: str, size: str) -> Tuple[str, str]:
    """SKU 行比对键：去掉全部空白（与页面 ROWS_JS 的 replace(/\\s+/g,'') 一致）。"""
    return re.sub(r'\s+', '', str(color)), re.sub(r'\s+', '', str(size))


def parse_sku_prices(info: Dict[str, Any]) -> Dict[Tuple[str, str], str]:
    """{(色, 码): 价格}（A.6：SKU 价格逐行填写和核验）。信息表该行无价格则不收。"""
    out: Dict[Tuple[str, str], str] = {}
    for s in info.get('skus', []) or []:
        m = _SKU_SPEC.match(s.get('spec', ''))
        p = str(s.get('price') or '').strip()
        if m and p:
            out[(m.group(1), m.group(2))] = p
    return out


def same_price(a: Any, b: Any) -> bool:
    """价格按数值比（页面可能显示 457.4 / 457.40）；任一方非数字即不相等。"""
    try:
        return abs(float(str(a).strip()) - float(str(b).strip())) < 0.005
    except (TypeError, ValueError):
        return False


def sku_stock_total(info: Dict[str, Any]) -> Optional[int]:
    """总库存 = 各 SKU 库存之和（A.6，取代写死 100）。无 SKU 或有非整数库存 → None（不编值）。"""
    rows = parse_skus(info)
    if not rows:
        return None
    total = 0
    for _c, _s, stock, _code in rows:
        if not re.fullmatch(r'\d+', stock.strip()):
            return None
        total += int(stock)
    return total


def parse_tag_price(raw: Any) -> Optional[str]:
    """吊牌价「1099元」→ '1099'；「1099.50」→ '1099.5'；解析不了 → None（不填）。"""
    m = re.fullmatch(r'\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*元?\s*', str(raw or ''))
    if not m:
        return None
    v = m.group(1)
    if '.' in v:
        v = v.rstrip('0').rstrip('.')
    return v


# 发货地选择框只在物流区「单一发货地」单选附近找（2026-11-09）：旧写法取整页第一个「文字带 / 的
# 下拉框」，属性值带斜杠时（款式细节「亮丝/亮片」、品牌兜底「其他/other」）读到并点开的是属性框，
# 11-08 晚 ZCode 跑批 4 品因此误判「发货地回读 ≠ 设置」停下（都在提交前）。
# 做法：从单选往上找最近一个含下拉框的祖先，在它里面优先取单选之后的那个；找到就打标记，
# 读回和点开都用这同一个元素。找不到单选 → None（回读不过 → 不提交，不退回整页乱找）。
REGION_MARK = 'data-yd-region'
REGION_TRIGGER = f'[{REGION_MARK}]'
FIND_REGION_JS = """
    () => {
        const vis = e => !!e && (e.offsetParent !== null || e.getBoundingClientRect().height > 0);
        document.querySelectorAll('[data-yd-region]').forEach(e => e.removeAttribute('data-yd-region'));
        const radio = [...document.querySelectorAll('[class*="radio-wrapper"]')].find(w =>
            vis(w) && (w.textContent || '').includes('单一发货地'));
        if (!radio) return null;
        const ok = e => vis(e) && !e.closest('[class*="overlay"],[class*="popup"]');
        for (let a = radio.parentElement; a; a = a.parentElement) {
            const ts = [...a.querySelectorAll('[class*="next-select-trigger"]')].filter(ok);
            if (!ts.length) continue;
            const after = ts.find(t => radio.compareDocumentPosition(t) & Node.DOCUMENT_POSITION_FOLLOWING);
            const t = after || ts[ts.length - 1];
            t.setAttribute('data-yd-region', '1');
            return (t.textContent || '').trim().slice(0, 40);
        }
        return null;
    }
"""
READ_REGION_JS = FIND_REGION_JS   # 读回 = 找到并标记后返回文字


async def read_region(page) -> Optional[str]:
    """发货地选择框当前文字（如「浙江 / 湖州」）；没有这个控件 → None。"""
    return await page.evaluate(READ_REGION_JS)


def region_matches(seen: Optional[str], prov: str, city: str) -> bool:
    """回读文字必须同时含设置的省和市（「浙江 / 湖州」）。"""
    return bool(seen) and prov in seen and city in seen


CROP_MARK = '~crop'   # 平台「从3:4主图裁剪」生成的图址带 ~crop,x,y,w,h~


def plan_11_images(tiles: Optional[List[Optional[str]]], have_material: bool, expected: int) -> str:
    """编辑补齐时 1:1 主图卡怎么处理（2026-11-07：旧实现不看卡里有没有图就点「从3:4主图裁剪」，
    把发布时传好的 1:1 原图换成了裁剪图）。tiles=各槽图址（None=空槽），返回：
    'skip' 不动 / 'fill' 按名字点取（空槽或续填）/ 'replace' 清空后重填（有裁剪图）/ 'crop' 没素材才裁剪。"""
    imgs = [t for t in (tiles or []) if t]
    if have_material:
        if any(CROP_MARK in t for t in imgs):
            return 'replace'
        if expected > 0 and len(imgs) >= expected:
            return 'skip'
        return 'fill'
    return 'skip' if imgs else 'crop'


def plan_long_image(tiles: Optional[List[Optional[str]]], have_material: bool) -> str:
    """编辑补齐时宝贝长图卡怎么处理（2026-11-07：编辑分支只调 fill_images_11，长图从没补过，
    发布时没传上的品永远 long_img=False）。tiles=各槽图址（None=卡不存在），返回：
    'absent' 页面没这张卡 / 'skip' 已有图不动 / 'fill' 按名字点取或上传 / 'missing' 没竖图素材。"""
    if tiles is None:
        return 'absent'
    if any(t for t in tiles):
        return 'skip'
    return 'fill' if have_material else 'missing'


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


def parse_region(raw: Any) -> Tuple[str, str]:
    """设置项「浙江/湖州」→ ('浙江', '湖州')；空/格式不对 → DEFAULT_REGION。"""
    parts = [p.strip() for p in re.split(r'[/／\-\s]+', str(raw or '')) if p.strip()]
    return (parts[0], parts[1]) if len(parts) >= 2 else DEFAULT_REGION


def expected_image_count(info: Dict[str, Any], key: str, have: int, cap: Optional[int] = None) -> Tuple[int, bool]:
    """应有张数（A.6：主图门槛 = 采集张数且 ≥1，不再写死 5）。

    优先用采集时记录的 info['image_expect'][key]（源表里有几张链接）；旧素材没记录时
    退用本地已有张数。返回 (应有张数, 是否来自采集记录)。cap=卡位上限（主图 5）。"""
    rec = (info.get('image_expect') or {}).get(key)
    n, recorded = (int(rec), True) if isinstance(rec, int) or str(rec).isdigit() else (have, False)
    if cap is not None:
        n = min(n, cap)
    return n, recorded


# ── 图片唯一名（2026-11-07 用户定：商家编码 + 图类 + 序号）──────────────────────
# 图片空间允许同名重复，点取/去重全靠唯一名；旧名 {pid尾6}_{m|q|v|d|s}NN 已停用
# （库里旧名图不再被识别，首跑会重传一次）。图类用 ASCII 标记——冒号等标点会被
# 访达/图片空间改写或拆词。详情最多 100 张，序号 3 位；其余 2 位。
IMAGE_KINDS = ('m34', 'm11', 'long', 'sku', 'detail')


def image_code(info: Dict[str, Any]) -> str:
    """图片名前缀：merchant_code（hlg 商家编码）首段；缺失退完整 product_id。"""
    parts = str(info.get('merchant_code') or '').split()
    code = re.sub(r'[^A-Za-z0-9_-]', '', parts[0]) if parts else ''
    if code:
        return code
    pid = re.sub(r'[^A-Za-z0-9]', '', str(info.get('product_id') or ''))
    if pid:
        return pid
    raise RuntimeError('商品信息缺 merchant_code 和 product_id，无法生成唯一图片名')


def image_name(info: Dict[str, Any], kind: str, idx: int) -> str:
    """{编码}_{图类}_{序号}.jpg，如 q532045p_m34_01.jpg / q532045p_detail_001.jpg。"""
    if kind not in IMAGE_KINDS:
        raise ValueError(f'未知图类 {kind!r}')
    return f"{image_code(info)}_{kind}_{idx:0{3 if kind == 'detail' else 2}d}.jpg"


MAX_DETAIL_IMAGES = 100   # 详情最多 100 张（序号 3 位）


def sku_image_map(folder: Path, info: Dict[str, Any]) -> Dict[str, Path]:
    """{颜色: SKU 图文件}，顺序 = 信息表 SKU 颜色首次出现顺序（第 j 个即 {编码}_sku_{j}）。
    素材 SKU图/<色名>.jpg（collect_from_hlg 命名）；多色共图＝同文件多色，各色各占一个序号。"""
    img_dir = folder / 'SKU图'
    color_files: Dict[str, Path] = {}
    if img_dir.is_dir():
        for f in sorted(img_dir.glob('*.jpg')):
            color_files.setdefault(sku_file_key(f.stem), f)  # 同名取首
    colors = list(dict.fromkeys(r[0] for r in parse_skus(info)))
    return {c: color_files[sku_file_key(c)] for c in colors if sku_file_key(c) in color_files}


def sku_file_key(name: str) -> str:
    """SKU 图文件名 ↔ 颜色的配对键。collect_from_hlg 旧版只认「颜色分类:」，规格写「主要颜色:」/
    「颜色:」的品存成了「主要颜色雅致黑.jpg」（2026-11-07 发现，发布时整组 SKU 图被跳过）；
    文件名还去掉了 \\/:*?"<>| 。两边都去前缀、去这些字符再比。"""
    key = re.sub(r'[\\/:*?"<>|]', '', str(name or '')).strip()
    return re.sub(r'^(主要颜色|颜色分类|颜色)', '', key).strip()


# 平台引导弹窗（2026-11-09 二号机实测：「SKU智能助手上线!」带视频 +「我知道了」，每次加载都出现，
# 正好压在尺寸表 XL/2XL 行上 → 点格落在弹窗上、打字落空、残留 4 格）。只认文字恰为「我知道了/知道了」
# 的可见元素，点最内层那个；只动 DOM、不调平台接口。返回点掉的弹窗说明（空列表 = 没有）。
DISMISS_GUIDE_JS = """
    () => {
        const vis = e => e.offsetParent !== null && e.getBoundingClientRect().height > 0;
        const hits = [...document.querySelectorAll('button, a, span, div')].filter(e =>
            vis(e) && /^(我知道了|知道了)$/.test((e.textContent || '').trim()) &&
            ![...e.children].some(c => /^(我知道了|知道了)$/.test((c.textContent || '').trim())));
        const out = [];
        for (const b of hits) {
            let box = b;
            for (let i = 0; i < 6 && box.parentElement; i++) box = box.parentElement;
            out.push((box.innerText || box.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 30));
            b.click();
        }
        return out;
    }
"""


async def dismiss_guides(page, log=None) -> int:
    """点掉页面上的引导弹窗（「我知道了」），返回点掉几个。"""
    try:
        got = await page.evaluate(DISMISS_GUIDE_JS)
    except Exception:  # noqa: BLE001 —— 清障失败不影响主流程，由后面的命中校验兜底
        return 0
    if got and log:
        log(f'点掉引导弹窗 {len(got)} 个：{got[:2]}')
    if got:
        await _sleep(0.8)
    return len(got or [])


# 「长图分割」对话框（详情图高/宽>2 时平台弹出，要求分割成多张）。返回提示文字，没有 → None。
LONG_SPLIT_JS = """
    () => {
        const w = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-dialog, [class*="drawer"]')]
            .find(e => e.offsetParent !== null && /长图分割/.test(e.innerText || '') && /确认全部分割/.test(e.innerText || ''));
        if (!w) return null;
        const m = (w.innerText || '').match(/图片添加失败[^\\n]{0,60}/);
        return m ? m[0] : '长图分割';
    }
"""


# 打开着的图片裁剪浮层（.img-crop-footer 所在的 next-overlay-wrapper）。11-09 一号机 14 品、11-10 二号机
# 8 品提交被它拦截 30s。11-09 那 14 品全是详情有超长图（=「长图分割」），二号机那 8 品还没核实。
# 不管是哪种裁剪层都不点确认（素材原样上传、不做二次处理），只报出浮层文字和按钮，停下不提交。
# 尺寸表某格被浮层盖住、清障无效时：按 行×列 序找到这格，JS 聚焦（不点击），聚焦成功才返回 true
# （2026-11-10 Issue #4 三号机「预览效果」浮窗 / next-loading-wrap 挡腰围列）
FOCUS_CELL_JS = r"""
([ri, ci]) => {
    for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap, .sell-catProp-item')) {
        if (!w.offsetParent) continue;
        const lab = w.querySelector('[class*="label-container"], label.label, label');
        const t = lab ? (lab.textContent || '').replace(/[*\s]/g, '') : '';
        if (t !== '商品尺寸表') continue;
        const trs = Array.from(w.querySelectorAll('tr')).filter(tr =>
            tr.offsetParent && tr.querySelectorAll('td').length >= 5);
        const tr = trs[ri];
        if (!tr) return false;
        const inp = Array.from(tr.querySelectorAll('input')).filter(i => i.offsetParent)[ci];
        if (!inp || inp.value) return false;
        inp.focus();
        return document.activeElement === inp;
    }
    return false;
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


def image_size(path: Path) -> Optional[Tuple[int, int]]:
    """读 JPEG/PNG 文件头取 (宽, 高)，不依赖第三方库；读不出 → None。"""
    import struct
    try:
        with open(path, 'rb') as f:
            head = f.read(26)
            if head[:8] == b'\x89PNG\r\n\x1a\n':
                w, h = struct.unpack('>II', head[16:24])
                return w, h
            if head[:3] != b'\xff\xd8\xff':
                return None
            f.seek(2)
            while True:
                b = f.read(1)
                while b and b != b'\xff':
                    b = f.read(1)
                while b == b'\xff':
                    b = f.read(1)
                if not b:
                    return None
                if b[0] in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    f.read(3)
                    h, w = struct.unpack('>HH', f.read(4))
                    return w, h
                ln = struct.unpack('>H', f.read(2))[0]
                f.seek(ln - 2, 1)
    except (OSError, struct.error):
        return None


# 详情图高/宽上限（平台「宝贝详情单张图片尺寸【高/宽≤2】」，超过就弹「长图分割」挡住提交）。
# 用户 2026-11-10 定：超长图**不分割、不上传**，跳过并登记备注，人工检查时在后台补。
DETAIL_MAX_RATIO = 2.0


def detail_too_tall(path: Path) -> bool:
    wh = image_size(path)
    return bool(wh and wh[0] and wh[1] / wh[0] > DETAIL_MAX_RATIO)


def sniff_image(head: bytes) -> str:
    """按文件头认图片格式：jpeg / png / webp / gif / ''（认不出）。"""
    if head[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    if head[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'webp'
    if head[:6] in (b'GIF87a', b'GIF89a'):
        return 'gif'
    return ''


def disguised_image(path: Path) -> Optional[str]:
    """文件名是 .jpg、内容却是平台不收的格式（webp/gif）→ 返回格式名；正常或认不出 → None。
    2026-11-09：图片 CDN 改为按 User-Agent 协商，采集脚本拿到 WebP 存成 .jpg，平台按内容拒收
    （选择器里显示「图片类型不符」），56 品主图传不上。"""
    try:
        with open(path, 'rb') as f:
            kind = sniff_image(f.read(12))
    except OSError:
        return None
    return kind if kind in ('webp', 'gif') else None


def main_image_dir(folder: Path, ratio: str) -> Path:
    """兼容 Windows 目录名和旧素材目录；两套同时存在时不猜选哪一套。"""
    current = folder / ('主图' + ratio.replace(':', 'x'))
    legacy = folder / (ratio + '主图')
    if current.is_dir() and legacy.is_dir():
        raise ValueError(f'主图目录同时存在：{current.name}、{legacy.name}，请只保留一套')
    return current if current.is_dir() else legacy


def upload_manifest(folder: Path, info: Dict[str, Any]) -> Dict[str, Any]:
    """一个品要传的全部图：预传（scripts/preupload.py）与发布共用，保证名字和顺序一致。
    素材原样、不做任何处理（用户 2026-11-07 定）。返回
    {'items': [{'kind', 'name', 'src', 'color'?}...], 'problems': [素材不全等发不了的原因]}。
    规则与发布侧一致：3:4/1:1 取「应有张数」（≤5）、长图=竖图.jpg、SKU 按 sku_image_map、详情 ≤100。"""
    items: List[Dict[str, Any]] = []
    problems: List[str] = []
    img34 = sorted(main_image_dir(folder, '3:4').glob('*.jpg'))
    img11 = sorted(main_image_dir(folder, '1:1').glob('*.jpg'))
    e34, _ = expected_image_count(info, 'm34', len(img34), MAX_MAIN_IMAGES)
    if e34 < 1 or len(img34) < e34:
        problems.append(f'3:4 主图素材不全：本地 {len(img34)} 张 / 应有 {e34} 张')
    for j, src in enumerate(img34[:e34], 1):
        items.append({'kind': 'm34', 'name': image_name(info, 'm34', j), 'src': src})
    if img11:
        e11, _ = expected_image_count(info, 'm11', len(img11), MAX_MAIN_IMAGES)
        if len(img11) < e11:
            problems.append(f'1:1 主图素材不全：本地 {len(img11)} 张 / 应有 {e11} 张')
        want11 = e11 or min(len(img11), MAX_MAIN_IMAGES)
        for j, src in enumerate(img11[:want11], 1):
            items.append({'kind': 'm11', 'name': image_name(info, 'm11', j), 'src': src})
    vertical = folder / '竖图.jpg'
    if vertical.is_file():
        items.append({'kind': 'long', 'name': image_name(info, 'long', 1), 'src': vertical})
    for j, (color, src) in enumerate(sku_image_map(folder, info).items(), 1):
        items.append({'kind': 'sku', 'name': image_name(info, 'sku', j), 'src': src, 'color': color})
    for j, src in enumerate(sorted((folder / '详情图').glob('*.jpg'))[:MAX_DETAIL_IMAGES], 1):
        items.append({'kind': 'detail', 'name': image_name(info, 'detail', j), 'src': src})
    bad = [(it['src'], disguised_image(it['src'])) for it in items]
    bad = [(src, k) for src, k in bad if k]
    if bad:
        shown = '、'.join(f'{src.parent.name}/{src.name}' for src, _ in bad[:4])
        problems.append(f'{len(bad)} 张图内容是 {bad[0][1].upper()} 不是 JPG（平台拒收）：{shown}'
                        f'{" 等" if len(bad) > 4 else ""}，需重新采集')
    return {'items': items, 'problems': problems}


def exact_title_pattern(stem: str) -> 're.Pattern[str]':
    """图卡 tip_title 精确匹配（可带图片扩展名）——子串匹配会让 X_sku_01 误中 AX_sku_01。"""
    return re.compile(rf'^\s*{re.escape(stem)}(\.(jpe?g|png|webp))?\s*$', re.I)


def exact_title_card(frame, stem: str):
    """素材选择器里 tip_title 与 stem 精确相等的第一张图卡。"""
    return frame.locator('[class*="PicList_PicturesShow_main-show"]').filter(
        has=frame.locator('[class*="tip_title"]', has_text=exact_title_pattern(stem))).first


# ── 预传图（scripts/preupload.py，perf-plan 7.8–7.11）：发布侧只点取 ─────────────
# 预传的图在子文件夹「自动上架」，选择器默认「全部图片」网格只显示根目录——必须按名字搜。

def preupload_ledger_path() -> Path:
    import os
    env = os.environ.get('PREUPLOAD_LEDGER')   # 没切换的机器指向旧仓库台账（同 preupload.py）
    return Path(env) if env else Path(__file__).resolve().parents[4] / 'scripts' / 'preupload_ledger.jsonl'


def preuploaded_names(path: Optional[Path] = None) -> set:
    """预传台账里已确认在库的图片名（type=file、status=ok）。台账不存在 → 空集。"""
    p = path or preupload_ledger_path()
    out: set = set()
    if not p.is_file():
        return out
    for line in p.read_text(encoding='utf-8').splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get('type') == 'file' and rec.get('status') == 'ok' and rec.get('name'):
            out.add(rec['name'])
    return out


def all_preuploaded(names: List[str], path: Optional[Path] = None) -> bool:
    return bool(names) and set(names) <= preuploaded_names(path)


# 选择器里有两个搜索框：左「请输入文件夹名称」、右「搜索图片名称」（2026-11-07 实测）；
# 旧写法 input[placeholder*="搜索"], input[placeholder*="名称"] 取 .first 会落到左边那个。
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


# 2026-11-13 Mac 现场：上传最后一张 3:4 后，body 下的该图菜单仍可见；
# 随后清空 1:1 的首次全页 .first 点击会删掉这张 3:4。菜单不能靠 closest 卡片归属。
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


async def find_preuploaded_in_selector(page, sel, prefix: str, names: List[str], tries: int = 2) -> List[str]:
    """按前缀搜，直到 names 全部出现在网格（索引偶发慢，最多 tries 次）。返回仍缺的名字。"""
    missing = list(names)
    for i in range(tries):
        await selector_search(page, sel, prefix, wait=2.5 + i * 1.5)
        missing = missing_titles(names, await sel.evaluate(SELECTOR_TITLES_JS))
        if not missing:
            return []
    return missing


# ── 类目矩阵（scripts/category_matrix.json：493 批探测结果，单一来源不复制） ──

def default_matrix_path() -> Path:
    """仓库 scripts/category_matrix.json（task_runner/executors 上溯 4 级 = 仓库根）。"""
    return Path(__file__).resolve().parents[4] / 'scripts' / 'category_matrix.json'


def build_leaf_map(matrix: Dict[str, Any]) -> Dict[str, Tuple[str, bool]]:
    """叶子类目 → (变体 A/B|C, 品牌必填)（scripts/batch_hlg.py 同源）。"""
    leaf2var: Dict[str, Tuple[str, bool]] = {}
    for cname, c in (matrix.get('categories') or {}).items():
        leaf = c.get('kb_leaf') or cname
        leaf2var[leaf] = ('C' if str(c.get('sku_variant_live', '')).startswith('C') else 'AB',
                          bool(c.get('brand_required_page')))
        # 平台叶子名（类目路径末段）也能查到同一个变体（与 match_category 的路径匹配对应）
        pleaf = str(c.get('picked_path') or '').split('>')[-1].strip()
        if pleaf and c.get('cat_id'):
            leaf2var.setdefault(pleaf, leaf2var[leaf])
    return leaf2var


def match_category(info: Dict[str, Any], matrix: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """商品 → 矩阵类目项：category_path 叶子名优先，退回标题/路径含类目名。"""
    cats = matrix.get('categories') or {}
    leaf = str(info.get('category_path') or '').split('->')[-1].strip()
    if leaf in cats:
        return cats[leaf]
    # 2026-11-10：矩阵键名与平台叶子名不同的（键「吊带背心」、平台叶子「背心吊带」）按探测时记下的
    # 类目路径末段精确匹配；只认有 catId 的条目
    for c in cats.values():
        if c.get('cat_id') and str(c.get('picked_path') or '').split('>')[-1].strip() == leaf:
            return c
    hay = f"{info.get('category_path', '')}/{info.get('title', '')}"
    for cname, c in cats.items():
        if cname and cname in hay:
            return c
    return None


def inject_required_defaults(attrs: Dict[str, str], cat_entry: Optional[Dict[str, Any]],
                             notes: Optional[List[Dict[str, str]]] = None) -> Dict[str, str]:
    """矩阵必填字段信息表为空 → 第一个真实候选（A.5，前置到填表期，少走提交失败重试轮）。
    跳过占位伪选项（请选择/暂不可选择）；品牌不在此处理（走 fill_brand 规则）；
    每个注入值登记「默认规则」备注。"""
    if not cat_entry:
        return attrs
    for rf in cat_entry.get('required_fields') or []:
        label = rf.get('label')
        if not label or label == '品牌' or attrs.get(label):
            continue
        cands = [c.get('label') for c in rf.get('candidates') or []
                 if not c.get('disabled') and c.get('label')
                 and not PLACEHOLDER_OPTION.match(str(c.get('label')).strip())]
        if cands:
            attrs[label] = cands[0]
            if notes is not None:
                notes.append(make_note('默认规则', label, cands[0], '必填但信息表为空，选第一个真实选项'))
    return attrs


def scan_products(material_root: Path, products: Optional[List[str]],
                  matrix: Dict[str, Any]) -> Dict[str, Any]:
    """素材根目录扫描：每品文件夹（商品信息.json + 3:4主图/ + 1:1主图/，collect_from_hlg 五件套）。

    material_root 自身含 商品信息.json → 单品根（验收 1：选 素材412/青丘 直接跑）。
    products 过滤：名字互为包含（空格不敏感）即命中，缺省全跑。无商品信息.json 的
    文件夹记入 skipped（不中断批次）。
    """
    if not material_root.is_dir():
        raise RuntimeError(f'素材根目录不存在或不是目录: {material_root}')
    leaf_map = build_leaf_map(matrix)

    def _dirs() -> List[Path]:
        if (material_root / '商品信息.json').is_file():
            return [material_root]
        return sorted(p for p in material_root.iterdir() if p.is_dir())

    def _wanted(name: str) -> bool:
        if not products:
            return True
        n = name.replace(' ', '')
        return any(p.replace(' ', '') in n or n in p.replace(' ', '') for p in products)

    out: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    for d in _dirs():
        if not _wanted(d.name):
            continue
        info_path = d / '商品信息.json'
        if not info_path.is_file():
            skipped.append({'folder': d.name, 'reason': '缺少 商品信息.json'})
            continue
        try:
            info = json.loads(info_path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            skipped.append({'folder': d.name, 'reason': f'商品信息.json 不可读: {exc}'})
            continue
        if source_attrs_missing(info):
            skipped.append({'folder': d.name, 'reason': SKIP_NO_ATTRS})
            continue
        v_skip = video_skip_reason(d, info)
        if v_skip:
            skipped.append({'folder': d.name, 'reason': v_skip})
            continue
        cat = match_category(info, matrix)
        leaf = str(info.get('category_path') or '').split('->')[-1].strip()
        variant, brand_required = leaf_map.get(
            (cat.get('kb_leaf') if cat else None) or leaf, ('AB', False))
        img34 = sorted(main_image_dir(d, '3:4').glob('*.jpg'))
        out.append({
            'folder': str(d), 'name': d.name, 'title': str(info.get('title') or d.name),
            'category_leaf': leaf, 'variant': variant, 'brand_required': brand_required,
            'cat_id': (cat or {}).get('cat_id'), 
            'sku_count': len(info.get('skus') or []), 'img34_count': len(img34),
        })
    if not out:
        no_attrs = sum(1 for x in skipped if x['reason'] == SKIP_NO_ATTRS)
        raise RuntimeError(f'素材根目录下没有可用商品（需含 商品信息.json 的文件夹）: {material_root}'
                           + (f'；过滤条件 {products} 无命中' if products else '')
                           + (f'；{no_attrs} 品因类目属性为空（Y 列）跳过' if no_attrs else ''))
    return {'material_root': str(material_root), 'products': out, 'skipped': skipped}


# ── 发布器（scripts/publish_v7.py Publisher 全量移植；只改：日志→事件、截图→任务目录、
#    验证码→AttentionRequired、必填候选注入、DRY 由外部注入） ─────────────────────


class RealPublisher:
    def __init__(self, page, folder: Path, task_dir: Path, log: Callable[[str], None],
                 cat_entry: Optional[Dict[str, Any]] = None, dry: bool = False,
                 cat_id: Optional[str] = None, region: Optional[Tuple[str, str]] = None):
        self.page = page
        self.folder = folder
        self.info = json.loads((folder / '商品信息.json').read_text(encoding='utf-8'))
        self.img34 = sorted(main_image_dir(folder, '3:4').glob('*.jpg'))
        self.img11 = sorted(main_image_dir(folder, '1:1').glob('*.jpg'))
        self.out = task_dir / 'shots' / folder.name[:24]
        self.out.mkdir(parents=True, exist_ok=True)
        self.region = tuple(region) if region else DEFAULT_REGION  # 发货地设置项
        # 备注（非信息表来的值：推导/默认规则），调用方写进事件和 manifest，检查页列为必看项
        self.notes: List[Dict[str, str]] = []
        self.attrs = inject_required_defaults(parse_attrs(self.info, self.notes), cat_entry, self.notes)
        for n in self.notes:
            self._log_note(log, n)
        self._brand_required = bool((cat_entry or {}).get('brand_required_page'))
        self.dry = dry
        self.cat_id = str(cat_id) if cat_id else None  # 数据驱动类目（矩阵 catId）
        self._log = log
        # 防重复发布（2026-11-07 P0）：首次点「提交宝贝信息」前回调（调用方在此写台账
        # 「提交中」）；submit_clicked=True 后任何不确定结果都按 SubmitOutcomeUnknown 处理
        self.before_submit_click: Optional[Callable[[], None]] = None
        self.timings: List[Dict[str, Any]] = []   # 分步计时（instrument_timings 写入）
        self.submit_clicked = False
        self.last_pick_by_title = False   # pick_first_option 这次是否按标题关键词选中

    def log(self, step: int, msg: str) -> None:
        self._log(f'[{step}] {msg}')

    @staticmethod
    def _log_note(log: Callable[[str], None], n: Dict[str, str]) -> None:
        log(f"[备注] {n['source']}｜{n['field']}={n['value']}" + (f"（{n['detail']}）" if n.get('detail') else ''))

    def note(self, source: str, field: str, value: str, detail: str = '') -> None:
        n = make_note(source, field, value, detail)
        self.notes.append(n)
        self._log_note(self._log, n)

    async def shot(self, name: str) -> None:
        await self.page.screenshot(path=str(self.out / f'{name}.png'))

    async def _pick_failed(self, label: str, what: str) -> None:
        """选图失败：先截图留证；有风控层 → 人工介入（停批，不绕过）；没有 → 调用方按普通失败抛。"""
        try:
            await self.shot(f'pick_fail_{label.replace(":", "")}')
        except Exception:  # noqa: BLE001 —— 截图失败不掩盖原错误
            pass
        hit = await risk_widget_visible(self.page)
        if hit:
            raise AttentionRequired('captcha', f'[{label}] {what}时页面有风控/验证层（{hit}）：'
                                               '请在浏览器里人工处理后再继续，不要绕过')

    async def guard_captcha(self) -> None:
        """验证码/风控可见 → 人工介入（§16.9 选择器组；不自动处理）。"""
        hit = await self.page.evaluate(CAPTCHA_JS)
        if hit:
            raise AttentionRequired('captcha', f'页面出现验证码/风控元素（{hit}）：请在打开的浏览器窗口人工完成后继续任务')

    # ═════════ 数据驱动发布（矩阵 catId 直连表单；类目不再依赖 AI 识图）═════════
    FORM_URL = 'https://item.upload.taobao.com/sell/v2/publish.htm?catId={cat_id}'

    async def open_publish_by_catid(self, upload_images: bool = True) -> Dict[str, Any]:
        """catId 直连发布表单（实测与手动搜索发品同构）→ 表单内上传 3:4 主图。

        3:4 表单内上传（2026-11-05 攻坚验证）：真 3:4 卡空槽 upload-text 点击 →
        sucai-selector(max=1) → 本地上传真 JPEG 唯一名 → 搜索 → 逐槽「点卡即选即关」。
        注意：1:1 卡含「从3:4主图裁剪」文本，has_text 匹配会误中——必须按
        label 元素文本精确判定。
        """
        page = self.page
        self.log(1, f'catId 直连表单（{self.cat_id}，数据驱动类目）...')
        await page.goto(self.FORM_URL.format(cat_id=self.cat_id),
                        wait_until='domcontentloaded', timeout=30000)
        for _ in range(15):
            await _sleep(2)
            await guard_page(page)  # 跳登录页时立即人工介入，不等 30s 后报「表单未加载」
            ok = await page.evaluate(
                "() => !!document.querySelector('#sell-field-descRepublicOfSell, .sell-component-sale-props')")
            if ok:
                break
        else:
            raise RuntimeError(f'catId 表单未加载: {page.url[:60]}')
        await page.evaluate('document.querySelectorAll(\'[class*="PendantWrapper"]\').forEach(el => el.remove())')
        await guard_page(page)
        # 品牌不再默认「无品牌」：fill_attributes 开头按 fill_brand 规则处理（A.6）
        await _sleep(5)  # 表单就绪≠图片卡水合完成，点击太早无效（实测）
        if not upload_images:
            # 板块化（P1）：类目板块只开表单，主图由 images_34 / images_11 板块各自上传
            return {'form_url': page.url[:80], 'cat_id': self.cat_id, 'images': {}}
        imgs = await self.upload_form_images()
        self._form_imgs = imgs
        return {'form_url': page.url[:80], 'cat_id': self.cat_id,
                'images': getattr(self, '_form_imgs', {})}

    async def _upload_card_images(self, label: str, files: List[Path], kind: str) -> int:
        """通用表单卡图上传（3:4主图/1:1主图/宝贝长图 同构，2026-11-05 攻坚验证）。

        链路：真卡空槽 upload-text 点击（悬停+scrollIntoView 后取坐标）→
        sucai-selector(max=1) → 本地上传真 JPEG 唯一名 image_name(kind)（{编码}_{kind}_{NN}）
        （库内去重/分批/成功确认）→ 搜索 → 逐槽「点卡即选即关」升序回填。
        label 必须按 label 元素文本精确匹配（1:1 卡含「从3:4主图裁剪」文本，
        has_text 会误中）。返回已填充槽位数。
        """
        page = self.page
        if not files:
            return 0
        import shutil
        staging = self.out / f'{kind}_staging'
        staging.mkdir(parents=True, exist_ok=True)
        code = image_code(self.info)
        staged = []
        for j, src in enumerate(files, 1):
            dest = staging / image_name(self.info, kind, j)
            shutil.copyfile(src, dest)
            staged.append(dest)
        names = [q.name for q in staged]

        async def _upload_text_xy():
            await page.evaluate("""(label) => { for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
                if (!w.offsetParent) continue;
                const lab = w.querySelector('.sell-component-info-wrapper-label');
                const t = lab ? (lab.textContent||'').replace(/[*\s]/g,'') : '';
                if (t !== label) continue;
                const up = w.querySelector('.upload-text');
                if (up) { up.scrollIntoView({block: 'center'}); return; } } }""", label)
            await _sleep(0.5)
            return await page.evaluate("""(label) => { let xy = null;
                for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
                    if (!w.offsetParent) continue;
                    const lab = w.querySelector('.sell-component-info-wrapper-label');
                    const t = lab ? (lab.textContent||'').replace(/[*\s]/g,'') : '';
                    if (t !== label) continue;
                    const up = w.querySelector('.upload-text');
                    if (up) { const r = up.getBoundingClientRect();
                        xy = {x: r.x + r.width/2, y: r.y + r.height/2}; break; }
                } return xy; }""", label)

        async def _tiles():
            return await page.evaluate("""(label) => { for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
                if (!w.offsetParent) continue;
                const lab = w.querySelector('.sell-component-info-wrapper-label');
                const t = lab ? (lab.textContent||'').replace(/[*\s]/g,'') : '';
                if (t === label)
                    return [...w.querySelectorAll('.drag-item')].filter(x => x.offsetParent).map(x => !!x.querySelector('img'));
            } }""", label)

        async def _guard_picker():
            await guard_page(page)
            hit = await risk_widget_visible(page)
            if hit:
                raise AttentionRequired('captcha', f'图片操作出现验证码/风控元素（{hit}），请人工处理后继续')

        async def _open_selector(attempts=3):
            await _guard_picker()
            xy = await _upload_text_xy()
            if not xy:
                return None
            # 悬停是命门：tile 点击处理器 hover 后才绑定；scrollIntoView 防视口外坐标
            await page.mouse.move(xy['x'], xy['y'])
            await _sleep(0.6)
            xy = await _upload_text_xy()
            if not xy:
                return None
            for _try in range(attempts):
                await _guard_picker()
                # 上一槽回填后旧 iframe 仍可能短暂留在 DOM。仅接受本次点击新建的 frame，
                # 不能拿 page.frames 中第一个匹配项冒充本次选择器。
                previous_frames = tuple(page.frames)
                await page.mouse.click(xy['x'], xy['y'])
                for _ in range(10):
                    await _sleep(1)
                    await _guard_picker()
                    candidates = [fr for fr in page.frames
                                  if 'sucai-selector-ng' in fr.url and not fr.is_detached()
                                  and all(fr is not old for old in previous_frames)]
                    if len(candidates) == 1:
                        return candidates[0]
                    if len(candidates) > 1:
                        raise RuntimeError(f'[{label}] 本次打开了多个素材选择器，停止点取')
                await _sleep(2)
            return None

        async def _search_titles(prefix: str):
            """选择器内搜索前缀，返回结果标题集（去重/复核都用它——可见网格有
            翻页盲区，实测漏检导致重复上传）"""
            try:
                await selector_search(page, sel, prefix)
                return await sel.evaluate(SELECTOR_TITLES_JS)
            except Exception:
                return []

        prepared_selector = None
        filled = (await _tiles()) or []
        if not any(filled):
            sel = await _open_selector()
            if sel is None:
                await self._pick_failed(label, '选择器未开')
                raise RuntimeError(f'[{label}] 选择器未开')
            todo = staged  # 搜索服务端索引不稳（实测漏检），放弃预去重——重传产生
                            # 同名副本可接受（点取按网格 newest-first 首中，不影响正确性）
            if all_preuploaded(names):
                # 预传台账说都在库：搜一遍确认能找到就不传，找不到的退回现场上传
                miss = await find_preuploaded_in_selector(page, sel, f'{code}_{kind}_', names)
                if miss:
                    self.log(2, f'[{label}] 预传台账有但选择器搜不到 {miss[:3]}，退回现场上传')
                else:
                    todo = []
                    self.log(2, f'[{label}] 已预传 {len(names)} 张，跳过上传直接点取')
            upload_failed = False
            for bi in range(0, len(todo), 5):
                batch = todo[bi:bi + 5]
                done = False
                for _att in range(3):
                    try:
                        async with page.expect_file_chooser(timeout=4000) as fc_info:
                            await sel.locator('button', has_text='本地上传').first.click()
                        chooser = await fc_info.value
                        await chooser.set_files([str(x) for x in batch])
                    except Exception:
                        try:
                            fi = sel.locator("input[type='file']").first
                            await fi.set_input_files([str(x) for x in batch], timeout=4000)
                        except Exception:
                            continue
                    for _w in range(30):
                        await _sleep(1)
                        st = await sel.evaluate(
                            "() => { const p = document.querySelector('[class*=\"UploadPanel\"]');"
                            " if (!p || !p.offsetParent) return {open:false};"
                            " const t = p.textContent || '';"
                            " return {open:true, ok:/个文件上传成功/.test(t) && !/上传中/.test(t)}; }")
                        if st.get('ok'):
                            done = True
                            break
                        if not st.get('open') and _w >= 2:
                            # 「上传后自动关闭」勾选态：面板关闭=已完成（等文案必假失败）
                            done = True
                            break
                    if done:
                        break
                    await _sleep(2)
                if not done:
                    upload_failed = True
            if todo and not upload_failed:
                self.log(2, f'[{label}] 上传 {len(todo)} 张成功（搜索去重后）')
                await sel.evaluate("""() => { const p = document.querySelector('[class*="UploadPanel"]');
                    if (p && p.offsetParent) for (const b of p.querySelectorAll('button'))
                        if (b.offsetParent && (b.textContent||'').trim() === '完成' && !b.disabled) { b.click(); return; } }""")
                await _sleep(1.5)
            if upload_failed:
                # 上传器报失败≠图不在库：复核搜索，全部名字在库即放行（不假败）
                titles2 = await _search_titles(f'{code}_{kind}_')
                have2 = {t for t in titles2} | {t.replace('.jpg', '').replace('.webp', '') for t in titles2}
                missing = [q.name for q in staged
                           if q.name not in have2 and q.name.replace('.jpg', '') not in have2]
                if missing:
                    raise RuntimeError(f'[{label}] 上传失败且库中缺 {missing[:3]}')
                self.log(2, f'[{label}] 上传器报失败但搜索复核全在库，放行')
            # 预传检查/上传已经打开了选择器，首槽复用它，不再重复点击根页面入口。
            prepared_selector = sel

        # 逐槽：开选择器 → 搜该槽唯一名 → 点卡（即选即关）；升序=槽序
        sec = _Sections()   # 阶段 0：按环节计时（只记录）
        for j, name in enumerate(names, 1):
            mk = sec.mark()
            filled = (await _tiles()) or []
            if len(filled) >= j and filled[j - 1]:
                continue  # 续跑：该槽已有图
            await _guard_picker()
            before = await self._card_tile_srcs(label)
            if before is None or (len(before) >= j and before[j - 1]):
                raise RuntimeError(f'[{label}] 第 {j} 槽点取前图片状态已变化，停止')
            if prepared_selector is not None:
                sel, prepared_selector = prepared_selector, None
                if sel.is_detached():
                    raise RuntimeError(f'[{label}] 第 {j} 槽初始选择器已关闭，停止')
                # 保留原来开窗后的等待，不通过缩短搜索节奏解决生命周期问题。
                await _sleep(1)
            else:
                sel = await _open_selector(attempts=1)
            mk = sec.add('悬停点开及等选择器', mk)
            if sel is None:
                await self._pick_failed(label, f'第 {j} 槽新选择器未开')
                raise RuntimeError(f'[{label}] 第 {j} 槽新选择器未开，不使用缓存的旧窗口')
            stem = name.rsplit('.', 1)[0]
            selection_error = None
            self.log(2, f'[{label}] 第 {j} 槽点取 {name}')
            try:
                await _sleep(1.5)                      # 等网格出来（可能保留着上次的搜索结果）
                mk = sec.add('等网格', mk)
                card = exact_title_card(sel, stem)
                if not await card.count():                    # 不在眼前才搜，少调搜索接口
                    await selector_search(page, sel, stem)
                    card = exact_title_card(sel, stem)
                sb = await selector_search_box(sel)
                if not await card.count():
                    # 搜索索引不稳（无选项但图在库）：清空搜索回全量网格再匹配
                    await sb.click()
                    await page.keyboard.press('ControlOrMeta+a')
                    await page.keyboard.press('Backspace')
                    await page.keyboard.press('Enter')
                    await _sleep(2.5)
                    card = exact_title_card(sel, stem)
                if not await card.count():
                    raise RuntimeError(f'[{label}] 第 {j} 槽搜索无结果 [{stem}]')
                mk = sec.add('搜索', mk)
                await _guard_picker()
                await card.scroll_into_view_if_needed()
                await card.click()
                # 两种卡型选择器（URL realTimeSelect 参数决定）：
                #   true（3:4/1:1）＝点卡即选即关，frame 销毁；
                #   false（宝贝长图）＝点卡只勾选，须再点底栏「确定（N）」（勾选
                #   后才现身，带计数）——2026-11-05 攻坚实测
                await _sleep(1.0)
                try:
                    okbtn = sel.locator('button', has_text='确定').first
                    if await okbtn.count():
                        await okbtn.scroll_into_view_if_needed()
                        await okbtn.click()
                except Exception as exc2:
                    if 'detached' not in str(exc2).lower():
                        raise
                    selection_error = exc2
            except Exception as exc:
                if not isinstance(exc, AttentionRequired) and 'detached' in str(exc).lower():
                    selection_error = exc
                else:
                    if not isinstance(exc, AttentionRequired):
                        await self._pick_failed(label, f'第 {j} 槽点图')
                    raise
            mk = sec.add('点卡', mk)
            await _sleep(1.5)
            # 断开可能发生在正常回填后，也可能发生在点图前；以主页面的目标槽为准。
            # 未回填绝不能继续下一张，否则第 3 张会占第 2 槽，最终只剩 1、3、4、5。
            landed = False
            for poll in range(21):
                await _guard_picker()
                after = await self._card_tile_srcs(label)
                if after is not None:
                    width = max(len(before), len(after), j)
                    prior = list(before) + [None] * (width - len(before))
                    current = list(after) + [None] * (width - len(after))
                    if any(prior[k] != current[k] for k in range(width) if k != j - 1):
                        await self._pick_failed(label, f'第 {j} 槽改变了其他图片')
                        raise RuntimeError(f'[{label}] 第 {j} 槽点取后其他槽图片变化，停止')
                    if current[j - 1] and sum(bool(src) for src in current) == sum(bool(src) for src in prior) + 1:
                        landed = True
                        break
                if poll < 20:
                    await _sleep(0.5)  # 只读主页面，不重开选择器、不重试点图
            if not landed:
                await self._pick_failed(label, f'第 {j} 槽未回填')
                raise RuntimeError(f'[{label}] 第 {j} 槽 {name} 未回填，停止，不继续下一槽') from selection_error
            suffix = '（选择器关闭后已核实回填）' if selection_error else ''
            self.log(2, f'[{label}] 第 {j} 槽已回填{suffix}')
            sec.add('换槽前等', mk)
        tiles = (await _tiles()) or []
        got = sum(1 for t in tiles if t)
        self.log(2, f'[{label}] {got}/{len(files)} 槽')
        if sec.acc:
            self.log(2, f'[计时·槽] {label} ' + sec.flush(self, f'槽:{label}'))
        return got

    async def upload_form_images(self) -> Dict[str, Any]:
        """catId 直连表单的主图族上传：3:4（必填）→ 1:1（本地优先，无素材留给
        3:4 裁剪降级）→ 宝贝长图（竖图 2:3，有素材才传）。全部按文件名升序逐槽。"""
        r34 = await self.upload_images_34()
        n11 = await self.upload_images_11()
        nv = await self.upload_vertical()
        return {'m34': r34['m34'], 'm34_expect': r34['m34_expect'], 'q11': n11, 'vertical': nv}

    async def upload_images_34(self) -> Dict[str, Any]:
        """3:4 主图（P1 从 upload_form_images 拆出，逻辑未改）。
        门槛 = 采集应有张数且 ≥1（A.6，用户 2026-11-07：有的品源头就 4 张主图；
        3:4 必须至少 1 张，源表没有就不发——用户要求，平台不标必填也不放开）。
        旧版写死 5；更早的 min(5,len(img34)) 在空目录时=0 形同虚设——两头都要堵：
        本地少于应有张数（下载不全）→ 素材缺失；应有 0 张 → 素材缺失。"""
        e34, rec34 = expected_image_count(self.info, 'm34', len(self.img34), MAX_MAIN_IMAGES)
        if e34 < 1 or len(self.img34) < e34:
            await self.shot('m34_incomplete')
            raise RuntimeError(f'3:4 主图素材不全：本地 {len(self.img34)} 张 / 应有 {e34} 张'
                               f'{"" if rec34 else "（采集未记录应有张数）"}，发布中止')
        n34 = await self._upload_card_images('3:4主图', self.img34[:e34], 'm34')
        if n34 != e34:
            await self.shot('m34_incomplete')
            raise RuntimeError(f'3:4 主图槽位不全 {n34}/{e34}，发布中止')
        if not rec34:
            self.note('系统', '3:4主图', str(e34), '采集时未记录应有张数，按本地张数核对')
        return {'m34': n34, 'm34_expect': e34}

    async def upload_images_11(self) -> int:
        """1:1 主图（P1 从 upload_form_images 拆出，逻辑未改）。无素材 → 登记推导，返回 0
        （交给平台从 3:4 裁剪；板块化后由 images_11 板块调 crop_11_from_34）。"""
        e11, _ = expected_image_count(self.info, 'm11', len(self.img11), MAX_MAIN_IMAGES)
        n11 = 0
        if self.img11:
            if len(self.img11) < e11:
                raise RuntimeError(f'1:1 主图素材不全：本地 {len(self.img11)} 张 / 应有 {e11} 张，发布中止')
            want11 = e11 or min(len(self.img11), MAX_MAIN_IMAGES)
            n11 = await self._upload_card_images('1:1主图', self.img11[:want11], 'm11')
            if n11 != want11:
                await self.shot('m11_incomplete')
                raise RuntimeError(f'1:1 主图槽位不全 {n11}/{want11}，发布中止')
        else:
            self.note('推导', '1:1主图', '从3:4裁剪', '无 1:1 素材，交给平台从 3:4 主图裁剪')
        return n11

    async def upload_vertical(self) -> int:
        """宝贝长图（竖图 2:3）独立模块：编辑补齐链路单独可调（2026-11-06 从
        upload_form_images 抽出——此前编辑分支调 fill_images_11 只覆盖 1:1，长图
        从未被编辑流程上传过）。无素材返回 -1。
        素材原样上传、不做二次处理（用户 2026-11-07 定；此前宽 <1440 会放大到 1440x2160）。"""
        vertical = self.folder / '竖图.jpg'
        if not vertical.is_file():
            self.log(2, '宝贝长图：无竖图.jpg 素材（missing）')
            return -1
        return await self._upload_card_images('宝贝长图', [vertical], 'long')

    async def fill_long_image(self) -> int:
        """编辑补齐用：宝贝长图卡空着才补（已有图不动）。返回卡里图数；卡不存在/没素材返回 -1。"""
        tiles = await self._card_tile_srcs('宝贝长图')
        action = plan_long_image(tiles, (self.folder / '竖图.jpg').is_file())
        self.log(6, f"宝贝长图：卡现有 {sum(1 for t in (tiles or []) if t)} 张 → {action}")
        if action == 'skip':
            return sum(1 for t in tiles if t)
        if action != 'fill':
            return -1
        n = await self.upload_vertical()
        if n < 1:
            await self.shot('long_incomplete')
            raise RuntimeError(f'宝贝长图没填上 {n}/1')
        return n

    async def fill_stock_mode(self, mode: str = '拍下减库存') -> bool:
        """库存扣减方式（表单字段「库存扣减方式」）。mode=拍下减库存|付款减库存。

        2026-11-07 P0 重写：先读当前**选中值**（read_stock_mode），已是目标就不动；
        否则点目标选项后**再读一次**，选中值真变成目标才返回 True。旧实现用整块文字
        是否包含 mode 判「已是目标值」——单选组恒为真，从不点击且报 ok。"""
        page = self.page
        cur = await read_stock_mode(page)
        if cur is None:
            self.log(10, f'库存扣减方式({mode}): 表单无此字段')
            return False
        if mode in str(cur.get('value') or ''):
            self.log(10, f'库存扣减方式({mode}): 已是目标值')
            return True
        if cur.get('kind') == 'select':
            await page.evaluate(STOCK_MODE_CLICK_JS, {'mode': mode, 'part': 'trigger'})
            await _sleep(0.8)
            opt = page.locator('.next-overlay-wrapper.opened li, .next-select-popup-wrap li').filter(has_text=mode).first
            try:
                await opt.click(timeout=3000)
            except Exception:
                await page.keyboard.press('Escape')
        else:
            # 真实鼠标点圆点（React 单选，JS click 有时不触发 onChange）；找不到再退 JS
            dot = page.locator('#sell-field-subStock .radio-item').filter(has_text=mode).locator('.next-radio-wrapper').first
            clicked = False
            if await dot.count():
                try:
                    await dot.scroll_into_view_if_needed()
                    await dot.hover()
                    await _sleep(0.3)
                    await dot.click(timeout=3000)
                    clicked = True
                except Exception:
                    clicked = False
            if not clicked:
                clicked = await page.evaluate(STOCK_MODE_CLICK_JS, {'mode': mode, 'part': 'radio'})
            if not clicked:
                self.log(10, f"库存扣减方式({mode}): 找不到该选项 options={[o.get('text') for o in cur.get('options') or []]}")
                return False
        await _sleep(0.6)
        after = await read_stock_mode(page)
        ok = bool(after) and mode in str(after.get('value') or '')
        self.log(10, f"库存扣减方式({mode}): {'已设置' if ok else '点击后仍未选中'}（当前={(after or {}).get('value')}）")
        return ok

    # ═════════ 类目页（open_publish 步）═════════
    async def category_stage(self) -> Dict[str, Any]:
        page = self.page
        self.log(1, '发布页...')
        await page.goto(PUBLISH_URL, wait_until='domcontentloaded', timeout=30000)
        await _sleep(5)
        await self.guard_captcha()
        # 悬浮挂件会盖住「确认，下一步」按钮——类目页就要清
        await page.evaluate('document.querySelectorAll(\'[class*="PendantWrapper"]\').forEach(el => el.remove())')
        if '登录' in await page.title():
            raise AttentionRequired('login_expired', '发布页跳转登录：请在打开的浏览器窗口完成登录后继续任务')
        # 类目页可能停在搜索发品 tab（会话记忆）——切「以图发品」恢复原生上传
        try:
            await page.get_by_text('以图发品', exact=True).first.click(timeout=4000)
            await _sleep(2)
        except Exception:
            pass

        self.log(2, f'传 3:4 主图 {min(5, len(self.img34))} 张...')
        fi = page.locator("input[type='file']").first
        await fi.set_input_files([str(p) for p in self.img34[:5]])
        await _sleep(2)
        await page.evaluate('document.querySelectorAll(\'[class*="PendantWrapper"]\').forEach(el => el.remove())')
        for i in range(60):
            await _sleep(1)
            text = await page.inner_text('body')
            if UPLOAD_FAIL.search(text):
                raise RuntimeError('图片上传失败')
            if not UPLOAD_WAIT.search(text) and i > 5:
                self.log(2, f'完成 ({i + 1}s)')
                break

        cat_tail = (self.info.get('category_path') or '').split('->')[-1].strip()
        self.log(3, f'类目（目标 {cat_tail}）...')
        picked = await page.evaluate("""
            (cat) => {
                const items = [...document.querySelectorAll('div, span')].filter(el => {
                    const t = (el.textContent || '').trim();
                    return t.includes(cat) && el.children.length <= 2 && el.offsetParent !== null && t.length < 30;
                });
                if (items.length) { items[0].click(); return true; }
                return false;
            }
        """, cat_tail)
        if not picked:
            # 不再兜底「第一个建议」——图片误判源（全身照裙子→短外套，用户实测），
            # AI 建议不含源类目即显式失败；根治靠 catId 直连（open_publish_by_catid）
            await self.shot('cat_no_match')
            raise RuntimeError(f'AI 类目建议不含源类目[{cat_tail}]，拒绝盲选（请补录矩阵 catId 后重跑）')
        await _sleep(1)

        self.log(4, '下一步...')
        # 部分类目页有品牌必填下拉：按钮禁用时先打开品牌下拉（A.6：HERLAND/她地 → 其他）
        await page.evaluate("""
            () => {
                const b = [...document.querySelectorAll('button')].find(x => x.textContent.includes('下一步'));
                if (b && b.disabled) {
                    const sels = [...document.querySelectorAll('[class*="next-select-trigger"]')].filter(s => s.offsetParent && !s.textContent.trim());
                    if (sels.length) sels[0].click();
                } else if (b) { b.click(); }
            }
        """)
        await _sleep(1.5)
        brand_open = await page.evaluate("""
            () => [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                .some(e => e.getBoundingClientRect().height > 30)
        """)
        if brand_open:
            chosen, fallback = await self._pick_brand()
            if chosen and fallback:
                self.note('默认规则', '品牌', chosen, f'搜不到 {BRAND_PRIMARY}，按规则选「{chosen}」')
            self.log(4, f'品牌={chosen}' if chosen else '品牌未选上（下一步可能仍禁用）')
            await _sleep(1.5)
        await page.evaluate("() => { const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('下一步')); if(b) b.click(); }")
        for attempt in range(3):
            await _sleep(8)
            if 'v2/publish' in page.url:
                break
            # 重试：先重点类目建议再点下一步（建议未选上会导致下一步无效）
            self.log(4, f'重试 {attempt + 1}：重新选类目...')
            await page.evaluate("""
                (cat) => {
                    const items = [...document.querySelectorAll('div, span')].filter(el => {
                        const t = (el.textContent || '').trim();
                        return t.includes(cat) && el.children.length <= 2 && el.offsetParent !== null && t.length < 30;
                    });
                    if (items.length) { items[0].click(); }
                    else {
                        const any = [...document.querySelectorAll('div, span')].filter(el =>
                            el.children.length <= 2 && el.offsetParent !== null &&
                            /衫|裙|外套|西服|衬衫|套装|裤/.test((el.textContent||'').trim()) &&
                            (el.textContent||'').trim().length < 20);
                        if (any.length) any[0].click();
                    }
                }
            """, cat_tail)
            await _sleep(2)
            await page.evaluate("() => { const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('下一步')); if(b) b.click(); }")
        if 'v2/publish' not in page.url:
            raise RuntimeError(f'未进表单: {page.url[:60]}')
        await page.evaluate('document.querySelectorAll(\'[class*="PendantWrapper"]\').forEach(el => el.remove())')
        await page.evaluate('window.scrollTo(0, 0)')
        await _sleep(2)
        self.log(4, f'进入表单 {page.url[:52]}')
        return {'form_url': page.url[:80]}

    # ═════════ 标题（标签遍历+keyboard.type）═════════
    async def fill_title(self) -> None:
        page = self.page
        self.log(5, '标题...')
        pos = await page.evaluate("""
            () => {
                const labs = [...document.querySelectorAll('span,label,div')].filter(e =>
                    (e.textContent||'').trim().includes('宝贝标题') && e.children.length === 0 && e.offsetParent);
                for (const l of labs) {
                    let n = l.parentElement;
                    for (let i = 0; i < 5 && n; i++) {
                        const inp = n.querySelector && n.querySelector('input');
                        if (inp && inp.offsetParent) {
                            inp.scrollIntoView({block: 'center'});
                            const r = inp.getBoundingClientRect();
                            return {x: r.x + r.width/2, y: r.y + r.height/2, cur: inp.value};
                        }
                        n = n.parentElement;
                    }
                }
                return null;
            }
        """)
        if not pos:
            raise RuntimeError('标题框未找到')
        if pos['cur']:
            self.log(5, f"已有值 {pos['cur'][:20]}")
            return
        await page.mouse.click(pos['x'], pos['y'])
        await _sleep(0.5)
        await page.keyboard.press('ControlOrMeta+a')
        await page.keyboard.type(self.info['title'], delay=30)
        await _sleep(1)
        chk = await page.evaluate("""
            () => {
                const labs = [...document.querySelectorAll('span,label,div')].filter(e =>
                    (e.textContent||'').trim().includes('宝贝标题') && e.children.length === 0 && e.offsetParent);
                for (const l of labs) {
                    let n = l.parentElement;
                    for (let i = 0; i < 5 && n; i++) {
                        const inp = n.querySelector && n.querySelector('input');
                        if (inp && inp.offsetParent) return inp.value;
                        n = n.parentElement;
                    }
                }
                return '';
            }
        """)
        if not chk:
            raise RuntimeError('标题输入未生效')
        self.log(5, f'{chk[:24]} 完成')

    # ═════════ 1:1 图（本地优先，无本地/失败 → 从3:4裁剪）═════════
    async def fill_images_11(self) -> None:
        page = self.page
        # catId 直连流程已在 open 步传过 1:1（本地优先）——已填则跳过
        pre = getattr(self, '_form_imgs', None)
        if pre and pre.get('q11'):
            self.log(6, f"1:1 已在 open 步传 {pre['q11']} 张")
            return
        self.log(6, '1:1 主图...')
        want11 = 0
        if self.img11:
            e11, _ = expected_image_count(self.info, 'm11', len(self.img11), MAX_MAIN_IMAGES)
            want11 = min(e11 or len(self.img11), len(self.img11), MAX_MAIN_IMAGES)
        tiles = await self._card_tile_srcs('1:1主图')
        action = plan_11_images(tiles, bool(self.img11), want11)
        crops = sum(1 for t in (tiles or []) if t and CROP_MARK in t)
        self.log(6, f'1:1 卡现有 {sum(1 for t in (tiles or []) if t)} 张（裁剪图 {crops}）、素材 {len(self.img11)} 张 → {action}')
        if action == 'skip':
            return
        if action == 'crop':
            await self.crop_11_from_34()
            return
        if action == 'replace':
            if not await self._clear_card('1:1主图'):
                raise RuntimeError('1:1 主图卡里的裁剪图没删干净，不往上填')
        n = await self._upload_card_images('1:1主图', self.img11[:want11], 'm11')
        if n != want11:
            await self.shot('m11_incomplete')
            raise RuntimeError(f'1:1 主图槽位不全 {n}/{want11}')

    async def _card_tile_srcs(self, label: str) -> Optional[List[Optional[str]]]:
        """图片卡（3:4主图/1:1主图/宝贝长图）各槽的图址；卡不存在 → None。"""
        return await self.page.evaluate("""(label) => { for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
            if (!w.offsetParent) continue;
            const lab = w.querySelector('.sell-component-info-wrapper-label');
            const t = lab ? (lab.textContent || '').replace(/[*\\s]/g, '') : '';
            if (t !== label) continue;
            return [...w.querySelectorAll('.drag-item')].filter(x => x.offsetParent)
                .map(x => { const i = x.querySelector('img'); return i ? (i.getAttribute('src') || '') : null; });
          } return null; }""", label)

    async def _clear_card(self, label: str, limit: int = 12) -> bool:
        """逐张删除；先确认菜单属于目标首图，每次只允许该图减少且其他卡不变。"""
        page = self.page

        async def guard():
            # 清菜单、删除和确认前都检查，不能用 Escape 清掉新出现的验证/登录提示。
            await guard_page(page)
            hit = await risk_widget_visible(page)
            if hit:
                raise AttentionRequired('captcha', f'图片操作出现验证码/风控元素（{hit}），请人工处理后继续')

        for _ in range(limit):
            await guard()
            before = await page.evaluate(CARD_IMAGE_SOURCES_JS)
            if before is None or label not in before:
                return False
            if not before[label]:
                self.log(6, f'[{label}] 已清空')
                return True
            # 上传选择器销毁后可能残留上一张图的悬停菜单，先真正移出再悬停。
            if await page.locator('.next-dialog:visible').count():
                return False
            await page.mouse.move(0, 0, steps=5)
            await page.keyboard.press('Escape')
            await _sleep(0.8)
            await _sleep(0.4)
            target = {'label': label, 'sources': before[label]}
            trigger_handle = await page.evaluate_handle(CARD_IMAGE_TRIGGER_JS, target)
            try:
                trigger = trigger_handle.as_element()
                if trigger is None:
                    return False
                # 原坐标悬停在跨模块时未切换菜单；由 Playwright 等待目标稳定、滚入视口。
                await trigger.hover()
            finally:
                await trigger_handle.dispose()
            await _sleep(1.0)
            await guard()
            # 返回已校验的具体 DOM 节点，点击时不重新全页选择另一张图的菜单。
            handle = await page.evaluate_handle(CARD_DELETE_MENU_JS, target)
            try:
                item = handle.as_element()
                if item is not None:
                    await item.click()
            finally:
                await handle.dispose()
            if item is None:
                self.log(6, f'[{label}] 未确认删除菜单归属，不点击')
                await page.mouse.move(0, 0, steps=5)
                await _sleep(0.8)
                continue
            await _sleep(1.0)
            await guard()
            # 点击前不存在可见弹窗；只接受本次删除新出现的唯一删除确认框。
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
                await _sleep(1.0)
            after = await page.evaluate(CARD_IMAGE_SOURCES_JS)
            expected = dict(before)
            expected[label] = before[label][1:]
            if after != expected:
                self.log(6, f'[{label}] 删除后目标图槽或其他图片卡变化不符，停止清空')
                return False
            await page.mouse.move(0, 0, steps=5)
            await _sleep(0.6)
        final = await page.evaluate(CARD_IMAGE_SOURCES_JS)
        return final is not None and label in final and not final[label]

    async def crop_11_from_34(self) -> None:
        """1:1 卡片原生「从3:4主图裁剪」按钮（发布页实测）；点后如有确认弹层自动确定。"""
        page = self.page
        clicked = await page.evaluate("""
            () => {
                const norm = t => (t||'').replace(/[*\\s]/g, '');
                for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
                    if (!w.offsetParent) continue;
                    const lab = w.querySelector('[class*="label-container"]');
                    const label = lab ? norm(lab.textContent) : '';
                    if (!label.includes('1:1')) continue;
                    for (const b of w.querySelectorAll('button, [role="button"], span')) {
                        if (!b.offsetParent) continue;
                        if ((b.textContent||'').trim().includes('从3:4主图裁剪')) { b.click(); return true; }
                    }
                }
                return false;
            }
        """)
        if not clicked:
            self.log(6, '未找到「从3:4主图裁剪」入口（跳过，平台提交时自动处理）')
            return
        if not any(n['field'] == '1:1主图' for n in self.notes):
            self.note('推导', '1:1主图', '从3:4裁剪', '无可用 1:1 素材，用平台裁剪')
        await _sleep(2)
        # 裁剪确认弹层（若有）：弹层内 确定/完成/裁剪
        for _ in range(6):
            ok = await page.evaluate("""
                () => {
                    const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-dialog, [class*="crop"]')]
                        .filter(e => e.getBoundingClientRect().height > 80);
                    if (!els.length) return false;
                    const e = els[els.length - 1];
                    const btn = [...e.querySelectorAll('button')].find(b =>
                        b.offsetParent && /确\\s*定|完\\s*成|裁\\s*剪/.test(b.textContent || ''));
                    if (btn) { btn.click(); return true; }
                    return false;
                }
            """)
            if ok:
                self.log(6, '3:4→1:1 裁剪已确认')
                await _sleep(2)
                return
            await _sleep(1)
        self.log(6, '3:4→1:1 裁剪已触发（无确认弹层）')

    # ═════════ 导购标题（label 遍历 + 打字；30 字符上限）═════════
    async def fill_video(self) -> Dict[str, Any]:
        """主图视频（2026-11-10 用户定，规则见 taobao_video 模块头）：源表「新版视频1」有视频才填，
        块里已有视频不动；库里按名字点取，没有就现场上传。填不上抛错（不带视频发 = 违背一一对应）。"""
        from task_runner.executors import taobao_video as tv
        try:
            r = await tv.fill_video(self.page, self.folder, self.info, self.out / 'video_staging',
                                    lambda m: self.log(6, m))
        except Exception:
            await self.shot('video_fail')
            raise
        k = r.get('kind')
        if k is not None and not k.get('ok'):
            kind = str((self.info.get('video') or {}).get('kind') or '')
            self.note('源数据', '商品视频类型', kind, f"没设成「{kind}」（页面现为「{k.get('now') or '?'}」），人工检查时改")
        return r

    async def fill_guide_title(self) -> None:
        guide = truncate_width(str(self.info.get('guide_title') or ''), 30)
        if not guide:
            self.log(5, '无导购标题素材，跳过')
            return
        page = self.page
        pos = await page.evaluate(FIND_CTRL, ['导购标题'])
        if not pos:
            self.log(5, '页面无导购标题字段，跳过')
            return
        if pos['val'] == guide:
            self.log(5, f'导购标题已有值 {guide[:12]}')
            return
        await page.mouse.click(pos['x'], pos['y'])
        await _sleep(0.4)
        await page.keyboard.press('ControlOrMeta+a')
        await page.keyboard.type(guide, delay=30)
        await _sleep(0.5)
        await page.keyboard.press('Tab')
        self.log(5, f'导购标题 {guide[:16]}')

    # ═════════ 详情图（装修器：清空预填 → 图片模块 → 素材选择器上传+点选+确认）═════════
    # 实测链路（2026-11-05 发布页调试）：「图片」入口 → sucai-selector-ng iframe →
    # 本地上传（原生 chooser）→ UploadPanel 出队列 → 面板「完成」落库置顶网格 →
    # 点新卡选中（勾选）→ 底栏「确定（N）」（带计数，0 张时 disabled 且无计数）→ 模块入图。
    # 精确定位新图 = 上传前网格 src 基线差集（库内已有本店图，不可按店 id 全点）。
    async def fill_detail(self) -> Dict[str, Any]:
        imgs = sorted((self.folder / '详情图').glob('*.jpg'))
        if not imgs:
            self.log(14, '无详情图素材，跳过（提交后平台用主图自动填充）')
            return {'skipped': 'no-material'}
        # 编号按全部详情图算（与预传名 {编码}_detail_{NNN} 一致），超长图跳过但不改别的图的编号
        indexed = list(enumerate(imgs[:100], 1))
        tall = [(j, p) for j, p in indexed if detail_too_tall(p)]
        keep = [(j, p) for j, p in indexed if not detail_too_tall(p)]
        if tall:
            self.note('默认规则', '详情图', f'跳过 {len(tall)} 张超长图',
                      f'高/宽>2（平台要求分割），按规则不分割不上传：{"、".join(p.name for _, p in tall)}'
                      '——人工检查时在后台补')
        if not keep:
            self.log(14, '详情图全是超长图，跳过（提交后平台用主图自动填充）')
            return {'skipped': 'all-too-tall', 'too_tall': len(tall)}
        page = self.page
        n_upload = len(keep)
        # 1) 清空预填详情（AI 识图会预填一组图，混入会串味）——找不到按钮则跳过
        cleared = await page.evaluate("""
            () => {
                const desc = document.querySelector('#sell-field-descRepublicOfSell');
                if (!desc) return false;
                for (const b of desc.querySelectorAll('button, [role="button"]')) {
                    if (!b.offsetParent) continue;
                    if ((b.textContent || '').trim() === '清空') { b.click(); return true; }
                }
                return false;
            }
        """)
        if cleared:
            await _sleep(1)
            await page.evaluate("""
                () => {
                    const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-dialog')]
                        .filter(e => e.getBoundingClientRect().height > 60);
                    if (!els.length) return;
                    const btn = [...els[els.length - 1].querySelectorAll('button')]
                        .filter(b => b.offsetParent).find(b => /确\\s*定/.test(b.textContent || ''));
                    if (btn) btn.click();
                }
            """)
            await _sleep(1)
            self.log(14, '已清空预填详情')
        # 2) 点「图片」入口 → 等素材选择器 iframe
        clicked = await page.evaluate("""
            () => {
                const desc = document.querySelector('#sell-field-descRepublicOfSell');
                if (!desc) return false;
                for (const b of desc.querySelectorAll('button, [role="button"], span, div')) {
                    if (!b.offsetParent) continue;
                    if ((b.textContent || '').trim() === '图片' && b.children.length <= 1) { b.click(); return true; }
                }
                return false;
            }
        """)
        if not clicked:
            raise RuntimeError('详情「图片」入口未找到')
        sel = None
        for _ in range(15):
            await _sleep(1)
            sel = next((fr for fr in page.frames if 'sucai-selector-ng' in fr.url), None)
            if sel:
                break
        if sel is None:
            raise RuntimeError('素材选择器 iframe 未出现')

        # 3) 上传前改唯一文件名（image_name detail：{编码}_detail_{NNN}.jpg）：图片空间允许同名重复、
        #    按内容去重（实测教训）；唯一名保证按库里 tip_title 精确匹配勾选，
        #    跨品 01.jpg 顺序名不撞，且重跑可识别「已传过」。
        import shutil
        staging = self.out / 'staging'
        staging.mkdir(parents=True, exist_ok=True)
        code = image_code(self.info)
        staged = []
        for j, src in keep:
            dest = staging / image_name(self.info, 'detail', j)
            shutil.copyfile(src, dest)
            staged.append(dest)
        names = [p.name for p in staged]
        # 预传（perf-plan 7.11）：台账说全在库 → 选择器按前缀搜出来直接勾选，跳过上传；
        # 搜不全就清空搜索、退回下面的现场上传
        pre_ok = False
        if all_preuploaded(names):
            miss = await find_preuploaded_in_selector(page, sel, f'{code}_detail_', names)
            if miss:
                self.log(14, f'详情：预传台账有但选择器搜不到 {miss[:3]}，退回现场上传')
                await selector_search(page, sel, '')
            else:
                pre_ok = True
                self.log(14, f'详情：已预传 {len(names)} 张，跳过上传直接勾选')
        if not pre_ok:
            # 查库去重：已有唯一名（此前任务/重跑残留）→ 只传缺的；够数全跳过
            def _title_hits(ns):
                return sel.evaluate(
                    """
                    (names) => [...document.querySelectorAll('[class*="PicList_PicturesShow_main-show"]')]
                        .filter(c => c.offsetParent)
                        .filter(c => { const t = c.querySelector('[class*="tip_title"]');
                                       const v = t ? (t.textContent || '').trim() : '';
                                       return names.includes(v) || names.map(x => x.replace(/\\.jpg$/i, '')).includes(v); })
                        .map(c => (c.querySelector('[class*="tip_title"]')?.textContent || '').trim())
                    """, ns)
            existing = list(await _title_hits(names))
            if existing:
                have = {n for n in existing} | {n.replace('.jpg', '') for n in existing}
                staged = [p for p in staged
                          if p.name not in have and p.name.replace('.jpg', '') not in have]
                self.log(14, f'库中已有 {len(existing)} 个唯一名，本次需补传 {len(staged)} 张')

            # 4) 分批投递（5 张/批 × 3 重试）：本地上传控件双态随机（原生 chooser /
            #    面板 input），任一路投递后以「上传面板出现」确认生效；单次大批量
            #    set_files 会被异步快照丢件（实测 31 张只落 3 张）——实测教训全记录。
            CLICK_UPLOAD_JS = """
                () => {
                    for (const b of document.querySelectorAll('button, [role="button"], span')) {
                        if (!b.offsetParent) continue;
                        if ((b.textContent || '').trim() === '本地上传') { b.click(); return true; }
                    }
                    return false;
                }
            """

            async def _deliver(batch) -> bool:
                try:
                    async with page.expect_file_chooser(timeout=4000) as fc_info:
                        await sel.evaluate(CLICK_UPLOAD_JS)
                    chooser = await fc_info.value
                    await chooser.set_files([str(p) for p in batch])
                except Exception:
                    try:
                        fi = sel.locator("input[type='file']").first
                        await fi.set_input_files([str(p) for p in batch], timeout=4000)
                    except Exception:
                        return False
                for _ in range(30):  # 等本批「N 个文件上传成功」且无进行中
                    await _sleep(1)
                    st = await sel.evaluate(
                        "() => { const p = document.querySelector('[class*=\"UploadPanel\"]');"
                        " if (!p || !p.offsetParent) return {open: false};"
                        " const t = p.textContent || '';"
                        " return {open: true, ok: /个文件上传成功/.test(t) && !/上传中/.test(t)}; }")
                    if st.get('ok'):
                        return True
                return False

            delivered = 0
            for bi in range(0, len(staged), 5) if staged else []:

                batch = staged[bi:bi + 5]
                ok = False
                for attempt in range(3):
                    if await _deliver(batch):
                        ok = True
                        break
                    await _sleep(2)
                if not ok:
                    await page.keyboard.press('Escape')
                    raise RuntimeError(f'详情批次 {bi // 5 + 1} 投递失败（3 次重试未确认上传成功）')
                delivered += len(batch)
            self.log(14, f'详情投递 {delivered} 张全部上传成功（唯一名 {code}_detail_NNN）...')
            # 「完成」是网格刷新触发器（网格不实时刷新——实测 23 张传完网格 300s 仍
            # 旧、点完成即全出）：先点掉面板，再轮询网格。
            for _ in range(10):
                panel_done = await sel.evaluate("""
                    () => {
                        const panel = document.querySelector('[class*="UploadPanel"]');
                        if (!panel || !panel.offsetParent) return true;  // 面板已收
                        for (const b of panel.querySelectorAll('button')) {
                            if (b.offsetParent && (b.textContent || '').trim() === '完成' && !b.disabled) { b.click(); return true; }
                        }
                        return false;
                    }
                """)
                if panel_done:
                    break
                await _sleep(1)
            await _sleep(2)
            # 点完成后面板即时刷新；轮询网格唯一名命中（兜底短暂延迟）。
            GRID_HIT_JS = """
                (names) => [...document.querySelectorAll('[class*="PicList_PicturesShow_main-show"]')]
                    .filter(c => c.offsetParent)
                    .filter(c => { const t = c.querySelector('[class*="tip_title"]');
                                   const v = t ? (t.textContent || '').trim() : '';
                                   return names.includes(v) || names.map(x => x.replace(/\\.jpg$/i, '')).includes(v); })
                    .length
            """
            hits = 0
            for i in range(90):  # 180s；网格不实时刷新，需主动再查询
                await _sleep(2)
                hits = await sel.evaluate(GRID_HIT_JS, names)
                if hits >= n_upload:
                    break
                if i % 8 == 7:
                    # 点「全部图片」导航触发重新查询（完成点击只刷一次，后传完的
                    # 图不再出现——实测 13/20 卡 120s）
                    await sel.evaluate("""
                        () => {
                            for (const e of document.querySelectorAll('span, div')) {
                                if (!e.offsetParent || e.children.length > 0) continue;
                                if ((e.textContent || '').trim() === '全部图片') { e.click(); return; }
                            }
                        }
                    """)
                if i % 15 == 14:
                    tops = await sel.evaluate("""
                        () => [...document.querySelectorAll('[class*="PicList_PicturesShow_main-show"]')]
                            .filter(c => c.offsetParent).slice(0, 4)
                            .map(c => { const t = c.querySelector('[class*="tip_title"]');
                                        return t ? (t.textContent || '').trim().slice(0, 22) : '(无)'; })
                    """)
                    self.log(14, f'上传落库中… {hits}/{n_upload} ({(i + 1) * 2}s) 网格顶: {tops}')
            if hits < n_upload:
                await page.keyboard.press('Escape')
                raise RuntimeError(f'详情上传落库 {hits}/{n_upload}（180s 未出齐）')
            # 5) 收面板（尽力：完成或已自动关闭皆可，网格已出齐为准）
            await sel.evaluate("""
                () => {
                    const panel = document.querySelector('[class*="UploadPanel"]');
                    if (!panel || !panel.offsetParent) return;
                    for (const b of panel.querySelectorAll('button')) {
                        if (b.offsetParent && (b.textContent || '').trim() === '完成' && !b.disabled) { b.click(); return; }
                    }
                }
            """)
            await _sleep(2)
        # 6) 按唯一名勾选 checkbox 本体。详情模块顺序 = 点击顺序（实测：升序点
        #    d01..d31 → 模块 13-43 位严格同序）——必须按文件名升序逐张点击，
        #    不能按网格 DOM 序（那是上传完成序，乱序）。同名重复取首卡，
        #    非目标卡若被误选则反选。
        clicked_n = 0
        for _ in range(6):
            clicked_n = await sel.evaluate("""
                (p) => {
                    const names = p.names;
                    const base = names.map(x => x.replace(/\\.jpg$/i, ''));
                    const isTarget = t => names.includes(t) || base.includes(t);
                    const byTitle = {};
                    for (const card of document.querySelectorAll('[class*="PicList_PicturesShow_main-show"]')) {
                        if (!card.offsetParent) continue;
                        const t = (card.querySelector('[class*="tip_title"]')?.textContent || '').trim();
                        const cb = card.querySelector('input[type=checkbox]');
                        if (isTarget(t)) {
                            if (!byTitle[t]) byTitle[t] = card;   // 同名重复取首卡
                        } else if (cb && cb.checked) {
                            cb.click();  // 清误选
                        }
                    }
                    let n = 0;
                    for (const t of Object.keys(byTitle).sort()) {  // 文件名升序 = 详情顺序
                        const card = byTitle[t];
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
            """, {'names': names})
            if clicked_n >= n_upload:
                break
            await _sleep(2)
        if clicked_n != n_upload:
            await page.keyboard.press('Escape')
            raise RuntimeError(f'唯一名选中 {clicked_n}/{n_upload}（放弃防错选）')
        # 7) 底栏「确定（N）」出现且启用后确认
        confirmed = None
        for _ in range(15):
            await _sleep(1)
            t = await sel.evaluate("""
                () => {
                    for (const b of document.querySelectorAll('button')) {
                        if (!b.offsetParent || b.disabled) continue;
                        const t = (b.textContent || '').trim();
                        if (/^确定/.test(t)) { b.click(); return t; }
                    }
                    return null;
                }
            """)
            if t:
                confirmed = t
                break
        if not confirmed:
            await page.keyboard.press('Escape')
            raise RuntimeError('选择器「确定（N）」未出现或未启用')
        self.log(14, f'已确认选择 {confirmed}')
        await _sleep(1.5)
        split = await page.evaluate(LONG_SPLIT_JS)
        if split:   # 早点停，别填到提交才发现
            await self.shot('long_split_dialog')
            raise RuntimeError(f'详情有超长图（高/宽>2），平台弹出「长图分割」对话框：{split}，未提交')
        crop = await page.evaluate(IMG_CROP_JS)
        if crop:
            await self.shot('img_crop_dialog')
            raise RuntimeError(f'选完详情图后弹出图片裁剪浮层（img-crop）：{crop}，未提交（按规则不裁剪素材）')
        await _sleep(4)
        # 8) 验证：弹窗关闭 + 详情模块入图
        closed = await page.evaluate("() => !document.querySelector('[class*=\"select_image\"]')")
        n = await page.evaluate(
            "() => document.querySelectorAll('#sell-field-descRepublicOfSell img').length")
        if not closed:
            await page.keyboard.press('Escape')
            raise RuntimeError('选择器确认后未关闭')
        self.log(14, f'详情模块现 {n} 图')
        return {'uploaded': n_upload, 'picked': clicked_n, 'module_imgs': n}

    # ═════════ 属性（搜索式下拉/输入框/多选，带验证重试）═════════
    async def popup_pick(self, want: str) -> bool:
        """弹层搜索过滤后点 want。返回 True/False。
        已选中的项不再点（多选下拉再点一次就是取消选择——2026-11-07 编辑页补齐把已填好的
        「女士、通用」点掉成「请选择」，平台报适用人群/适用场景/面料必填）。"""
        page = self.page
        # 提速阶段 2：弹层出现就走（旧：固定 1.2s），上限 2.5s
        await poll(lambda: page.evaluate(POPUP_OPEN_JS), 2.5)
        await _sleep(0.2)
        # 弹层搜索框
        sbox = page.locator(
            '.sell-o-select-options input, .next-overlay-wrapper.opened .options-search input, '
            '.next-select-popup-wrap .options-search input, .next-overlay-wrapper.opened input').first
        try:
            if await sbox.count():
                await sbox.click(timeout=3000)
                await sbox.fill('')
                await sbox.type(want, delay=40)
                # 提速阶段 2：出现匹配项就走（旧：固定 1.2s），上限 1.5s；没匹配照旧走模糊
                await _sleep(0.3)
                await poll(lambda: page.evaluate(POPUP_HAS_JS, want), 1.2)
        except Exception:
            pass
        got = await page.evaluate("""
            (want) => {
                const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                    .filter(e => e.getBoundingClientRect().height > 30 && e.offsetParent !== null);
                if (!els.length) return 'no-popup';
                const e = els[els.length - 1];
                const scopes = [e.querySelector('.options-content') || e, e];
                for (const sc of scopes) {
                    const leaves = [...sc.querySelectorAll('*')].filter(k => k.children.length === 0 && k.textContent.trim());
                    const hit = leaves.find(l => l.textContent.trim() === want) ||
                                leaves.find(l => l.textContent.trim().includes(want));
                    if (hit) { const it = hit.closest('.options-item, li, [role="option"]'); if (it && (it.querySelector('.next-icon-select.selected, .next-menu-icon-selected') || /next-selected/.test(it.className || ''))) return 'ok'; hit.click(); return 'ok'; }
                }
                return 'no-match';
            }
        """, want)
        if got == 'no-match' and len(want) > 2:
            # 模糊：用前 2 字重新搜索
            try:
                if await sbox.count():
                    await sbox.click(timeout=2000)
                    await sbox.fill('')
                    await sbox.type(want[:2], delay=40)
                    await _sleep(1.2)
                    got = await page.evaluate("""
                        (want) => {
                            const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                                .filter(e => e.getBoundingClientRect().height > 30 && e.offsetParent !== null);
                            if (!els.length) return 'no-popup';
                            const e = els[els.length - 1];
                            const sc = e.querySelector('.options-content') || e;
                            const leaves = [...sc.querySelectorAll('*')].filter(k => k.children.length === 0 && k.textContent.trim());
                            const hit = leaves.find(l => l.textContent.trim().includes(want));
                            if (hit) { const it = hit.closest('.options-item, li, [role="option"]'); if (it && (it.querySelector('.next-icon-select.selected, .next-menu-icon-selected') || /next-selected/.test(it.className || ''))) return 'ok'; hit.click(); return 'ok'; }
                            return 'no-match';
                        }
                    """, want[:2])
            except Exception:
                pass
        if got == 'ok':
            await _sleep(0.8)
            return True
        # 两级（年份季节类）：先点前4字再点剩余
        if len(want) > 4:
            part1, part2 = want[:4], want[4:]
            r1 = await page.evaluate("""
                (p) => {
                    const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                        .filter(e => e.getBoundingClientRect().height > 30 && e.offsetParent !== null);
                    if (!els.length) return false;
                    const e = els[els.length - 1];
                    const leaves = [...e.querySelectorAll('*')].filter(k => k.children.length === 0 && k.textContent.trim());
                    const hit = leaves.find(l => l.textContent.trim().includes(p));
                    if (hit) { hit.click(); return true; }
                    return false;
                }
            """, part1)
            if r1:
                await _sleep(1.2)
                r2 = await page.evaluate("""
                    (p) => {
                        const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                            .filter(e => e.getBoundingClientRect().height > 30 && e.offsetParent !== null);
                        if (!els.length) return false;
                        const e = els[els.length - 1];
                        const leaves = [...e.querySelectorAll('*')].filter(k => k.children.length === 0 && k.textContent.trim());
                        const hit = leaves.find(l => l.textContent.trim().includes(p));
                        if (hit) { hit.click(); return true; }
                        return false;
                    }
                """, part2)
                if r2:
                    await _sleep(0.8)
                    return True
        return False

    async def _popup_search(self, text: str) -> None:
        """在已打开的下拉弹层搜索框里输入 text（无搜索框则什么都不做）。"""
        sbox = self.page.locator(
            '.sell-o-select-options input, .next-overlay-wrapper.opened .options-search input, '
            '.next-select-popup-wrap .options-search input, .next-overlay-wrapper.opened input').first
        try:
            if await sbox.count():
                await sbox.click(timeout=3000)
                await sbox.fill('')
                if text:
                    await sbox.type(text, delay=40)
                await _sleep(1.8)  # 品牌是远程搜索，结果回来比普通下拉慢
        except Exception:
            pass

    async def _popup_click_option(self, pattern: str, exact: bool) -> Optional[str]:
        """点弹层里文字匹配的叶子选项（跳过占位项）。exact=全等，否则正则 search。返回点中的文字。"""
        return await self.page.evaluate("""
            (p) => {
                const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                    .filter(e => e.getBoundingClientRect().height > 30 && e.offsetParent !== null);
                if (!els.length) return null;
                const e = els[els.length - 1];
                const ph = /^(请选择|请输入|暂不可选择|暂无|无可选项)$/;
                const leaves = [...e.querySelectorAll('*')].filter(k =>
                    k.children.length === 0 && k.offsetParent && k.tagName !== 'INPUT' &&
                    (k.textContent || '').trim() && !ph.test((k.textContent || '').trim()));
                const re = new RegExp(p.pattern);
                const hit = leaves.find(l => p.exact ? (l.textContent || '').trim() === p.pattern
                                                     : re.test((l.textContent || '').trim()));
                if (!hit) return null;
                hit.click();
                return (hit.textContent || '').trim().slice(0, 30);
            }
        """, {'pattern': pattern, 'exact': exact})

    async def _popup_wait_click(self, pattern: str, exact: bool,
                                wait: Optional[float] = None) -> Optional[str]:
        """远程搜索结果可能晚到：在 wait 秒（默认 BRAND_SEARCH_WAIT）内反复找匹配项，找到即点。"""
        wait = BRAND_SEARCH_WAIT if wait is None else wait
        loop = asyncio.get_event_loop()
        deadline = loop.time() + wait
        while True:
            hit = await self._popup_click_option(pattern, exact)
            if hit or loop.time() >= deadline:
                return hit
            await _sleep(0.8)

    async def _pick_brand(self) -> Tuple[Optional[str], bool]:
        """品牌下拉已打开时：先本店品牌，再按 BRAND_FALLBACKS 兜底。返回 (点中的文字, 是否兜底)。"""
        for term in ('HERLAND', '她地'):
            await self._popup_search(term)
            hit = await self._popup_wait_click(BRAND_PRIMARY_RE, exact=False)
            if hit:
                return hit, False
        for term, options in BRAND_FALLBACKS:
            await self._popup_search(term)
            for i, opt in enumerate(options):
                # 第一个选项等远程结果；同一批结果里的备选不用再等
                hit = await self._popup_wait_click(opt, exact=True,
                                                   wait=None if i == 0 else 0)
                if hit:
                    return hit, True
        return None, False

    async def fill_brand(self) -> Dict[str, Any]:
        """品牌（A.6，用户 2026-11-07）：搜 HERLAND/她地，有结果就选；没有就选「其他」，
        类目里没有「其他」就选「无品牌/无注册商标」，兜底都登记备注。
        表单无品牌行 → 不填。选完回读；都选不上 → 登记系统备注交人工（不报假成功）。"""
        page = self.page
        pos = await page.evaluate(FIND_CTRL, ['品牌'])
        if not pos:
            return {'brand': None, 'row': False}
        if re.search(BRAND_PRIMARY_RE, (pos['val'] or '').strip()):
            self.log(7, f"品牌已是 {pos['val']}")
            return {'brand': pos['val'], 'row': True}
        chosen, fallback = None, False
        try:
            await page.keyboard.press('Escape')
            await _sleep(0.3)
            await page.mouse.click(pos['x'], pos['y'])
            await _sleep(1.2)
            chosen, fallback = await self._pick_brand()
        finally:
            await page.keyboard.press('Escape')
        await _sleep(0.6)
        pos2 = await page.evaluate(FIND_CTRL, ['品牌'])
        seen = ((pos2 or {}).get('val') or '').strip()
        # 回读须与点中的选项一致（FIND_CTRL 截 20 字）
        if not chosen or seen != chosen[:20]:
            self.note('系统', '品牌', seen or '(空)', f'品牌未选上（点中={chosen!r}），需人工处理')
            self.log(7, f'品牌未选上：回读 {seen!r}')
            return {'brand': seen, 'row': True, 'error': 'not-set'}
        if fallback:
            self.note('默认规则', '品牌', seen, f'搜不到 {BRAND_PRIMARY}，按规则选「{seen}」')
        self.log(7, f'品牌={seen}（已回读）')
        return {'brand': seen, 'row': True, 'fallback': fallback}

    async def fill_attr(self, key: str, want: str):
        """填单个属性。多值（顿号分隔）= 多选下拉逐项搜选（弹层保持开着）。"""
        page = self.page
        keys = label_keys(key)
        pos = await page.evaluate(FIND_CTRL, keys)
        if not pos:
            return None  # 行不存在
        val = pos['val']
        if val == want or (want in val and '已选择' in val):
            return True   # 已正确（含多选已含目标）
        parts = [p for p in re.split(r'[、,，]', want) if p]
        try:
            await page.keyboard.press('Escape')
            await _sleep(0.3)
            await page.mouse.click(pos['x'], pos['y'])
            if pos['kind'] == 'inp':
                await _sleep(0.6)
                await page.keyboard.press('ControlOrMeta+a')
                await page.keyboard.type(want, delay=40)
                await _sleep(0.8)
                await page.keyboard.press('Enter')
                await _sleep(0.5)
                await page.keyboard.press('Escape')
            else:
                # 单值走两级兜底；多值在同一个弹层里逐项选
                if len(parts) > 1:
                    all_ok = True
                    for p_ in parts:
                        ok = await self.popup_pick(p_)
                        if not ok:
                            all_ok = False
                    await page.keyboard.press('Escape')
                    if not all_ok:
                        return False
                else:
                    ok = await self.popup_pick(want)
                    await page.keyboard.press('Escape')
                    if not ok:
                        return False
            await _sleep(0.5)
            pos2 = await page.evaluate(FIND_CTRL, keys)
            v2 = pos2['val'] if pos2 else ''
            if v2 == want or (v2 and (v2 in want or want in v2)):
                return True   # 精确或模糊匹配（如选项名比源值短）
            if '已选择' in v2 and all(p in v2 or len(v2) < 20 for p in parts[:1]):
                return True   # 多选（显示截断时信任已选状态）
            if all(p in v2 for p in parts):
                return True
            if want in v2:
                return 'multi'
            return v2
        except Exception as e:
            await page.keyboard.press('Escape')
            return f'err:{type(e).__name__}'

    async def fill_attributes(self, include_brand: bool = True) -> Dict[str, Any]:
        """属性逐项：信息表有值且页面有此行才填（匹配不上就不填，A.0 第 2 条）。
        品牌走 fill_brand 规则；吊牌价解析成数字才填（A.6）。"""
        self.log(7, f'属性 {len(self.attrs)} 个...')
        done, norow, fail = 0, 0, []
        # include_brand=False：板块化（P1）后品牌是独立板块，由 brand 板块调 fill_brand
        brand = await self.fill_brand() if include_brand else {}
        if brand.get('error'):
            fail.append('品牌(not-set)')
        elif brand.get('row'):
            done += 1
        if '材质成分' in self.attrs:
            try:
                if await self.fill_material():
                    done += 1
            except Exception as e:
                fail.append(f'材质成分(err:{type(e).__name__})')
        for key, want in self.attrs.items():
            if key in ('材质成分', '品牌'):
                continue
            if key == '吊牌价':
                num = parse_tag_price(want)
                if num is None:
                    self.log(7, f'吊牌价「{want}」解析不出数字，不填')
                    continue
                want = num
            r = await self.fill_attr(key, want)
            if key == '吊牌价' and r is True:
                # fill_attr 的模糊匹配（'109' in '1099'）对价格不够——按数值严格回读
                pos = await self.page.evaluate(FIND_CTRL, label_keys(key))
                if not pos or not same_price(pos.get('val'), want):
                    r = (pos or {}).get('val') or 'readback-empty'
            if r is True or r == 'multi':
                done += 1
            elif r is None:
                norow += 1  # 该类目表单无此行（源属性非本类目项，按约定跳过）
            else:
                fail.append(f'{key}={r}' if isinstance(r, str) and str(r).startswith('err') else f'{key}({r})')
        await self.guard_captcha()
        self.log(7, f'{done} 成功；表单无此行 {norow}' + (f'；值不匹配: {fail[:4]}' if fail else ''))
        return {'attrs_done': done, 'attrs_norow': norow, 'attrs_fail': fail}

    # ═════════ 价格/库存（SPAN 遍历 + native setter）═════════
    async def fill_price_stock(self) -> Dict[str, Any]:
        page = self.page
        self.log(8, '一口价...')
        ok = await page.evaluate("""
            (price) => {
                const spans = [...document.querySelectorAll('span,div')].filter(e =>
                    (e.textContent||'').trim() === '一口价' && e.children.length === 0 && e.offsetParent);
                for (const s of spans) {
                    let n = s.parentElement;
                    for (let i = 0; i < 5 && n; i++) {
                        const inp = n.querySelector && n.querySelector('input');
                        if (inp && inp.offsetParent && !inp.value) {
                            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                            inp.focus();
                            setter.call(inp, price);
                            inp.dispatchEvent(new Event('input', {bubbles: true}));
                            inp.dispatchEvent(new Event('change', {bubbles: true}));
                            inp.blur();
                            return true;
                        }
                        n = n.parentElement;
                    }
                }
                return false;
            }
        """, str(self.info['price']))
        self.log(8, '完成' if ok else '可能已有值')
        # 总库存 = 各 SKU 库存之和（A.6；旧版写死 100）。算不出（无 SKU/库存非整数）就不填，
        # 留给提交前必填检查拦下——不编值。
        total = sku_stock_total(self.info)
        if total is None:
            self.log(9, '总库存：信息表 SKU 库存缺失或非整数，不填（必填检查会拦）')
            return {'stock_want': None, 'stock_got': None}
        got = await page.evaluate("""
            (want) => {
                const spans = [...document.querySelectorAll('span,div')].filter(e =>
                    (e.textContent||'').trim() === '总库存' && e.children.length === 0 && e.offsetParent);
                for (const s of spans) {
                    let n = s.parentElement;
                    for (let i = 0; i < 5 && n; i++) {
                        const inp = n.querySelector && n.querySelector('input');
                        if (inp && inp.offsetParent) {
                            if (!inp.disabled && !inp.readOnly) {
                                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                                inp.focus(); setter.call(inp, want);
                                inp.dispatchEvent(new Event('input', {bubbles: true}));
                                inp.dispatchEvent(new Event('change', {bubbles: true}));
                                inp.blur();
                            }
                            return {value: inp.value, locked: !!(inp.disabled || inp.readOnly)};
                        }
                        n = n.parentElement;
                    }
                }
                return null;
            }
        """, str(total))
        await _sleep(0.5)
        if not got:
            self.log(9, f'总库存：表单无此项（SKU 合计 {total}）')
            return {'stock_want': total, 'stock_got': None}
        if str(got.get('value')).strip() != str(total):
            await self.shot('stock_total_mismatch')
            raise RuntimeError(f"总库存回读 {got.get('value')!r} ≠ SKU 合计 {total}"
                               f"{'（输入框锁定）' if got.get('locked') else ''}，未提交")
        self.log(9, f'总库存 {total}（SKU 合计，已回读）')
        return {'stock_want': total, 'stock_got': got.get('value')}

    # ═════════ 物流（v6 已验证流程）═════════
    async def _select_region(self, prov: str, city: str) -> None:
        """级联选发货地：真实鼠标悬停后点开选择框 → 点省 → 点市（叶子，点完菜单自关）。"""
        page = self.page

        async def hover_click(loc):
            await loc.scroll_into_view_if_needed()
            bx = await loc.bounding_box()
            x, y = bx['x'] + bx['width'] / 2, bx['y'] + bx['height'] / 2
            await page.mouse.move(x, y, steps=8)
            await _sleep(0.5)
            await page.mouse.click(x, y)

        if await page.evaluate(FIND_REGION_JS) is None:
            raise RuntimeError('没找到物流区的发货地选择框（单一发货地）')
        trig = page.locator(REGION_TRIGGER).first
        await hover_click(trig)
        menu = page.locator('.next-cascader-menu-wrapper')
        for _ in range(10):
            await _sleep(0.5)
            if await menu.count():
                break
        else:
            raise RuntimeError('发货地级联菜单没打开')
        p = page.locator(f".next-cascader-menu-wrapper li[title='{prov}']").first
        if not await p.count():
            p = page.locator('.next-cascader-menu-wrapper li').filter(has_text=prov).first
        await hover_click(p)
        c = page.locator(f".next-cascader-menu-wrapper li[title='{city}']").first
        for _ in range(10):
            await _sleep(0.5)
            if await c.count():
                break
        if not await c.count():
            c = page.locator('.next-cascader-menu-wrapper li').filter(has_text=city).first
        await hover_click(c)
        await _sleep(1.5)
        if await page.locator('.next-cascader-menu-wrapper:visible').count():
            await page.keyboard.press('Escape')
            await _sleep(0.5)

    async def fill_logistics(self) -> Dict[str, Any]:
        """物流：大陆及港澳台 → 单一发货地 = 设置项 self.region（A.6）→ 使用物流配送 + 包邮模板。
        发货地点完后回读选择框文字，不含设置的省市就抛（提交前拦下，不靠日志「发货地 xx」自报）。"""
        page = self.page
        self.log(10, '物流...')
        # 发货地必须设置并回读核验（用户 2026-11-07 定；否决「未设就跳过」）。
        # 控件 = 两级级联（省 li[title] → 市 li[title]，市是叶子，点了即定值关菜单）。
        # 旧实现 JS el.click() 开不开菜单、选完又点「弹层第一项」（=安徽）→ 回读一直是店铺默认
        # 「安徽 / 合肥」；2026-11-07 空表单实测真实鼠标「悬停→点」一次选中「浙江 / 湖州」。
        prov, city = self.region
        await page.evaluate('() => { const w=[...document.querySelectorAll(\'[class*="radio-wrapper"]\')].find(w=>w.textContent.includes("大陆及港澳台")&&w.offsetParent); if(w) w.scrollIntoView({block:"center"}); }')
        await _sleep(0.4)
        for opt in ('大陆及港澳台', '单一发货地'):
            r = page.locator("[class*='radio-wrapper']").filter(has_text=opt).first
            if await r.count():
                if 'checked' not in (await r.get_attribute('class') or ''):
                    await r.click()
                    await _sleep(1.2)
            else:
                self.log(10, f'发货地：没找到「{opt}」单选')
        region_seen = await read_region(page)
        for attempt in range(2):
            if region_matches(region_seen, prov, city):
                break
            try:
                await self._select_region(prov, city)
            except Exception as e:  # noqa: BLE001 —— 选不上由下面回读拦
                self.log(10, f'发货地选择异常（第 {attempt + 1} 次）{type(e).__name__}: {str(e)[:60]}')
                await page.keyboard.press('Escape')
                await _sleep(0.6)
            region_seen = await read_region(page)
        if not region_matches(region_seen, prov, city):
            await self.shot('region_mismatch')
            raise RuntimeError(f'发货地回读 {region_seen!r} ≠ 设置 {prov}/{city}，未提交')
        self.log(10, f'发货地回读 {region_seen}')

        cb = page.locator('label.next-checkbox-wrapper').filter(has_text='使用物流配送').first
        if await cb.count():
            await cb.scroll_into_view_if_needed()
            await _sleep(0.4)
            checked = await page.evaluate('() => { const w=[...document.querySelectorAll(\'label.next-checkbox-wrapper\')].find(w=>w.textContent.includes("使用物流配送")); return w ? w.className.includes("checked") : false; }')
            if not checked:
                await cb.click()
                await _sleep(1.5)
            # 刷新模板
            await page.evaluate('() => { const g=document.querySelector(".sell-extractway-checkbox"); if(g) g.scrollIntoView({block:"center"}); }')
            await _sleep(0.4)
            rf = page.locator(".next-btn-helper:has-text('刷新')").first
            if await rf.count():
                try:
                    await rf.click(timeout=4000)
                    await _sleep(2.5)
                except Exception:
                    pass
            box = await page.evaluate("""
                () => {
                    const cbw = [...document.querySelectorAll('label.next-checkbox-wrapper')].find(w =>
                        w.textContent.includes('使用物流配送') && w.offsetParent);
                    if (!cbw) return null;
                    const r = cbw.getBoundingClientRect();
                    const e = [...document.querySelectorAll('[class*="next-select-trigger"]')].filter(x => {
                        if (!x.offsetParent) return false;
                        const er = x.getBoundingClientRect();
                        return er.y > r.y - 20 && er.y < r.y + 250;
                    })[0];
                    if (!e) return null;
                    const er = e.getBoundingClientRect();
                    return {x: er.x + er.width / 2, y: er.y + er.height / 2};
                }
            """)
            if box:
                await page.mouse.click(box['x'], box['y'])
                await _sleep(1.5)
                tpl = page.locator(".next-overlay-wrapper.opened li:has-text('包邮'), .next-select-popup-wrap li:has-text('包邮')").first
                if not await tpl.count():
                    tpl = page.locator('.next-overlay-wrapper.opened li, .next-select-popup-wrap li').first
                try:
                    if await tpl.count():
                        t = (await tpl.text_content() or '').strip()
                        await tpl.click(timeout=4000)
                        await _sleep(0.8)
                        self.log(10, f'模板 {t[:14]}')
                except Exception:
                    pass
            self.log(10, '使用物流配送 完成')
        else:
            self.log(10, '物流配送复选未找到')
        return {'region_want': '/'.join(self.region), 'region_seen': region_seen}

    async def set_warehouse(self) -> None:
        page = self.page
        self.log(11, '放入仓库...')
        ok = await page.evaluate("""
            () => {
                const els = [...document.querySelectorAll('span,label,div')].filter(e =>
                    (e.textContent||'').trim() === '放入仓库' && e.children.length === 0 && e.offsetParent);
                if (!els.length) return false;
                const el = els[0];
                el.scrollIntoView({block: 'center'});
                const r = el.getBoundingClientRect();
                const radios = [...document.querySelectorAll('input[type=radio]')].filter(x => {
                    if (!x.offsetParent) return false;
                    const xr = x.getBoundingClientRect();
                    return Math.abs(xr.y - r.y) < 60 && xr.x < r.x + 40;
                });
                const target = radios.reverse().find(x => !x.checked) || radios[0];
                if (target) { target.click(); return true; }
                return false;
            }
        """)
        await _sleep(1)
        self.log(11, '完成' if ok else '未找到（可能默认仓库）')

    async def missing_required(self) -> List[str]:
        """返回仍缺的必填字段名列表（行内错误文本「必填项X不能为空」直接剥字段名）。"""
        errs = await self.page.evaluate("""
            () => {
                const out = [];
                for (const e of document.querySelectorAll('[class*="message-wrap"], [class*="error"], [class*="rich-text"]')) {
                    if (!e.offsetParent) continue;
                    const t = e.textContent;
                    let m = t.match(/必填项(.+?)不能为空/) || t.match(/(.+?)为必填项/);
                    if (m && m[1] && m[1].length < 12) out.push(m[1]);
                }
                return out;
            }
        """)
        # 去重保序
        seen, res = set(), []
        for e in errs:
            if e not in seen:
                seen.add(e)
                res.append(e)
        return res

    async def pick_first_option(self, key: str) -> str:
        """必填且信息表为空 → 打开 key 的下拉选第一个**真实**选项（A.5：跳过请选择/暂不可选择
        等占位项）。返回选中的文字，没选上返回 ''。"""
        page = self.page
        pos = await page.evaluate(FIND_CTRL, label_keys(key))
        # kind='inp' 也可能是可输入下拉（next-select-auto-complete，休闲裤「裤型/腰型」，
        # 2026-11-10 三号机木瓜）：点进输入框就弹候选；普通文本框点了不弹，下面拿不到选项返回 ''
        if not pos:
            return ''
        title = str(self.info.get('title') or '')
        try:
            await page.keyboard.press('Escape')
            await _sleep(0.3)
            await page.mouse.click(pos['x'], pos['y'])
            await _sleep(1.2)
            got = await page.evaluate("""
                (title) => {
                    const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                        .filter(e => e.getBoundingClientRect().height > 30 && e.offsetParent !== null);
                    if (!els.length) return '';
                    const e = els[els.length - 1];
                    const sc = e.querySelector('.options-content') || e;
                    const ph = /^(请选择|请输入|暂不可选择|暂无|无可选项)$/;
                    const leaves = [...sc.querySelectorAll('*')].filter(k =>
                        k.children.length === 0 && k.offsetParent && k.tagName !== 'INPUT' &&
                        (k.textContent || '').trim() && !ph.test((k.textContent || '').trim()));
                    if (!leaves.length) return '';
                    // 先找和标题对得上的（与 Python title_option 同规则），对不上才取第一个
                    const t = (title || '').replace(/\\s+/g, '');
                    const txt = k => (k.textContent || '').trim();
                    let pick = t ? leaves.find(k => txt(k).length >= 2 && t.includes(txt(k))) : null;
                    if (!pick && t) pick = leaves.find(k => { const c = txt(k).replace(/(裤|型|款|风|式)$/, '');
                                                            return c.length >= 2 && t.includes(c); });
                    const hit = !!pick;
                    pick = pick || leaves[0];
                    pick.click();
                    return (hit ? 'T:' : 'F:') + txt(pick).slice(0, 30);
                }
            """, title)
            await page.keyboard.press('Escape')
            await _sleep(0.5)
            if not got:
                return ''
            self.last_pick_by_title = got.startswith('T:')
            return got[2:]
        except Exception:
            await page.keyboard.press('Escape')
            return ''

    async def fill_material(self) -> bool:
        """材质成分复合控件：添加行→选材质(精确优先)→填含量。"""
        page = self.page
        raw = self.attrs.get('材质成分', '')
        pairs = []
        for part in re.split(r'[、,，]', raw):
            m = re.match(r'(.+?)\s+(\d+(?:\.\d+)?)%?$', part.strip())
            if m:
                pairs.append((m.group(1), m.group(2)))
            elif part.strip():
                pairs.append((part.strip(), None))
        if not pairs:
            return False
        self.log(7, f'材质成分 {len(pairs)} 种...')

        async def widget_state():
            return await page.evaluate("""
                () => {
                    const norm = t => (t||'').replace(/[*\\s]/g, '').replace(/重要$/, '');
                    // 双结构：wrapper-wrap（AI 流程）+ sell-catProp-item（catId 直连表单）
                    const wraps = [...document.querySelectorAll('.sell-component-info-wrapper-wrap, .sell-catProp-item')]
                        .filter(w => w.offsetParent && !w.querySelector('.sell-component-info-wrapper-wrap'));
                    for (const w of wraps) {
                        const labEl = w.querySelector('[class*="label-container"], label.label, label');
                        if (!labEl || norm(labEl.textContent) !== '材质成分') continue;
                        w.scrollIntoView({block: 'center'});
                        const sels = [...w.querySelectorAll('[class*="next-select-trigger"]')];
                        const empty = sels.filter(s => s.textContent.includes('请选择材质'));
                        const btn = w.querySelector('button');
                        const pctInps = [...w.querySelectorAll('input')].filter(i => (i.placeholder||'').includes('含量') && !i.value);
                        return {
                            emptySel: empty.length ? (() => { const r = empty[empty.length-1].getBoundingClientRect(); return {x: r.x+r.width/2, y: r.y+r.height/2}; })() : null,
                            addBtn: btn ? (() => { const r = btn.getBoundingClientRect(); return {x: r.x+r.width/2, y: r.y+r.height/2}; })() : null,
                            pctEmpty: pctInps.length ? (() => { const r = pctInps[0].getBoundingClientRect(); return {x: r.x+r.width/2, y: r.y+r.height/2}; })() : null
                        };
                    }
                    return null;
                }
            """)

        for name, pct in pairs[:7]:
            st = await widget_state()
            if not st:
                break
            # 选材
            if not st['emptySel']:
                if st['addBtn']:
                    await page.mouse.click(st['addBtn']['x'], st['addBtn']['y'])
                    await _sleep(1)
                    st = await widget_state()
            if st and st['emptySel']:
                await page.mouse.click(st['emptySel']['x'], st['emptySel']['y'])
                await _sleep(1.3)
                sbox = page.locator('.sell-o-select-options input, .next-select-popup-wrap .options-search input, .next-overlay-wrapper.opened input').first
                try:
                    if await sbox.count():
                        await sbox.click(timeout=3000)
                        await sbox.fill('')
                        await sbox.type(name, delay=40)
                        await _sleep(1.2)
                except Exception:
                    pass
                got = await page.evaluate("""
                    (want) => {
                        const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                            .filter(e => e.getBoundingClientRect().height > 30);
                        if (!els.length) return false;
                        const e = els[els.length - 1];
                        const leaves = [...e.querySelectorAll('*')].filter(k => k.children.length === 0 && k.textContent.trim());
                        // 精确优先（棉 ≠ 木棉），再包含
                        const hit = leaves.find(l => l.textContent.trim() === want) ||
                                    leaves.find(l => l.textContent.trim().includes(want));
                        if (hit) { hit.click(); return true; }
                        return false;
                    }
                """, name)
                self.log(7, f'  {name[:10]} 选材: {got}')
                await _sleep(1.2)
            # 填含量
            st2 = await widget_state()
            if pct and st2 and st2['pctEmpty']:
                await page.mouse.click(st2['pctEmpty']['x'], st2['pctEmpty']['y'])
                await _sleep(0.4)
                await page.keyboard.type(pct, delay=40)
                await page.keyboard.press('Tab')
                await _sleep(0.5)
                self.log(7, f'  含量 {pct}')
        return True

    async def clear_other_values(self) -> None:
        """清除所有值为【其他/其它】的控件；风格类字段改填「复古」。"""
        page = self.page
        while True:
            target = await page.evaluate("""
                () => {
                    const norm = t => (t||'').replace(/[*\\s]/g, '').replace(/重要$/, '');
                    const wraps = [...document.querySelectorAll('.sell-component-info-wrapper-wrap')].filter(w =>
                        w.offsetParent && !w.querySelector('.sell-component-info-wrapper-wrap'));
                    for (const w of wraps) {
                        const labEl = w.querySelector('[class*="label-container"]');
                        const label = labEl ? norm(labEl.textContent) : '';
                        const inp = w.querySelector('input[placeholder]');
                        if (inp && /^(其他|其它)/.test((inp.value||'').trim())) {
                            inp.scrollIntoView({block: 'center'});
                            const r = inp.getBoundingClientRect();
                            return {label, kind: 'inp', x: r.x + r.width/2, y: r.y + r.height/2};
                        }
                        const sel = w.querySelector('[class*="next-select-trigger"]');
                        if (sel && /其他|其它/.test(sel.textContent)) {
                            sel.scrollIntoView({block: 'center'});
                            const r = sel.getBoundingClientRect();
                            return {label, kind: 'sel', x: r.x + r.width/2, y: r.y + r.height/2};
                        }
                    }
                    return null;
                }
            """)
            if not target:
                break
            self.log(12, f"  清理 {target['label']}={target['kind']}")
            if target['kind'] == 'inp':
                await page.mouse.click(target['x'], target['y'])
                await _sleep(0.4)
                await page.keyboard.press('ControlOrMeta+a')
                await page.keyboard.press('Backspace')
                if '风格' in target['label']:
                    await page.keyboard.type('复古', delay=40)
                    self.note('默认规则', target['label'], '复古', '平台禁止「其他」，风格改填复古')
                await page.keyboard.press('Tab')
            else:
                # 下拉的其他标签删除（找 tag 关闭按钮）
                await page.evaluate("""
                    (label) => {
                        const norm = t => (t||'').replace(/[*\\s]/g, '').replace(/重要$/, '');
                        const wraps = [...document.querySelectorAll('.sell-component-info-wrapper-wrap')].filter(w =>
                            w.offsetParent && !w.querySelector('.sell-component-info-wrapper-wrap'));
                        for (const w of wraps) {
                            const labEl = w.querySelector('[class*="label-container"]');
                            if (!labEl || norm(labEl.textContent) !== label) continue;
                            const sel = w.querySelector('[class*="next-select-trigger"]');
                            if (!sel) continue;
                            const tags = [...sel.querySelectorAll('[class*="tag"]')].filter(t => /其他|其它/.test(t.textContent));
                            if (tags.length) {
                                const close = tags[0].querySelector('[class*="close"],[class*="delete"],i') || tags[0];
                                close.click();
                            }
                        }
                    }
                """, target['label'])
            await _sleep(0.8)

    def resolve_key(self, raw_label: str) -> str:
        """页面/错误面板标签 → 源 attrs 键名。返回的键必须指向同一行（fill_attr / pick_first_option
        按 label_keys(键) 找行）：先精确，再别名表；都不中就用页面标签本身（信息表视为空 →
        选第一个真实选项并备注）。
        2026-11-09：旧版最后还按子串匹配 attrs 键，「面料工艺」被认成「面料」（还有 款式细节→款式、
        腰型设计→腰型 等）——平台报面料工艺必填时，补填去改已填好的面料行、回读「已正确」，
        面料工艺一直空，石矶/万人迷提交被退回后补不上。"""
        raw = raw_label.replace('重要', '').replace('*', '').strip()
        if raw in self.attrs:
            return raw
        for src_key, names in FIELD_ALIASES.items():
            if raw in names or raw == src_key:
                return src_key
        return raw

    async def fix_required_fields(self, fields: List[str]) -> None:
        """按规则补填平台报「必填」的字段：信息表有值先填信息表值；填不上或信息表为空 →
        选第一个真实选项并登记「默认规则」备注（A.5）。新品预检补齐与编辑页保存失败共用。"""
        for raw in fields:
            if raw == '材质成分':
                await self.fill_material()
                await _sleep(0.5)
                continue
            if raw == '品牌':
                await self.fill_brand()
                continue
            key = self.resolve_key(raw)
            want = self.attrs.get(key)
            r = None
            if want:
                r = await self.fill_attr(key, want)
            if r is not True and r != 'multi':
                self.last_pick_by_title = False
                picked = await self.pick_first_option(key)
                if picked:
                    how = '按标题关键词选' if self.last_pick_by_title else '选第一个真实选项'
                    why = (f'信息表值「{want}」页面无此选项，{how}' if want
                           else f'必填但信息表为空，{how}')
                    self.note('默认规则', key, picked, why)
            await _sleep(0.3)

    async def auto_fix_missing(self) -> List[str]:
        """预检补齐（只处理页面报「必填」的项）：信息表有值先填信息表值；信息表为空或页面
        没有这个值 → 选第一个真实选项并登记「默认规则」备注（A.5）。默认值表已取消。
        返回仍缺字段。"""
        page = self.page
        for _ in range(3):
            miss = await self.missing_required()
            if not miss:
                return []
            self.log(12, f'补齐缺失: {miss}')
            await self.fix_required_fields(miss)
            await page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
            await _sleep(1.5)
        return await self.missing_required()

    async def submit(self) -> str:
        """预检→提交→读服务端错误→补齐重试×3；「不能包括其他」清理。返回 item_id。"""
        page = self.page
        last_errs: List[str] = []
        for attempt in range(3):
            self.log(12, f'预检/补齐（第 {attempt + 1} 轮）...')
            await page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
            await _sleep(2)
            miss = await self.auto_fix_missing()
            if miss:
                await self.shot(f'precheck_fail_{attempt}')
                raise RuntimeError(f'预检缺(补齐失败): {miss[:5]}')
            await self.shot('ready')

            if self.dry:
                self.log(12, '[dry] 不提交，停在预检通过')
                return ''

            self.log(12, '提交...')
            # 2026-11-10 风筝：详情有超长图（高/宽>2）时平台弹「长图分割」，盖住提交按钮 30s 点不上
            blocker = await page.evaluate(LONG_SPLIT_JS)
            if blocker:
                await self.shot('long_split_dialog')
                raise RuntimeError(f'详情有超长图（高/宽>2），平台弹出「长图分割」对话框：{blocker}，未提交')
            crop = await page.evaluate(IMG_CROP_JS)
            if crop:
                await self.shot('img_crop_dialog')
                raise RuntimeError(f'提交前有图片裁剪浮层（img-crop）挡着提交按钮：{crop}，未提交（按规则不裁剪素材）')
            btn = page.locator("button:has-text('提交宝贝信息')").first
            await btn.scroll_into_view_if_needed()
            await _sleep(0.5)
            first_click = not self.submit_clicked
            if not self.submit_clicked and self.before_submit_click is not None:
                self.before_submit_click()  # 台账「提交中」先落盘再点（进程在点击后被杀也能识别）
            self.submit_clicked = True
            try:
                await btn.click()
            except Exception as e:  # noqa: BLE001
                # Playwright 只有走到「performing click action」才真点了；之前超时 = 被遮挡/不可点，
                # 根本没点上（风筝：长图分割层拦了 30s，却被记成「结果不明」）。没点上就不算提交过。
                if first_click and 'performing click action' not in str(e):
                    self.submit_clicked = False
                    await self.shot('submit_blocked')
                    by = ''
                    try:
                        by = await page.evaluate(IMG_CROP_JS) or ''
                    except Exception:  # noqa: BLE001 —— 诊断信息拿不到不掩盖原错误
                        pass
                    m = re.search(r'<div class="([^"]+)">…</div> from .{0,80}?intercepts pointer events', str(e))
                    who = by or (m.group(1) if m else '')
                    raise RuntimeError(f'提交按钮被遮挡、没点上（未提交）：{str(e).splitlines()[0][:80]}'
                                       + (f'；挡住的是 {who}' if who else '')) from e
                raise

            resubmits = 0
            for i in range(90):
                await _sleep(1)
                url = page.url
                # 成功页导航会销毁执行上下文（evaluate/inner_text 抛 destroyed）——
                # 不是失败：下一轮 page.url 即含 primaryId（2026-11-06 批1实测 6 品
                # 假错，仓库核实均已入库）
                if 'success' in url or 'primaryId=' in url:
                    m = re.search(r'primaryId=(\d+)', url)
                    pid = m.group(1) if m else ''
                    self.log(13, f'发布成功 ({i + 1}s) ID={pid}')
                    await self.shot('success')
                    if not pid:
                        raise SubmitOutcomeUnknown(f'成功页无 primaryId（{url[:80]}）：宝贝可能已入仓库，需对账')
                    await self.guard_captcha()
                    return pid
                try:
                    blocked = await page.evaluate("""
                    () => { const d = [...document.querySelectorAll('.next-dialog')]
                        .find(e => (e.textContent || '').includes('违规提醒') &&
                                   e.getBoundingClientRect().height > 60);
                        if (!d) return false;
                        const x = d.querySelector('.next-dialog-close, [class*="close"]');
                        if (x) x.click();
                        return true; }
                """)
                    if blocked and resubmits < 2:
                        resubmits += 1
                        self.log(12, f'违规提醒弹窗已关，第 {resubmits} 次重点')
                        await _sleep(1.5)
                        try:
                            b2 = page.locator("button:has-text('提交宝贝信息')").first
                            await b2.scroll_into_view_if_needed()
                            await b2.click()
                        except Exception:
                            pass
                    if await page.evaluate(CAPTCHA_JS):
                        raise AttentionRequired('captcha', '提交后出现验证码：请在浏览器窗口人工完成后继续任务')
                    body = await page.inner_text('body')
                    if '不能为空' in body:
                        # 服务端校验错误此刻才可见 → 下一轮 auto_fix 读错误补齐后重试
                        last_errs = [l.strip() for l in body.split('\n') if '不能为空' in l][:4]
                        self.log(12, f'校验失败: {last_errs} → 补齐重试')
                        await self.shot(f'fail_{attempt}')
                        await _sleep(2)
                        break
                    if '不能包括' in body:
                        # 属性值含【其他】被禁（类目规则）→ 清除所有其他值，风格类改复古
                        self.log(12, '属性值不能包括其他 → 清理重试')
                        await self.clear_other_values()
                        last_errs = ['属性值不能包括其他']
                        await _sleep(2)
                        break
                    if i % 10 == 9:
                        self.log(13, f'[{i + 1}s]')
                except Exception as e:
                    # 成功页导航销毁上下文（destroyed）→ 轮询继续，下一轮 url 判定；
                    # 其余异常：人工介入原样上抛（调用方凭 submit_clicked 记 unknown），
                    # 其他一律按「结果不明」处理
                    if isinstance(e, AttentionRequired):
                        raise
                    if 'destroyed' not in str(e).lower():
                        raise SubmitOutcomeUnknown(
                            f'提交后轮询异常 {type(e).__name__}: {str(e)[:100]}：宝贝可能已入仓库，需对账') from e
            else:
                try:
                    await self.shot('timeout')
                except Exception:
                    pass
                raise SubmitOutcomeUnknown('提交后 90s 无结果：宝贝可能已入仓库，需对账')
        raise RuntimeError(f'校验失败(3轮): {last_errs}')


# ── SKU 补齐（scripts/sku_edit_v3.py 打字路线 + v4 C 抽屉路线，合并一类） ─────

# 列定位：按表头列名找 td（数量/商家编码），不按输入框序号猜——云朵T 表多
# 「SKU分类」列（占位「规格」）致编码打进规格框死循环 960 轮（2026-11-06 实锤）
ROWS_JS = """
    () => {
        const t = document.querySelector('.sell-sku-table-wrap-new, [class*="sku-table"]');
        if (!t) return [];
        const trs = [...t.querySelectorAll('tr')].filter(tr => tr.offsetParent && tr.querySelectorAll('input').length > 3);
        const heads = (() => {
            const hr = t.querySelector('thead tr') ||
                [...t.querySelectorAll('[class*="head"], [class*="header"]')].find(e => e.children && e.children.length > 5);
            return hr ? [...hr.children].map(c => (c.title || c.innerText || '').trim().split('\\n')[0]) : [];
        })();
        const tdOf = (tr, name) => {
            const i = heads.findIndex(h => h.includes(name));
            return i >= 0 ? tr.querySelectorAll('td')[i] : null;
        };
        // 价格列：表头含「价格」且不是划线价/吊牌价/参考价（A.6 新增，待真页确认表头）
        const pi = heads.findIndex(h => /价格/.test(h) && !/划线|吊牌|参考|会员/.test(h));
        return trs.map(tr => {
            const cells = [...tr.querySelectorAll('td')].map(td => td.innerText.trim().replace(/\\s+/g,''));
            const q = tdOf(tr, '数量'), cd = tdOf(tr, '商家编码');
            const pr = pi >= 0 ? tr.querySelectorAll('td')[pi] : null;
            const qi = q ? q.querySelector('input') : null;
            const ci = cd ? cd.querySelector('input') : null;
            const pin = pr ? pr.querySelector('input') : null;
            return {c: cells[1]||'', s: cells[2]||'',
                    qty: qi ? qi.value : '?', code: ci ? ci.value : '?',
                    price: pin ? pin.value : '?'};
        });
    }
"""
FOCUS_JS = """
    (p) => {
        const t = document.querySelector('.sell-sku-table-wrap-new, [class*="sku-table"]');
        if (!t) return false;
        const trs = [...t.querySelectorAll('tr')].filter(tr => tr.offsetParent && tr.querySelectorAll('input').length > 3);
        const heads = (() => {
            const hr = t.querySelector('thead tr') ||
                [...t.querySelectorAll('[class*="head"], [class*="header"]')].find(e => e.children && e.children.length > 5);
            return hr ? [...hr.children].map(c => (c.title || c.innerText || '').trim().split('\\n')[0]) : [];
        })();
        const i = p.field === 3
            ? heads.findIndex(h => /价格/.test(h) && !/划线|吊牌|参考|会员/.test(h))
            : heads.findIndex(h => h.includes(p.field === 1 ? '数量' : '商家编码'));
        if (i < 0) return false;
        for (const tr of trs) {
            const cells = [...tr.querySelectorAll('td')].map(td => td.innerText.trim().replace(/\\s+/g,''));
            if ((cells[1]||'') !== p.color || (cells[2]||'') !== p.size) continue;
            const td = tr.querySelectorAll('td')[i];
            const inp = td && td.querySelector('input');
            if (inp) { inp.scrollIntoView({block: 'center'}); inp.focus(); inp.select(); return true; }
        }
        return false;
    }
"""
# 当前焦点输入框所在列的表头（打字前核对：FOCUS_JS 之后焦点可能没真正落到目标格——
# 2026-11-08 实测 3M棉裤 商家编码被打进「裤长」自动补全框、商家编码格是空的，旧回读
# 不按行核对编码所以当时判通过）
ACTIVE_COL_JS = """
    () => {
        const a = document.activeElement;
        const td = a && a.closest ? a.closest('td') : null;
        if (!td) return null;
        // 与 FOCUS_JS 用同一个表格元素（td.closest 会停在内层不含表头的 *sku-table* 节点）
        const t = document.querySelector('.sell-sku-table-wrap-new, [class*="sku-table"]');
        if (!t || !t.contains(td)) return null;
        const hr = t.querySelector('thead tr') ||
            [...t.querySelectorAll('[class*="head"], [class*="header"]')].find(e => e.children && e.children.length > 5);
        const heads = hr ? [...hr.children].map(c => (c.title || c.innerText || '').trim().split('\\n')[0]) : [];
        const i = [...td.parentElement.children].indexOf(td);
        return heads[i] || null;
    }
"""
# SKU 大表是虚拟滚动：行挂在独立滚动容器（实测 div.ver-scroll-wrap，overflow-y:auto，
# 一屏约 10 行）里，只渲染容器视口附近的行。滚页面不动它——2026-11-07 AKOYA 56 行实测
# 滚页面只读到 17 行、滚容器 56/56。op: top=回顶 | next=下翻 0.8 屏 | get | set(arg)。
# 无内部滚动（小表全量渲染）返回 {inner:false}，调用方退回页面滚动。
TABLE_SCROLL_JS = """
    ([op, arg]) => {
        const t = document.querySelector('.sell-sku-table-wrap-new, [class*="sku-table"]');
        const tr = t && [...t.querySelectorAll('tr')].find(x => x.querySelectorAll('input').length > 3);
        let e = tr, box = null;
        while (e && e !== document.documentElement) {
            if (/(auto|scroll)/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight + 5) { box = e; break; }
            e = e.parentElement;
        }
        if (!box) return {inner: false};
        const before = box.scrollTop;
        if (op === 'top') box.scrollTop = 0;
        else if (op === 'next') box.scrollTop = before + Math.max(40, Math.floor(box.clientHeight * 0.8));
        else if (op === 'set') box.scrollTop = arg;
        return {inner: true, moved: box.scrollTop !== before, top: box.scrollTop,
                sh: box.scrollHeight, ch: box.clientHeight};
    }
"""

# 原子加行：找 prop 输入行右侧的 icon-add 并 JS click（一次 evaluate 完成）
ADD_ROW_JS = """
    (ph) => {
        const inps = [...document.querySelectorAll('input')].filter(i =>
            i.offsetParent && i.placeholder && i.placeholder.includes(ph));
        if (!inps.length) return 'no-rows';
        const last = inps[inps.length-1];
        last.scrollIntoView({block: 'center'});
        const lr = last.getBoundingClientRect();
        for (const ic of document.querySelectorAll('i[class*="icon-add"]')) {
            if (!ic.offsetParent) continue;
            const b = ic.closest('button');
            if (!b || !b.offsetParent) continue;
            const br = b.getBoundingClientRect();
            const bx = br.x + br.width/2, by = br.y + br.height/2;
            if (bx > lr.x + lr.width - 30 && bx < lr.x + lr.width + 250 && Math.abs(by - lr.y - lr.height/2) < 45) {
                b.click();
                return 'ok';
            }
        }
        return 'no-add';
    }
"""
EMPTY_ROW_JS = """
    (ph) => {
        const inps = [...document.querySelectorAll('input')].filter(i =>
            i.offsetParent && i.placeholder && i.placeholder.includes(ph) && !i.value);
        if (!inps.length) return null;
        inps[0].scrollIntoView({block: 'center'});
        const r = inps[0].getBoundingClientRect();
        return {x: r.x + r.width/2, y: r.y + r.height/2};
    }
"""
DRAWER_JS = """
    () => {
        const d = document.querySelector('.sku-decouple-drawer, [class*="decouple-drawer"]');
        if (!d || !d.offsetParent && d.getBoundingClientRect().height < 100) return null;
        return true;
    }
"""


class SkuFiller:
    """SKU 补齐：variant='C'（套装/短裤类目）走创建规格抽屉，否则行内打字（A/B）。

    全表验证（verify_all 源数据逐行比对）未过不提交（doc §安全红线）。
    """

    def __init__(self, page, folder: Path, item_id: str, task_dir: Path,
                 log: Callable[[str], None], variant: str = 'AB', dry: bool = False):
        self.page = page
        self.folder = folder
        self.item_id = item_id
        self.info = json.loads((folder / '商品信息.json').read_text(encoding='utf-8'))
        self.rows = parse_skus(self.info)
        prices = parse_sku_prices(self.info)
        # (色, 码) → (库存, 编码, 价格)；价格逐行填写和核验（A.6），信息表无价格的行为 ''
        # 键去掉空白：页面读格子时 replace(/\s+/g,'')，信息表颜色带空格（孝利pro「蓝色 V领」）
        # 就整表对不上——2026-11-08 实测 miss=48 + extra=48。打字仍用 want_colors 原名。
        self.data = {sku_key(c, s): (st, cd, prices.get((c, s), '')) for c, s, st, cd in self.rows}
        # 保存时平台报「X为必填项」→ 用它补填后重提（调用方传 RealPublisher.fix_required_fields）
        self.fix_required = None
        self.notes: List[Dict[str, str]] = []
        self.want_colors = list(dict.fromkeys(r[0] for r in self.rows))
        self.want_sizes = list(dict.fromkeys(r[1] for r in self.rows))
        self.variant = variant
        self.dry = dry
        self.shot_d = task_dir / 'shots' / folder.name[:24]
        self.shot_d.mkdir(parents=True, exist_ok=True)
        self._log = log
        self.last_table_diff: Dict[str, Any] = {'ok': 0, 'bad': [], 'miss': [], 'extra': []}
        self.timings: List[Dict[str, Any]] = []   # 分步计时（instrument_timings 写入）
        self.sku_images_error: Optional[str] = None  # run() 里颜色图失败的原因（如实上报，不再吞掉）

    def log(self, step: int, msg: str) -> None:
        self._log(f'[sku{step}] {msg}')

    async def shot(self, name: str) -> None:
        await self.page.screenshot(path=str(self.shot_d / f'{name}.png'))

    async def guard_captcha(self) -> None:
        hit = await self.page.evaluate(CAPTCHA_JS)
        if hit:
            raise AttentionRequired('captcha', f'SKU 编辑页出现验证码/风控元素（{hit}）：请人工处理后继续任务')

    async def vals(self, ph: str) -> List[str]:
        return await self.page.evaluate("""
            (frag) => [...document.querySelectorAll('input')].filter(i =>
                i.offsetParent && i.placeholder && i.placeholder.includes(frag)).map(i => i.value)
        """, ph)

    async def wait_stable(self, ph: str, rounds: int = 8) -> Optional[List[str]]:
        prev: Optional[List[str]] = None
        for _ in range(rounds):
            await _sleep(0.6)
            cur = await self.vals(ph)
            if cur == prev:
                return cur
            prev = cur
        return prev

    async def verify_saved(self, stock_mode: Optional[str] = None) -> Dict[str, Any]:
        """提交后回读验证（codex P0 防幻影）：重开编辑页读实际保存态，逐项判定。

        2026-11-07 P0 收紧：色/码集合**完全相等**（旧：包含）；SKU 表逐行比对库存/编码
        且不许多余行（旧：只数行数 ≥）；传入 stock_mode 时核对库存扣减方式选中值。
        返回 checks={项: bool}，调用方按项回写模块状态，不再用一个 ok 覆盖全部。"""
        page = self.page
        await self.open_edit()
        colors = [c for c in (await self.vals('主色')) or [] if c]
        sizes = [s for s in (await self.vals('请选择尺码')) or [] if s]
        r = await page.evaluate("""() => {
            const t = document.querySelector('.sell-sku-table-wrap-new, [class*="sku-table"]');
            const trs = t ? [...t.querySelectorAll('tr')].filter(tr =>
                tr.offsetParent && tr.querySelectorAll('input').length > 3) : [];
            const detail = [...document.querySelectorAll('#sell-field-descRepublicOfSell img')]
                .filter(i => !/\.svg/i.test(i.src)).length;
            // 宝贝长图：卡片作用域（label=宝贝长图 的 wrapper 内有 img 才算——
            // 旧版爬 6 层祖先会误中相邻 3:4/1:1 卡的图 → 3M棉裤假 done 实锤）
            let longimg = false;
            for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap, .sell-catProp-item')) {
                if (!w.offsetParent) continue;
                const lab = w.querySelector('[class*="label-container"], label.label, label');
                const t = lab ? (lab.textContent || '').replace(/[*\s]/g, '') : '';
                if (t !== '宝贝长图') continue;
                longimg = !!w.querySelector('img');
                break;
            }
            // 颜色图槽（仅记录，选择器未在真实页面核实前不参与判定）
            const entries = [...document.querySelectorAll('.sell-color-option-image-entry')].filter(e => e.offsetParent);
            return {rows: trs.length, detail, longimg,
                    sku_img_entries: entries.length,
                    sku_img_filled: entries.filter(e => e.querySelector('img')).length};
        }""")
        await self.verify_all()
        d = self.last_table_diff
        # 行数按逐屏读到的不同色码行计（DOM 里 tr 个数在虚拟滚动大表下只有一屏，
        # 大表即使全对也永远不等——2026-11-07 实测）；r['rows'] 只作挂载行参考
        rows_seen = d['ok'] + len(d['bad']) + len(d['extra'])
        # 详情图数量门槛：≥本地采集数（2026-11-06 用户实查抓漏——平台自动填充的
        # 主图会把 >0 检查凑数假通过，真详情一张没传也「过」）
        have_detail = len(list((self.folder / '详情图').glob('*.jpg'))) \
            if (self.folder / '详情图').is_dir() else 0
        expect_detail, _ = expected_image_count(self.info, 'detail', have_detail)  # 采集记录优先
        if (self.folder / '详情图').is_dir():   # 超长图按规则跳过（2026-11-10），不计入应有张数
            n_tall = sum(1 for p in sorted((self.folder / '详情图').glob('*.jpg'))[:100] if detail_too_tall(p))
            expect_detail = max(expect_detail - n_tall, 0)
        rows_ok = (rows_seen == len(self.data) and not d['bad'] and not d['miss'] and not d['extra'])
        # 套装（C 变体）规格在抽屉里建，页面上没有 A/B 的「主色 / 请选择尺码」输入框，读出来恒为空
        # （2026-11-10 羊毛灯芯绒：行 12/12 全对却报 colors,sizes ❌）。C 变体改由逐行比对判定：
        # 每个（色,码）都在、没有多余行 ⇔ 色、码集合与信息表一致。
        from_rows = self.variant == 'C' and not colors and not sizes
        checks = {
            'colors': rows_ok if from_rows else set(colors) == set(self.want_colors),
            'sizes': rows_ok if from_rows else set(sizes) == set(self.want_sizes),
            'rows': rows_ok,
            'detail': r['detail'] >= (expect_detail or 1),
            'long_img': bool(r['longimg']),
        }
        # 主图视频（2026-11-10）：源表有视频 → 保存后块里必须至少 1 个
        from task_runner.executors import taobao_video as tv
        v_state = None
        if tv.video_status(self.folder, self.info)[0] == 'ok':
            v_state = await tv.block_state(page)
            checks['video'] = bool(v_state and v_state['filled'] >= 1)
        sm = None
        if stock_mode:
            sm = await read_stock_mode(page)
            checks['stock_mode'] = bool(sm) and stock_mode in str(sm.get('value') or '')
        ok = all(checks.values())
        out = {'ok': ok, 'checks': checks, 'colors': colors, 'sizes': sizes, 'rows': rows_seen,
               'colors_sizes_from': 'rows' if from_rows else 'inputs',
               'rows_mounted': r['rows'], 'want_rows': len(self.data), 'rows_bad': d['bad'][:5], 'rows_miss': d['miss'][:5],
               'rows_extra': d['extra'][:5], 'detail_imgs': r['detail'],
               'detail_expect': expect_detail, 'long_img': r['longimg'],
               'stock_mode': (sm or {}).get('value') if stock_mode else None,
               'sku_img_entries': r['sku_img_entries'], 'sku_img_filled': r['sku_img_filled'],
               'video_filled': (v_state or {}).get('filled')}
        failed = [k for k, v in checks.items() if not v]
        self.log(7, f"回读验证 {'✅' if ok else '❌ ' + ','.join(failed)}: 色{len(colors)} 码{len(sizes)} "
                    f"行{rows_seen}/{len(self.data)}(错{len(d['bad'])} 缺{len(d['miss'])} 多{len(d['extra'])}) "
                    f"详情{r['detail']}/{expect_detail}图 长图{'有' if r['longimg'] else '无'}"
                    + (f" 扣减={out['stock_mode']}" if stock_mode else '')
                    + (f" 视频{v_state['filled'] if v_state else '?'}个" if 'video' in checks else ''))
        return out

    async def open_edit(self) -> None:
        page = self.page
        self.log(1, f'编辑页 {self.item_id}...')
        await page.goto(EDIT_URL.format(item_id=self.item_id), wait_until='domcontentloaded', timeout=30000)
        # 提速阶段 1（2026-11-08）：旧版固定等 10s。改为等销售属性区 / SKU 表出现（每 0.3s 看一次），
        # 出现后再稳 2s 让控件水合；最多 20s，超时照旧往下走（与旧行为一致）。跳登录页立即人工介入。
        t_ready = None
        for _ in range(67):
            await _sleep(0.3)
            if 'login' in (page.url or ''):
                break
            if await page.evaluate("""() => !!document.querySelector('.sell-component-sale-props, .sell-sku-table-wrap-new')"""):
                t_ready = True
                break
        await _sleep(2.0 if t_ready else 0)
        await guard_page(page)  # 登录过期/风控 → 人工介入（旧实现只查验证码）
        await page.evaluate('document.querySelectorAll(\'[class*="PendantWrapper"]\').forEach(el => el.remove())')
        await page.evaluate("""
            () => {
                const b = [...document.querySelectorAll('button')].find(x => x.offsetParent && /我知道了/.test(x.textContent));
                if (b) b.click();
            }
        """)
        await page.keyboard.press('Escape')
        await _sleep(0.5)
        await page.evaluate("() => document.querySelectorAll('.next-overlay-backdrop, .next-overlay-wrapper.opened').forEach(e => e.remove())")
        await self.guard_captcha()
        self.log(1, f"色{await self.vals('主色')} 码{await self.vals('请选择尺码')}")

    # ── A/B：行内打字 ──────────────────────────────────────────────────────
    async def type_props(self, ph_label: str, ph_frag: str, want: List[str]) -> bool:
        """通用打字填属性行（颜色/尺码共用）。"""
        page = self.page
        for v in want:
            # 已存在则跳
            cur = await self.vals(ph_frag)
            if v in cur:
                continue
            # 找空行；没有则原子加行
            pos = await page.evaluate(EMPTY_ROW_JS, ph_frag)
            if not pos:
                r = await page.evaluate(ADD_ROW_JS, ph_frag)
                if r != 'ok':
                    self.log(2, f'{v}: 加行 {r}')
                    return False
                # 提速阶段 2：新行出现就走，最多等 5s（旧：固定 1.5s 没出现就判失败——斜裁海盐 XL、
                # 搭子都栽在这，重跑就好，说明只是渲染慢）
                await _sleep(0.3)
                pos = await poll(lambda: page.evaluate(EMPTY_ROW_JS, ph_frag), 5.0, 0.3)
                if not pos:
                    self.log(2, f'{v}: 新行未现')
                    return False
            await page.mouse.click(pos['x'], pos['y'])
            await _sleep(0.4)
            await page.keyboard.type(v, delay=40)
            await _sleep(0.5)
            await page.keyboard.press('Tab')
            st = await self.wait_stable(ph_frag)
            self.log(2, f'{ph_label} {v} → {st}')
        final = await self.wait_stable(ph_frag)
        return all(v in (final or []) for v in want)

    # ── 新版 SKU 表参数列（厚薄/是否加绒/裙长/图案等，类目相关；2026-11-06 攻坚） ──
    # 用户规则（2026-11-06）：源信息表有值用源值；无值选「其他」；无其他选下拉
    # 第一项；全部日志备注。源 SKU 数据只有 规格/价/库存/编码——参数列一律无源值。
    BASIC_SKU_COLS = {'', 'SKU搜索主图', '颜色分类', '尺码', '价格', '数量', 'SKU分类',
                      '普惠券后价', '商家编码', '商品条形码', 'SKU搜索标题', '是否上架', '操作', '主图'}

    async def _sku_param_columns(self) -> list:
        """表头参数列 [(列名, td序, 必填)]——非基础列即参数列；必填=表头格含
        .sell-sku-table-header-common-new.required（2026-11-06 用户规则：非必填不填）。"""
        cols = await self.page.evaluate("""() => {
            const t = document.querySelector('.sell-sku-table-wrap-new, [class*="sku-table"]');
            if (!t) return [];
            let cells = [];
            const tr = t.querySelector('thead tr');
            if (tr) {
                cells = [...tr.children].map(c => ({name: (c.innerText || '').trim(),
                    req: !!c.querySelector('[class*="required"]')}));
            } else {
                const head = [...t.querySelectorAll('[class*="head"], [class*="header"]')]
                    .find(e => e.children && e.children.length > 5);
                if (head) cells = [...head.children].map(c => ({
                    name: (c.title || (c.innerText || '').trim()).split('\\n')[0],
                    req: !!c.querySelector('.sell-sku-table-header-common-new.required')}));
            }
            return cells.map((c, i) => i + ':' + (c.req ? '1' : '0') + ':' + c.name);
        }""")
        out = []
        for entry in cols or []:
            idx_s, req_s, name = entry.split(':', 2)
            name = name.strip()[:12]
            if name and name not in self.BASIC_SKU_COLS:
                out.append((name, int(idx_s), req_s == '1'))
        return out

    async def _fill_param_cell(self, td_idx: int, row_filter: dict, want: str = '') -> Tuple[str, str]:
        """填一行一格必填参数：信息表有值 → 搜该值选中；信息表为空或搜不到 → 选第一个真实
        选项（A.5，跳过占位项；不再搜「其他」）。返回 (所选值, 方式)，方式 ∈
        kept（格里已有值）| src（信息表值）| first（第一个真实选项）| ''（没选上）。"""
        page = self.page
        xy = await page.evaluate("""(p) => {
            const t = document.querySelector('.sell-sku-table-wrap-new, [class*="sku-table"]');
            if (!t) return null;
            const rows = [...t.querySelectorAll('tr')].filter(tr =>
                tr.offsetParent && tr.querySelectorAll('input').length > 3);
            for (const tr of rows) {
                const cells = [...tr.querySelectorAll('td')].map(td => td.innerText.trim().replace(/\\s+/g, ''));
                if ((cells[1] || '') !== p.c || (cells[2] || '') !== p.s) continue;
                const td = tr.querySelectorAll('td')[p.idx];
                if (!td) return null;
                td.scrollIntoView({block: 'center', inline: 'center'});
                return new Promise(res => setTimeout(() => {
                    const r = td.getBoundingClientRect();
                    const inp = td.querySelector('input');
                    res({x: r.x + r.width / 2, y: r.y + r.height / 2,
                         cur: ((td.textContent || '').trim() || (inp && inp.value) || '').trim().slice(0, 12)});
                }, 400));
            }
            return null;
        }""", {'c': row_filter['c'], 's': row_filter['s'], 'idx': td_idx})
        if not xy:
            return '', ''
        if xy['cur'] and not PLACEHOLDER_OPTION.match(xy['cur']):
            return xy['cur'], 'kept'  # 已有值跳过（占位「请选择」同「请输入」——实测 30 行秒跳假值根因）
        await page.mouse.click(xy['x'], xy['y'])
        await _sleep(1.2)
        set_search = """(kw) => {
            const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                .filter(e => e.getBoundingClientRect().height > 30);
            if (!els.length) return 'no-pop';
            const inp = els[els.length - 1].querySelector('input');
            if (inp) { inp.focus();
                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                setter.call(inp, kw);
                inp.dispatchEvent(new Event('input', {bubbles: true})); }
            return 'typed';
        }"""
        got, how = None, ''
        if want:
            if await page.evaluate(set_search, want) == 'no-pop':
                return '', ''
            await _sleep(1.2)
            got = await page.evaluate("""(kw) => {
                const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                    .filter(e => e.getBoundingClientRect().height > 30);
                if (!els.length) return null;
                const e = els[els.length - 1];
                const items = [...e.querySelectorAll('.options-item, li, [role="option"]')].filter(x => x.offsetParent);
                const t = x => (x.textContent || '').trim();
                const hit = items.find(x => t(x) === kw) || items.find(x => t(x).includes(kw));
                if (hit) { hit.click(); return t(hit).slice(0, 10); }
                return null;
            }""", want)
            how = 'src' if got else ''
        if not got:
            await page.evaluate(set_search, '')
            await _sleep(1)
            got = await page.evaluate("""() => {
                const els = [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-select-popup-wrap')]
                    .filter(e => e.getBoundingClientRect().height > 30);
                if (!els.length) return null;
                const e = els[els.length - 1];
                // 过滤占位项（「请选择/请输入/暂不可选择」是伪选项，选了等于没填——实测厚薄/推荐卖点）
                const items = [...e.querySelectorAll('li, [class*="item"], [role="option"]')]
                    .filter(x => x.offsetParent && !/^(请选择|请输入|暂不可选择|暂无|无可选项)$/.test((x.textContent || '').trim()));
                if (items.length) { items[0].click(); return (items[0].textContent || '').trim().slice(0, 10); }
                return null;
            }""")
            how = 'first' if got else ''
        await page.keyboard.press('Escape')
        await _sleep(0.4)
        return (got if isinstance(got, str) else ''), how

    # ── 必填参数列：批量填充对话框（2026-11-08 真页诊断，3M棉裤实测）──────────
    # 入口 = 直接点「更多批量」按钮（BUTTON 本身挂 onClick；「批量填写」按钮无可见反应，
    # 旧交接写反了）。对话框每项一个 .multi-operation-item（标签 + 控件），下拉选项是
    # .options-content .options-item（与表格逐格同一种组件，挂在对话框外）。
    # 详见 ~/淘宝自动上架/问题-SKU参数列批量填写.md 第六节。
    _BATCH_DLG_JS = """() => {
        const d = [...document.querySelectorAll('.next-dialog')].find(e =>
            e.getBoundingClientRect().height > 60 && (e.innerText || '').includes('填充内容'));
        if (!d) return null;
        const m = (d.innerText || '').match(/共\\s*(\\d+)\\s*个规格/);
        return {specs: m ? +m[1] : null};
    }"""

    async def _batch_dialog_open(self) -> Optional[Dict[str, Any]]:
        page = self.page
        btn = page.locator("button.next-btn:has-text('更多批量')").first
        if not await btn.count():
            return None
        await btn.scroll_into_view_if_needed()
        await btn.click()
        for _ in range(10):
            await _sleep(0.6)
            st = await page.evaluate(self._BATCH_DLG_JS)
            if st:
                return st
        return None

    async def _batch_dialog_close(self) -> None:
        """点「取消」关闭（不点批量填充、不删 DOM）。"""
        page = self.page
        for _ in range(3):
            if not await page.evaluate(self._BATCH_DLG_JS):
                return
            await page.keyboard.press('Escape')   # 先关可能开着的下拉
            await _sleep(0.4)
            cancel = page.locator('.next-dialog button:has-text("取消")').first
            if await cancel.count():
                try:
                    await cancel.click(timeout=3000)
                except Exception:
                    pass
            await _sleep(0.8)

    async def _batch_set(self, name: str, want: str) -> Tuple[str, str]:
        """对话框里设一列：信息表值全等 → 包含 → 第一个真实选项。返回 (值, src|first|'')。"""
        page = self.page
        xy = await page.evaluate("""(name) => {
            const d = [...document.querySelectorAll('.next-dialog')].find(e => (e.innerText || '').includes('填充内容'));
            if (!d) return null;
            const norm = t => (t || '').replace(/[*\\s]/g, '');
            for (const it of d.querySelectorAll('.multi-operation-item')) {
                const lab = [...it.querySelectorAll('*')].find(e => !e.children.length && norm(e.textContent) === name);
                if (!lab) continue;
                const sel = it.querySelector('.next-select');
                if (!sel) return {err: 'no-select'};
                sel.scrollIntoView({block: 'center'});
                const r = sel.getBoundingClientRect();
                return {x: r.x + r.width / 2, y: r.y + r.height / 2};
            }
            return {err: 'no-item'};
        }""", name)
        if not xy or xy.get('err'):
            return '', ''
        await page.mouse.click(xy['x'], xy['y'])
        await _sleep(1.2)
        got = await page.evaluate("""(want) => {
            const boxes = [...document.querySelectorAll('.options-content')].filter(e => e.getBoundingClientRect().height > 5);
            if (!boxes.length) return null;
            const box = boxes[boxes.length - 1];
            const ph = /^(请选择|请输入|暂不可选择|暂无|无可选项)$/;
            const items = [...box.querySelectorAll('.options-item')].filter(x => x.getBoundingClientRect().height > 5)
                .map(x => ({x, t: ((x.querySelector('.info-content') || x).textContent || '').trim()}))
                .filter(o => o.t && !ph.test(o.t));
            if (!items.length) return null;
            let hit = null, how = 'first';
            if (want) {
                hit = items.find(o => o.t === want) || items.find(o => o.t.includes(want));
                if (hit) how = 'src';
            }
            hit = hit || items[0];
            hit.x.click();
            return {v: hit.t.slice(0, 16), how};
        }""", want or '')
        await page.keyboard.press('Escape')   # 关下拉（对话框不受影响，11-08 实测）
        await _sleep(0.4)
        if not got:
            return '', ''
        # 回读对话框里这一项的显示值：空/占位 = 没选上
        shown = await page.evaluate("""(name) => {
            const d = [...document.querySelectorAll('.next-dialog')].find(e => (e.innerText || '').includes('填充内容'));
            if (!d) return '';
            const norm = t => (t || '').replace(/[*\\s]/g, '');
            for (const it of d.querySelectorAll('.multi-operation-item')) {
                if (![...it.querySelectorAll('*')].some(e => !e.children.length && norm(e.textContent) === name)) continue;
                const sel = it.querySelector('.next-select');
                const inp = sel && sel.querySelector('input');
                return ((inp && inp.value) || (sel && sel.innerText) || '').trim();
            }
            return '';
        }""", name)
        if not shown or PLACEHOLDER_OPTION.match(shown) or got['v'][:6] not in shown:
            return '', ''
        return got['v'], got['how']

    async def _batch_fill_params(self, cols: List[Tuple[str, int, bool]],
                                 src_attrs: Dict[str, str]) -> Dict[str, Any]:
        """批量填充对话框一次填多列。任何一步不对 → 点取消关闭，返回 ok=False（调用方退回逐格）。"""
        page = self.page
        st = await self._batch_dialog_open()
        if not st:
            return {'ok': False, 'error': '「更多批量」对话框没打开'}
        try:
            if st.get('specs') is not None and st['specs'] != len(self.data):
                self.log(2, f"批量对话框显示共 {st['specs']} 个规格，源数据 {len(self.data)} 行（继续，复读兜底）")
            chosen: Dict[str, Tuple[str, str]] = {}
            for name, _idx, _req in cols:
                v, how = await self._batch_set(name, str(src_attrs.get(name) or ''))
                if not v:
                    await self._batch_dialog_close()
                    return {'ok': False, 'error': f'对话框里「{name}」没选上'}
                chosen[name] = (v, how)
            btn = page.locator('.next-dialog button:has-text("批量填充")').first
            await btn.click()
            for _ in range(10):
                await _sleep(0.6)
                if not await page.evaluate(self._BATCH_DLG_JS):
                    return {'ok': True, 'chosen': chosen}
            err = await page.evaluate("""() => { const d = [...document.querySelectorAll('.next-dialog')]
                .find(e => (e.innerText || '').includes('填充内容'));
                return d ? [...d.querySelectorAll('[class*="error"], [class*="help"]')]
                    .map(e => (e.textContent || '').trim()).filter(Boolean).slice(0, 3).join('；') : ''; }""")
            await self._batch_dialog_close()
            return {'ok': False, 'error': f'点「批量填充」后对话框没关：{err or "无提示"}'}
        except AttentionRequired:
            raise
        except Exception as e:
            try:
                await self._batch_dialog_close()
            except Exception:
                pass
            return {'ok': False, 'error': f'{type(e).__name__}: {str(e)[:80]}'}

    async def _param_cells(self, cols: List[Tuple[str, int, bool]]) -> Tuple[Dict[Tuple[str, str], List[str]], int]:
        """逐屏读每行的必填参数格当前文字 → ({(色,码): [各列值]}, 读到的源行数)。"""
        page = self.page
        idxs = [idx for _n, idx, _r in cols]
        seen: Dict[Tuple[str, str], List[str]] = {}

        async def _read() -> None:
            rows = await page.evaluate("""(idxs) => {
                const t = document.querySelector('.sell-sku-table-wrap-new, [class*="sku-table"]');
                if (!t) return [];
                return [...t.querySelectorAll('tr')].filter(tr => tr.offsetParent && tr.querySelectorAll('input').length > 3)
                    .map(tr => { const tds = tr.querySelectorAll('td');
                        const cells = [...tds].map(td => td.innerText.trim().replace(/\\s+/g, ''));
                        return {c: cells[1] || '', s: cells[2] || '',
                                vals: idxs.map(i => { const td = tds[i]; if (!td) return '';
                                    // 自动补全格（裤长）的值在 input.value 里，textContent 读不到（11-08 实测）
                                    const t = (td.textContent || '').trim();
                                    const inp = td.querySelector('input');
                                    return (t || (inp && inp.value) || '').trim().slice(0, 16); })}; });
            }""", idxs)
            for r in rows:
                key = (r['c'], r['s'])
                if key in self.data:
                    seen[key] = r['vals']

        await self._scan_table(_read)
        return seen, len(seen)

    def _polluted(self, v: str) -> bool:
        """参数格里是本品的商家编码 = 旧版 Tab 焦点错位打进来的（3M棉裤 裤长实测）。"""
        codes = {str(cd) for _c, _s, _st, cd in self.rows if cd}
        return bool(v) and any(v == cd or (len(v) >= 8 and cd.startswith(v)) for cd in codes)

    def _empties(self, cols, seen) -> List[Tuple[Tuple[str, str], str, int]]:
        """空格、占位、被商家编码污染的格都算空。"""
        out = []
        for key, vals in seen.items():
            for (name, idx, _r), v in zip(cols, vals):
                if not v or PLACEHOLDER_OPTION.match(v) or self._polluted(v):
                    out.append((key, name, idx))
        return out

    async def fill_sku_parameters(self) -> Dict[str, Any]:
        """仅必填参数列（信息表值 → 第一个真实选项）；非必填列不填（2026-11-06 用户规则）。

        2026-11-08：整列都空的必填列先走「更多批量」对话框一次填全表（逐格每格≈3s 且偶发
        no-pop 漏格——亚麻短裤「裤长不能为空」）；有部分已填的列仍逐格补空格，不覆盖已有值。
        对话框失败 → 取消关闭，退回逐格。最后逐屏复读全部必填格：空格补填一轮，仍空 →
        抛错不提交（写清哪几格）。用了第一个真实选项的列登记「默认规则」备注（A.5）。"""
        src_attrs = parse_attrs(self.info)  # 默认值表已取消（A.6）
        cols = await self._sku_param_columns()
        if not cols:
            self.log(2, '无参数列（老版表），跳过')
            return {'cols': []}
        req_cols = [c for c in cols if c[2]]
        skip_cols = [c[0] for c in cols if not c[2]]
        if skip_cols:
            self.log(2, f'参数列非必填跳过: {skip_cols}（用户规则：除必填外不填）')
        if not req_cols:
            self.log(2, '必填参数列 0 个，参数列全部跳过')
            return {'cols': [c[0] for c in cols], 'skipped': skip_cols}
        self.log(2, f'必填参数列 {len(req_cols)}: {[c[0] for c in req_cols]}（信息表值→第一个真实选项）')
        filled = {name: 0 for name, _, _ in req_cols}
        firsts: Dict[str, Dict[str, int]] = {}   # 列 → {第一真实选项值: 行数}

        def _count(name: str, v: str, how: str, n: int = 1) -> None:
            filled[name] += n
            if how == 'first':
                firsts.setdefault(name, {})
                firsts[name][v] = firsts[name].get(v, 0) + n

        # ① 现状：哪些列整列都空
        seen, n_seen = await self._param_cells(req_cols)
        empty_by_col = {name: 0 for name, _, _ in req_cols}
        for _key, name, _idx in self._empties(req_cols, seen):
            empty_by_col[name] += 1
        polluted_cols = {name for vals in seen.values() for (name, _i, _r), v in zip(req_cols, vals)
                         if self._polluted(v)}
        if polluted_cols:
            self.log(2, f'参数列 {sorted(polluted_cols)} 里有商家编码（旧版焦点错位打进去的），整列用批量覆盖')
        batch_cols = [c for c in req_cols if n_seen and (empty_by_col[c[0]] == n_seen or c[0] in polluted_cols)]
        mode = 'cell'
        batch: Dict[str, Any] = {}
        # ② 整列空的列走批量对话框
        if batch_cols:
            batch = await self._batch_fill_params(batch_cols, src_attrs)
            if batch.get('ok'):
                mode = 'batch'
                for name, (v, how) in batch['chosen'].items():
                    _count(name, v, how, n_seen)
                self.log(2, f"批量填充 {len(batch_cols)} 列 × {n_seen} 行：{ {k: v for k, (v, _h) in batch['chosen'].items()} }")
            else:
                self.log(2, f"批量填充没成功（{batch.get('error')}），退回逐格")
        # ③ 逐格：批量没成功的列 + 部分已填的列，只补空格（已有值不动）
        todo_cols = req_cols if mode == 'cell' else [c for c in req_cols if c not in batch_cols]
        rounds = []
        last_clean = None   # 最近一次复读且零空格的结果（终检可复用，少扫一遍表）
        for rnd in range(2):   # 第 2 轮 = 复读后补填（弹层偶发 no-pop 漏格）
            if rnd == 0 and not todo_cols:
                rounds.append(0)
                continue       # 全走了批量、没有要逐格的列：不必读，直接进第 2 轮复读全部
            seen, n_seen = await self._param_cells(req_cols)
            gaps = [g for g in self._empties(req_cols, seen)
                    if rnd > 0 or any(g[1] == c[0] for c in todo_cols)]
            rounds.append(len(gaps))
            if not gaps:
                if rnd == 0:
                    continue   # 第 1 轮没要逐格的空格 → 仍进第 2 轮复读全部
                last_clean = (seen, n_seen)
                break
            if rnd > 0:
                self.log(2, f'复读发现 {len(gaps)} 个空格，补填一轮')
            for (c, sz), name, idx in gaps:
                v, how = await self._fill_param_cell(idx, {'c': c, 's': sz}, want=str(src_attrs.get(name) or ''))
                if v and how != 'kept':
                    _count(name, v, how)
        # ④ 终检：仍有空格 → 不提交（上一轮复读零空格且之后没再填 → 直接用那次结果）
        seen, n_seen = last_clean if last_clean else await self._param_cells(req_cols)
        left = self._empties(req_cols, seen)
        if n_seen < len(self.data):
            self.log(2, f'参数列只读到 {n_seen}/{len(self.data)} 行（缺的行由全表验证报 miss）')
        for name, vals in firsts.items():
            src_v = src_attrs.get(name)
            for v, n in vals.items():
                n_ = make_note('默认规则', f'SKU参数列·{name}', v,
                               (f'信息表值「{src_v}」无此选项' if src_v else '必填但信息表为空')
                               + f'，选第一个真实选项（{n} 行）')
                self.notes.append(n_)
                self.log(2, f"[备注] 默认规则｜{n_['field']}={v}（{n_['detail']}）")
        if left:
            where = [f'{c[:4]}-{sz}:{name}' for (c, sz), name, _i in left[:6]]
            await self.shot('param_gaps')
            raise RuntimeError(f'必填参数列补填后仍有 {len(left)} 个空格（未提交）：{where}')
        return {'cols': [c[0] for c in cols], 'filled': filled, 'skipped': skip_cols,
                'first_option': firsts, 'mode': mode, 'batch_error': batch.get('error'),
                'gap_rounds': rounds, 'empty_rows': {}}

    async def _focus_cell(self, r: Dict[str, Any], field: int, expect: str) -> bool:
        """定位并聚焦某行某列输入框，且核对焦点确实落在表头含 expect 的列。
        不在 → 按 Esc 关掉可能弹出的下拉，返回 False（不打字，交给全表验证报错）。"""
        page = self.page
        if not await page.evaluate(FOCUS_JS, {'color': r['c'], 'size': r['s'], 'field': field}):
            return False
        await _sleep(0.08)
        col = await page.evaluate(ACTIVE_COL_JS)
        if not col or expect not in col:
            self.log(3, f"焦点没落在「{expect}」格（实际：{col}），{r['c'][:4]}-{r['s']} 本格不打字")
            await page.keyboard.press('Escape')
            return False
        return True

    async def fill_rows(self) -> None:
        page = self.page
        typed_n: Dict[Tuple[str, str], int] = {}   # 每行打字次数（熔断防死循环）
        for lap in range(3):
            lap_n = 0

            async def _fill_window() -> None:
                nonlocal lap_n
                rows = await page.evaluate(ROWS_JS)
                # todo=与源值不一致的行（旧逻辑 qty∈{'0',''} 会把**源库存=0**的行
                # 永远当 todo 反复打字——2026-11-06 用户实睹 85 轮死循环）
                todo = []
                for r in rows:
                    key = (r['c'], r['s'])
                    if key not in self.data:
                        continue
                    if typed_n.get(key, 0) >= 3:
                        continue  # 熔断：同行打 3 次仍不匹配（输入落错/被清）——交给 verify 报告
                    if sku_row_matches(r, self.data[key]):
                        continue  # 已与源一致（含库存 0 的合法行）
                    todo.append(r)
                for r in todo:
                    stock, code, price = self.data[(r['c'], r['s'])]
                    typed_n[(r['c'], r['s'])] = typed_n.get((r['c'], r['s']), 0) + 1
                    # 价格列（A.6）：源有价格且页面不一致才打；找不到价格列 → 交给 verify 报 bad
                    if price and not same_price(r.get('price'), price) and \
                            await self._focus_cell(r, 3, '价格'):
                        await page.keyboard.type(str(price), delay=12)
                        await page.keyboard.press('Tab')
                        await _sleep(0.08)
                    if await self._focus_cell(r, 1, '数量'):
                        await page.keyboard.type(str(stock), delay=12)
                        await page.keyboard.press('Tab')
                        await _sleep(0.08)
                        # 必须确认焦点真在商家编码格再打（Tab 会把焦点带进裤长这类自动补全框）
                        if await self._focus_cell(r, 2, '商家编码'):
                            await page.keyboard.type(code, delay=8)
                            await page.keyboard.press('Tab')
                            await _sleep(0.08)
                        lap_n += 1

            # 大表逐屏滚内部容器（旧版滚页面，虚拟化下未挂载的行根本没填）
            await self._scan_table(_fill_window, page_step=280)
            self.log(3, f'填 lap +{lap_n}')
            if lap_n == 0:
                break

    # ── C：创建规格抽屉 ────────────────────────────────────────────────────
    async def open_drawer(self) -> bool:
        page = self.page
        # 新编辑页按钮是 BUTTON.next-btn（sku-table-wrapper 区域），不是文本叶子
        # ——旧选择器 children<=1 匹配不到（2026-11-06 用户实测破解）
        for attempt in range(3):
            pos = await page.evaluate("""
                () => {
                    // 优先：sku-table-wrapper 内含 规格 文本的 BUTTON
                    const area = document.querySelector('[class*="sku-table-wrapper"], .sell-sku-table-wrapper-new');
                    const searchIn = area || document;
                    for (const b of searchIn.querySelectorAll('button')) {
                        if (!b.offsetParent) continue;
                        const t = (b.textContent || '').trim();
                        if (t.indexOf('规格') < 0) continue;
                        if (!/创建|编辑/.test(t)) continue;
                        b.scrollIntoView({block: 'center'});
                        const r = b.getBoundingClientRect();
                        return {x: r.x + r.width / 2, y: r.y + r.height / 2};
                    }
                    // 兜底：全页 BUTTON
                    for (const b of document.querySelectorAll('button')) {
                        if (!b.offsetParent) continue;
                        const t = (b.textContent || '').trim();
                        if (!/(创建|编辑)规格/.test(t)) continue;
                        b.scrollIntoView({block: 'center'});
                        const r = b.getBoundingClientRect();
                        return {x: r.x + r.width / 2, y: r.y + r.height / 2};
                    }
                    return null;
                }
            """)
            if not pos:
                self.log(2, '无 创建/编辑规格 按钮')
                return False
            await _sleep(0.4)
            await page.mouse.click(pos['x'], pos['y'])
            for _ in range(12):
                await _sleep(1)
                if await page.evaluate(DRAWER_JS):
                    return True
            self.log(2, f'抽屉未开，重试 {attempt + 1}')
        return False

    async def drawer_mode_standard(self) -> str:
        """确保选中「分层展示·选择标准属性构建规格」。"""
        return await self.page.evaluate("""
            () => {
                const radios = [...document.querySelectorAll('[class*="next-radio"]')].filter(r => r.offsetParent);
                const std = radios.find(r => /分层展示|标准属性/.test(r.textContent));
                if (!std) return 'no-radio';
                const input = std.querySelector('input');
                if (input && !input.checked) {
                    std.click();
                    return 'clicked';
                }
                return 'already';
            }
        """)

    async def drawer_fill_dim(self, dim: str, values: List[str]) -> bool:
        """dim='color'|'size'：逐值填抽屉行。color=主色打字+点选；size=点输入框+下拉点选(startsWith)。"""
        page = self.page
        for v in values:
            committed = False
            for attempt in range(3):
                # 找该维度当前值为空的行输入框
                pos = await page.evaluate("""
                    (p) => {
                        const drawer = document.querySelector('.sku-decouple-drawer, [class*="decouple-drawer"]');
                        const root = drawer || document;
                        const inps = [...root.querySelectorAll('input')].filter(i => i.offsetParent !== null);
                        for (const i of inps) {
                            const ph = i.placeholder || '';
                            if (p.dim === 'color') {
                                if (!/主色/.test(ph)) continue;
                            } else {
                                // 尺码＝next-select 组件内输入框（2026-11-06 用户实测）
                                // 占位符是「请输入」——不能排除！只排除主色/备注
                                if (/主色|备注/.test(ph)) continue;
                                if (!i.closest('.next-select')) continue;
                            }
                            // 尺码允许已有未提交残留值（后续全选清掉重打）
                            const allowDirty = p.dim !== 'color';
                            if ((!i.value || allowDirty) && i.getBoundingClientRect().width > 50) {
                                const r = i.getBoundingClientRect();
                                i.scrollIntoView({block: 'center'});
                                return {x: r.x + r.width/2, y: r.y + r.height/2, w: Math.round(r.width)};
                            }
                        }
                        return null;
                    }
                """, {'dim': dim})
                if not pos:
                    # 加行：icon-add 全在 sell-color-item-container（2026-11-06 用户实测）
                    # 第一个=颜色区、第二个=尺码区——按维度点对应按钮
                    r = await page.evaluate("""
                        (p) => {
                            const drawer = document.querySelector('.sku-decouple-drawer, [class*="decouple-drawer"]');
                            if (!drawer) return 'no-drawer';
                            const container = drawer.querySelector('UL.sell-color-item-container, [class*="color-item-container"]') || drawer;
                            const adds = [...container.querySelectorAll('i[class*="icon-add"]')]
                                .map(ic => ic.closest('button'))
                                .filter(b => b && b.offsetParent)
                                .sort((a, b) => a.getBoundingClientRect().y - b.getBoundingClientRect().y);
                            if (!adds.length) return 'no-add';
                            // 颜色=第一个（上方）、尺码=最后一个（下方）
                            const target = p.dim === 'color' ? adds[0] : adds[adds.length - 1];
                            target.scrollIntoView({block: 'center'});
                            target.click();
                            return 'ok';
                        }
                    """, {'dim': dim})
                    if r != 'ok':
                        self.log(2, f'  {dim}:{v} 加行 {r}')
                        break
                    await _sleep(1.5)
                    continue
                # 有行 → 输入（尺码残留值先全选清掉——实测残留占位）
                await page.mouse.click(pos['x'], pos['y'])
                await _sleep(0.5)
                if dim != 'color':
                    await page.keyboard.press('ControlOrMeta+a')
                    await page.keyboard.press('Backspace')
                    await _sleep(0.3)
                if dim == 'color':
                    await page.keyboard.type(v, delay=40)
                    await _sleep(1.2)
                    # 下拉点选（.info-content 含目标值）或失焦兜底
                    picked = await page.evaluate("""
                        (v) => {
                            const opts = [...document.querySelectorAll('.info-content, [class*="color-list"] li, [class*="option"]')]
                                .filter(e => e.offsetParent && (e.textContent||'').trim() === v);
                            if (opts.length) { opts[0].click(); return true; }
                            return false;
                        }
                    """, v)
                    if not picked:
                        await page.keyboard.press('Tab')
                    await _sleep(1)
                else:
                    # 验证过的机制：打字 → 轮询 .options-item（精确等于）→ 点选；
                    # 列表没有的值（如 2XL，平台用 XXL）→ Tab 失焦按自由文本提交
                    await page.keyboard.type(v, delay=60)
                    pick = None
                    for _ in range(10):
                        await _sleep(0.6)
                        pick = await page.evaluate("""
                            (v) => {
                                const items = [...document.querySelectorAll('.options-item')].filter(e => {
                                    if (!e.offsetParent) return false;
                                    const own = [...e.querySelectorAll('*')].filter(c => c.children.length === 0).map(c => c.textContent.trim());
                                    const txt = own.length ? own[0].split(/\\s\\d/)[0] : e.textContent.trim().split(/\\s\\d/)[0];
                                    return txt === v;
                                });
                                if (!items.length) return null;
                                const er = items[0].getBoundingClientRect();
                                return {x: er.x + er.width/2, y: er.y + er.height/2};
                            }
                        """, v)
                        if pick:
                            break
                    if pick:
                        await page.mouse.click(pick['x'], pick['y'])
                    else:
                        await page.keyboard.press('Tab')  # 自由文本提交（2XL 等平台无此选项的值）
                    await _sleep(2)
                # 验证已提交（维度值集合含 v）
                have = await self.drawer_dim_values(dim)
                if v in have or any(h.startswith(v) for h in have):
                    committed = True
                    break
            self.log(2, f"  {dim} {v}: {'ok' if committed else 'FAIL'}")
            if not committed:
                return False
        return True

    async def drawer_dim_values(self, dim: str) -> List[str]:
        return await self.page.evaluate("""
            (dim) => {
                const drawer = document.querySelector('.sku-decouple-drawer, [class*="decouple-drawer"]') || document;
                const inps = [...drawer.querySelectorAll('input')];
                if (dim === 'color') {
                    return inps.filter(i => /主色/.test(i.placeholder||'')).map(i => i.value).filter(Boolean);
                }
                // 尺码：next-select 内有值输入（占位=请输入，不能按空占位判——实测）
                return inps.filter(i => {
                    const ph = i.placeholder || '';
                    return !/主色|备注/.test(ph) && i.value && i.getBoundingClientRect().width > 50
                        && i.closest('.next-select');
                }).map(i => i.value).filter(Boolean);
            }
        """, dim)

    async def drawer_confirm(self) -> bool:
        ok = await self.page.evaluate("""
            () => {
                const drawer = document.querySelector('.sku-decouple-drawer, [class*="decouple-drawer"]') || document;
                const b = [...drawer.querySelectorAll('button')].find(x =>
                    x.offsetParent && /确认创建|确 定|确定/.test(x.textContent));
                if (!b) return null;
                const r = b.getBoundingClientRect();
                return {x: r.x + r.width/2, y: r.y + r.height/2};
            }
        """)
        if not ok:
            self.log(2, '无 确认创建 按钮')
            return False
        await self.page.mouse.click(ok['x'], ok['y'])
        await _sleep(4)
        return True

    async def drawer_align_props(self) -> List[str]:
        """抽屉「属性 N/M」那排维度标签按数据对齐（2026-11-10 真页探查）：各类目默认选中的维度不同——
        套装「颜色分类+尺码」、汉服上装「颜色+尺码」、汉服裤装「裤口+颜色」（尺码没选）、腰带「总长度+颜色分类」。
        多选了没数据的维度 → 确认创建过不去；少选了尺码 → 尺码框根本不出现。
        规则：只留颜色维度（颜色分类/颜色）和有尺码时的尺码维度（尺码/尺寸）；先取消多余的，再补选缺的
        （同时最多选 2 个）。没有这排标签的抽屉不动。返回最终选中的维度名。"""
        page = self.page
        chips_js = """() => {
            const d = document.querySelector('.sku-decouple-drawer-container') ||
                      document.querySelector('.sku-decouple-drawer, [class*="decouple-drawer"]');
            if (!d) return null;
            return [...d.querySelectorAll('.multi-sale-props .prop-item')].filter(e => e.offsetParent).map(e => {
                const r = e.getBoundingClientRect();
                return {t: (e.textContent || '').trim(), sel: e.classList.contains('selected'),
                        x: r.x + r.width / 2, y: r.y + r.height / 2};
            });
        }"""
        chips = await page.evaluate(chips_js)
        if not chips:
            return []
        names = [c['t'] for c in chips]
        color = next((n for n in ('颜色分类', '颜色') if n in names), None)
        size = next((n for n in ('尺码', '尺寸') if n in names), None) if self.want_sizes else None
        want = {n for n in (color, size) if n}
        if self.want_sizes and not size:
            raise RuntimeError(f'抽屉里没有尺码维度可选（只有 {names}），未确认创建')
        for phase in ('off', 'on'):
            for c in await page.evaluate(chips_js) or []:
                if (phase == 'off' and c['sel'] and c['t'] not in want) or (phase == 'on' and not c['sel'] and c['t'] in want):
                    await page.mouse.click(c['x'], c['y'])
                    await _sleep(1.0)
        final = [c['t'] for c in (await page.evaluate(chips_js) or []) if c['sel']]
        self.log(2, f'规格维度 {names} → 选中 {final}')
        if set(final) != want:
            raise RuntimeError(f'规格维度没对齐：要 {sorted(want)}，现在选中 {final}，未确认创建')
        return final

    async def set_props_drawer(self) -> None:
        page = self.page
        if not await self.open_drawer():
            raise RuntimeError('抽屉未开')
        mode = await self.drawer_mode_standard()
        self.log(2, f'模式: {mode}')
        await _sleep(1)
        await self.drawer_align_props()
        # 现有维度值（编辑规格场景可能已有部分）
        cur_c = await self.drawer_dim_values('color')
        cur_s = await self.drawer_dim_values('size')
        self.log(2, f'现有 色{cur_c} 码{cur_s}')
        need_c = [c for c in self.want_colors if c not in cur_c]
        need_s = [s for s in self.want_sizes if s not in cur_s]
        if need_c and not await self.drawer_fill_dim('color', need_c):
            raise RuntimeError('颜色抽屉填失败')
        # 尺码直填（2026-11-06 用户实测+trace 验证）：不走 drawer_fill_dim——
        # 确保有行→逐值点击→清→打→选下拉（.options-item 精确匹配）
        if need_s:
            page = self.page
            for v in need_s:
                committed = False
                for att in range(4):
                    # 2026-11-10 真页探查：尺码区每行一个**单选**下拉框。旧写法总点第一个框、再
                    # Cmd+A/Backspace 清掉重打 → 每填一个新尺码就把上一个盖掉，只剩 1 个尺码，
                    # 确认创建后叉乘表 = 颜色数×1（2色×6码只 2 行）。改为只填**空**框，没有空框就加行。
                    xy = await page.evaluate(
                        "() => { const d = document.querySelector('.sku-decouple-drawer-container');"
                        " if (!d) return null;"
                        " for (const i of d.querySelectorAll('.next-select input')) {"
                        " if (!i.offsetParent || i.getBoundingClientRect().width < 50 || i.value) continue;"
                        " i.scrollIntoView({block: 'center'});"
                        " const r = i.getBoundingClientRect();"
                        " return {x: r.x + r.width/2, y: r.y + r.height/2}; }"
                        " return null; }")
                    if not xy:
                        btn = page.locator('.sku-decouple-drawer-container i[class*="icon-add"]').last
                        if await btn.count():
                            try:
                                await btn.scroll_into_view_if_needed()
                                await btn.click()
                            except Exception:
                                pass
                            await _sleep(2)
                            continue
                        self.log(2, f'  size {v}: 无行且无加行按钮')
                        break
                    await page.mouse.click(xy['x'], xy['y'])
                    await _sleep(0.6)
                    # 目标是空框，不再 Cmd+A/Backspace（那一步正是把上一个尺码删掉的元凶）
                    await page.keyboard.type(v, delay=60)
                    for _ in range(10):
                        await _sleep(0.6)
                        pick = await page.evaluate(
                            "(v) => { const items = [...document.querySelectorAll('.options-item')]"
                            ".filter(e => e.offsetParent);"
                            " for (const e of items) {"
                            " const own = [...e.querySelectorAll('*')].filter(c => c.children.length === 0)"
                            ".map(c => c.textContent.trim());"
                            " const txt = own.length ? own[0].split(/\\s\\d/)[0] : e.textContent.trim().split(/\\s\\d/)[0];"
                            " if (txt === v) { const er = e.getBoundingClientRect();"
                            " return {x: er.x + er.width/2, y: er.y + er.height/2}; } }"
                            " return null; }", v)
                        if pick:
                            await page.mouse.click(pick['x'], pick['y'])
                            break
                    else:
                        await page.keyboard.press('Tab')
                    await _sleep(1.5)
                    have = await page.evaluate(
                        "() => { const d = document.querySelector('.sku-decouple-drawer-container');"
                        " return d ? [...d.querySelectorAll('.next-select input')]"
                        ".filter(i => i.offsetParent && i.value).map(i => i.value) : []; }")
                    if v in have or any(h.startswith(v) for h in have):
                        committed = True
                        self.log(2, f'  size {v}: ok')
                        break
                if not committed:
                    raise RuntimeError(f'尺码抽屉填失败 [{v}]')

        # 终值核对：颜色、尺码都按 DOM 读（旧注释说「尺码 DOM 只剩最后一个」，其实是上面
        # 覆盖 bug 造成的；每行一个单选框，读出来就是全部已选尺码）。少了就不确认创建。
        fc = await self.drawer_dim_values('color')
        fs = await self.drawer_dim_values('size')
        self.log(2, f'抽屉终值 色{fc} 码{fs}')
        if not all(c in fc for c in self.want_colors):
            raise RuntimeError(f'颜色不全 {fc}')
        miss_s = [v for v in self.want_sizes if not any(h == v or h.startswith(v) for h in fs)]
        if miss_s:
            raise RuntimeError(f'尺码不全：缺 {miss_s}（抽屉里 {fs}），未确认创建')
        if not await self.drawer_confirm():
            raise RuntimeError('确认创建失败')
        await _sleep(2)
        rows = await page.evaluate(ROWS_JS)
        self.log(2, f'生成行 {len(rows)}（应有 {len(self.want_colors) * len(self.want_sizes)}；大表只渲染一屏，以后面全表验证为准）')

    async def _scan_table(self, visit: Callable[[], Any], page_step: int = 300) -> bool:
        """逐屏遍历 SKU 表：每屏调用一次 visit()（读/填当前挂载的行）。

        大表（虚拟滚动容器，见 TABLE_SCROLL_JS）：容器回顶 → visit → 恢复本屏 scrollTop
        （visit 里 scrollIntoView 会挪容器，不恢复会跳行）→ 下翻 0.8 屏，到底为止。
        小表（无内部滚动）：沿用旧的页面滚动。返回是否走了内部容器。"""
        page = self.page
        st = await page.evaluate(TABLE_SCROLL_JS, ['top', None])
        if st and st.get('inner'):
            await page.evaluate("""() => { const t = document.querySelector('.sell-sku-table-wrap-new, [class*="sku-table"]');
                if (t) { t.scrollIntoView({block: 'start'}); window.scrollBy(0, -80); } }""")
            await _sleep(0.5)
            for _ in range(400):
                top = (await page.evaluate(TABLE_SCROLL_JS, ['get', None])).get('top', 0)
                await visit()
                await page.evaluate(TABLE_SCROLL_JS, ['set', top])
                st = await page.evaluate(TABLE_SCROLL_JS, ['next', None])
                if not st.get('moved'):
                    break
                await _sleep(0.35)  # 等虚拟列表按新 scrollTop 重挂行
            return True
        # 提速阶段 1（2026-11-08）：表格不是内部滚动 = 行全挂在 DOM 里，滚进视野读一次就够。
        # 实测 6 行表：读一次 6/6 行、与整页逐屏扫完全一致，逐屏扫要 8.7–9.1s（每品扫 4–6 遍）。
        # 表格元素都找不到（还没渲染）时不冒险，仍走下面的整页滚动。
        if await page.evaluate("""() => { const t = document.querySelector('.sell-sku-table-wrap-new, [class*="sku-table"]');
                if (!t) return false; t.scrollIntoView({block: 'start'}); window.scrollBy(0, -80); return true; }"""):
            await _sleep(0.3)
            await visit()
            return False
        await page.evaluate('window.scrollTo(0, 0)')
        for step in range(100):
            await visit()
            bottom = await page.evaluate('() => window.innerHeight + window.scrollY >= document.body.scrollHeight - 40')
            if bottom and step > 2:
                break
            await page.evaluate(f'window.scrollBy(0, {page_step})')
            await _sleep(0.4)
        return False

    # ── 验证 / 提交 ────────────────────────────────────────────────────────
    async def verify_all(self) -> Tuple[int, List[str], int]:
        """全表逐行比对源数据（滚动读全表后统一比对，见 diff_sku_rows）。

        返回 (一致行数, 不一致行, 缺失行数)；多出来的行（源数据没有）记在
        self.last_table_diff['extra']，run() 提交前与 verify_saved 回读都把它算失败。
        旧实现每个滚动步重复计数（6 行表报 rows_ok=132），且忽略多余行。"""
        page = self.page
        seen_rows: List[Dict[str, Any]] = []

        async def _read() -> None:
            seen_rows.extend(await page.evaluate(ROWS_JS))

        await self._scan_table(_read)
        d = diff_sku_rows(seen_rows, self.data)
        self.last_table_diff = d
        return d['ok'], d['bad'], len(d['miss'])

    # ── 商品尺寸表（表单内嵌 next-table；2026-11-06 用户协作破解） ──
    # 机制：平台从详情图自动解析预填非必填列；**必填列以 `.next-error` class 标记**，
    # 只填 error 格即净。用户配方：身高列 120 起步长 10（120..170），其余必填列
    # 40 起步长 5（40..65，用户规则「40 45 50 55 加5」）；非必填列留空。
    # 提交链：尺码抽屉 footer（size-table-drawer-footer 确定 1616,871 坐标点）+
    # 违规弹窗关 X 重点——两者都在 submit 循环外前置处理。
    async def fill_size_table(self) -> Dict[str, Any]:
        page = self.page
        st = await page.evaluate("""() => {
            for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap, .sell-catProp-item')) {
                if (!w.offsetParent) continue;
                const lab = w.querySelector('[class*="label-container"], label.label, label');
                const t = lab ? (lab.textContent || '').replace(/[*\\s]/g, '') : '';
                if (t !== '商品尺寸表') continue;
                // 表头列名（找含 身高 的列序）
                const tables = Array.from(w.querySelectorAll('table'));
                let headCells = [];
                for (const tb of tables) {
                    const ths = Array.from(tb.querySelectorAll('th'));
                    if (ths.length >= 4) { headCells = ths.map(h => (h.innerText || '').trim().split('\\n')[0]); break; }
                }
                const heightIdx = headCells.findIndex(h => h.indexOf('身高') >= 0);
                // error 格清单（行序×列序）
                const trs = Array.from(w.querySelectorAll('tr')).filter(tr =>
                    tr.offsetParent && tr.querySelectorAll('td').length >= 5);
                const blanks = [];
                trs.forEach((tr, ri) => {
                    const size = (tr.querySelector('td').innerText || '').trim();
                    const inps = Array.from(tr.querySelectorAll('input')).filter(i => i.offsetParent);
                    inps.forEach((inp, ci) => {
                        const err = inp.closest('.next-error, [class*="error"]') !== null || !inp.value;
                        if (!err) return;
                        const r = inp.getBoundingClientRect();
                        blanks.push({size, ri, ci, x: r.x + r.width / 2, y: r.y + r.height / 2});
                    });
                });
                return {heightIdx, blanks};
            }
            return null;
        }""")
        if not st:
            self.log(2, '无商品尺寸表字段，跳过')
            return {'skipped': 'no-field'}
        blanks = st['blanks']
        if not blanks:
            self.log(2, '商品尺寸表必填全满足（无 error 格）')
            return {'filled': 0}
        self.log(2, f"商品尺寸表必填格 {len(blanks)} 个（next-error 标记）→ 身高列 120+10n / 其余 40+5n")
        # 列→起始值/步长：身高列（表头序）120/10；其余 40/5。列序 ci 与表头序可能
        # 差 1（首列=尺寸名无输入）——身高输入列 = heightIdx-1（若 heightIdx>0）
        hcol = (st['heightIdx'] - 1) if st['heightIdx'] and st['heightIdx'] > 0 else -1
        # 逐格现读坐标再点填：批量预取坐标会因每格输入后表格重排而全部过期
        # （2026-11-06 喀什实锤：前 3 行填上、L/XL/2XL 全空 → 提交报「商品尺寸表
        # 填写错误」90s 假超时）
        FIRST_BLANK_JS = """(hcol) => {
            for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap, .sell-catProp-item')) {
                if (!w.offsetParent) continue;
                const lab = w.querySelector('[class*="label-container"], label.label, label');
                const t = lab ? (lab.textContent || '').replace(/[*\\s]/g, '') : '';
                if (t !== '商品尺寸表') continue;
                const trs = Array.from(w.querySelectorAll('tr')).filter(tr =>
                    tr.offsetParent && tr.querySelectorAll('td').length >= 5);
                for (let ri = 0; ri < trs.length; ri++) {
                    const inps = Array.from(trs[ri].querySelectorAll('input')).filter(i => i.offsetParent);
                    for (let ci = 0; ci < inps.length; ci++) {
                        const inp = inps[ci];
                        if (inp.value) continue;
                        inp.scrollIntoView({block: 'center'});
                        return new Promise(res => setTimeout(() => {
                            const r = inp.getBoundingClientRect();
                            const x = r.x + r.width / 2, y = r.y + r.height / 2;
                            // 命中校验：这个点上最上层的元素必须是这格（或它所在的单元格），
                            // 否则被弹窗之类盖住了——不点，交给 Python 清障后重试
                            const top = document.elementFromPoint(x, y);
                            const td = inp.closest('td');
                            const ok = !!top && (top === inp || inp.contains(top) || (!!td && td.contains(top)));
                            const tag = e => e ? (e.tagName.toLowerCase() + '.' + String(e.className || '').split(/\s+/)[0]) : 'none';
                            let fx = null;
                            for (let e = top; e && !fx; e = e.parentElement)
                                if (getComputedStyle(e).position === 'fixed') fx = e;
                            res({ri, ci, x, y, covered: !ok,
                                 by: ok ? '' : (top ? ((top.innerText || '').trim() || String(top.className || top.tagName)).slice(0, 30)
                                     + ' <' + tag(top) + (fx && fx !== top ? ' in ' + tag(fx) + ' ' + (fx.innerText || '').trim().slice(0, 12) : '') + '>' : 'none')});
                        }, 250));
                    }
                }
            }
            return null;
        }"""
        # 2026-11-09：上限原为 60，新尺寸表模板空格 64 个 → 每品残留 4 格，SKU 提交被拒
        # （「商品尺寸表必填项未填 / 填写错误」，90s 超时，卡门裙/纸片人/双子星）。
        # 上限放到 SIZE_TABLE_MAX_CELLS；同一格连填 3 次仍是空 → 该格不收值，停手不死循环。
        filled_n = 0
        last_cell, same = None, 0
        focus_cells: set = set()
        for _ in range(SIZE_TABLE_MAX_CELLS):
            b = await page.evaluate(FIRST_BLANK_JS, hcol)
            if not b:
                break
            cell = (b['ri'], b['ci'])
            same = same + 1 if cell == last_cell else 0
            last_cell = cell
            if same >= 3:
                self.log(2, f'尺寸表第 {b["ri"] + 1} 行第 {b["ci"] + 1} 格连试 3 次仍为空，停手'
                            + (f'（被「{b.get("by")}」挡住）' if b.get('covered') else ''))
                break
            if b.get('covered'):
                # 被挡住就不点（点了会落在弹窗上）：第一次先清障再重试这一格
                if same == 0:
                    await dismiss_guides(page, lambda m: self.log(2, m))
                    await page.keyboard.press('Escape')
                    await _sleep(0.5)
                    continue
                # 清障后还挡着（三号机 11-10 蓝色妖姬：腰围列被「预览效果」浮窗 / next-loading-wrap 盖住，
                # 两次重跑同位置失败）→ 不点击，用 JS 聚焦这格再键盘输入；聚焦不上就不打字，
                # 同格 3 次后照旧停手。值靠下一轮「第一个空格」回读确认。
                if not await page.evaluate(FOCUS_CELL_JS, [b['ri'], b['ci']]):
                    self.log(2, f'尺寸表第 {b["ri"] + 1} 行第 {b["ci"] + 1} 格被「{b.get("by")}」挡住，聚焦也失败')
                    await _sleep(0.5)
                    continue
                if (b['ri'], b['ci']) not in focus_cells:
                    focus_cells.add((b['ri'], b['ci']))
                    self.log(2, f'尺寸表第 {b["ri"] + 1} 行第 {b["ci"] + 1} 格被「{b.get("by")}」挡住 → 聚焦输入（不点击）')
            else:
                await page.mouse.click(b['x'], b['y'])
            base, step = (120, 10) if b['ci'] == hcol else (40, 5)
            v = base + b['ri'] * step
            await _sleep(0.25)
            await page.keyboard.type(str(v), delay=25)
            await page.keyboard.press('Tab')
            await _sleep(0.15)
            filled_n += 1
        # 终检改查空必填输入（error class 会漏空值格——同上实锤）
        left = await page.evaluate("""() => {
            for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap, .sell-catProp-item')) {
                if (!w.offsetParent) continue;
                const lab = w.querySelector('[class*="label-container"], label.label, label');
                const t = lab ? (lab.textContent || '').replace(/[*\\s]/g, '') : '';
                if (t !== '商品尺寸表') continue;
                const trs = Array.from(w.querySelectorAll('tr')).filter(tr =>
                    tr.offsetParent && tr.querySelectorAll('td').length >= 5);
                return trs.reduce((n, tr) => n + Array.from(tr.querySelectorAll('input'))
                    .filter(i => i.offsetParent && !i.value).length, 0);
            }
            return 0;
        }""")
        self.log(2, f'尺寸表已填 {filled_n} 格，残留空格 {left}')
        errs = await page.evaluate("""() => {
            for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap, .sell-catProp-item')) {
                if (!w.offsetParent) continue;
                const lab = w.querySelector('[class*="label-container"], label.label, label');
                const t = lab ? (lab.textContent || '').replace(/[*\\s]/g, '') : '';
                if (t !== '商品尺寸表') continue;
                return w.querySelectorAll('.next-error').length;
            }
            return -1;
        }""")
        if left:
            # 带空格提交必被拒（90s 超时、看不出原因）→ 提交前就停，台账写清楚
            await self.shot('size_table_left')
            raise RuntimeError(f'尺寸表残留 {left} 个空格（已填 {filled_n} 格），未提交')
        if filled_n:
            # §4.5 硬规则：占位值必须登记「待替换」，检查页据此不许直接通过（2026-11-08 补：以前只打日志）
            self.notes.append(make_note('默认规则', '尺寸表', f'占位 {filled_n} 格',
                                        '待替换：人工检查时对照详情图在后台改成真实尺码'))
        return {'filled': filled_n, 'blanks_left': left, 'errors_left': errs, 'focus_typed': len(focus_cells)}

    async def presubmit_dialogs(self) -> None:
        """提交前清障：尺码抽屉 footer（确定）+ 违规提醒弹窗（关 X）。"""
        page = self.page
        for _ in range(3):
            foot = await page.evaluate(
                "() => !!document.querySelector('.size-table-drawer-footer')")
            if foot:
                await page.evaluate("""() => { const f = document.querySelector('.size-table-drawer-footer');
                    if (f) for (const b of f.querySelectorAll('button'))
                        if ((b.textContent || '').trim() === '确定') { b.click(); return; } }""")
                await _sleep(2)
            dlg = await page.evaluate("""() => { const d = [...document.querySelectorAll('.next-dialog')]
                .find(e => (e.textContent || '').includes('违规提醒') && e.getBoundingClientRect().height > 60);
                if (!d) return false;
                const x = d.querySelector('.next-dialog-close, [class*="close"]');
                if (x) x.click();
                return true; }""")
            if dlg:
                await _sleep(1.5)
            if not foot and not dlg:
                break

    async def submit(self) -> None:
        page = self.page
        # 关残留 next-select 孤儿下拉（type_props 打完最后尺码遗留；下拉开着时平台
        # 挂起提交——2026-11-06 喀什 90s 超时截图实锤）：点表单静态标题触发正常
        # outside-click 关闭，直改 DOM 删不掉（React 会重挂）
        for _ in range(3):
            n_open = await page.evaluate(
                "() => document.querySelectorAll('.next-overlay-wrapper.opened').length")
            if n_open == 0:
                break
            xy = await page.evaluate("""() => {
                const els = [...document.querySelectorAll('div,span,h1,h2,h3')]
                    .filter(e => e.offsetParent && e.children.length === 0 &&
                                 /销售信息|商品属性/.test((e.textContent || '').trim()));
                if (els.length) { const b = els[0].getBoundingClientRect();
                    return {x: b.x + b.width / 2, y: b.y + b.height / 2}; }
                return {x: 400, y: 120};
            }""")
            await page.mouse.click(xy['x'], xy['y'])
            await _sleep(0.8)
        await page.evaluate("() => document.querySelectorAll('.next-overlay-backdrop, .next-overlay-wrapper.opened').forEach(e => e.remove())")
        await page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
        await _sleep(2)
        await self.presubmit_dialogs()
        await page.locator("button:has-text('提交宝贝信息')").first.click()
        resubmits = 0
        fixes = 0
        for i in range(90):
            await _sleep(1)
            # 成功页导航销毁上下文（destroyed）——不是失败：url 判定放轮询顶，
            # 检查体抛 destroyed 时下一轮 url 即含 success/primaryId（3M棉裤实测：
            # 提交已生效，账面假 fail）
            if 'success' in page.url or 'primaryId=' in page.url:
                self.log(6, f'成功 ({i + 1}s)')
                await self.shot('success')
                return
            try:
                # 违规提醒弹窗（编辑页提交同样触发——冷都女实测）自动关+重点
                blocked = await page.evaluate("""
                () => { const d = [...document.querySelectorAll('.next-dialog')]
                    .find(e => (e.textContent || '').includes('违规提醒') &&
                               e.getBoundingClientRect().height > 60);
                    if (!d) return false;
                    const x = d.querySelector('.next-dialog-close, [class*="close"]');
                    if (x) x.click();
                    return true; }
            """)
                if blocked and resubmits < 2:
                    resubmits += 1
                    self.log(5, f'违规提醒弹窗已关，第 {resubmits} 次重点')
                    await _sleep(1.5)
                    try:
                        await page.locator("button:has-text('提交宝贝信息')").first.click()
                    except Exception:
                        pass
                # 尺码抽屉 footer 盖提交按钮（提交时可能弹出）→ 确定 → 重点
                foot2 = await page.evaluate(
                    "() => !!document.querySelector('.size-table-drawer-footer')")
                if foot2 and resubmits < 3:
                    resubmits += 1
                    self.log(5, f'尺码抽屉 footer 出现→确定→第 {resubmits} 次重点')
                    await page.evaluate("""() => { const f = document.querySelector('.size-table-drawer-footer');
                        if (f) for (const b of f.querySelectorAll('button'))
                            if ((b.textContent || '').trim() === '确定') { b.click(); return; } }""")
                    await _sleep(2)
                    try:
                        await page.locator("button:has-text('提交宝贝信息')").first.click()
                    except Exception:
                        pass
                if await page.evaluate(CAPTCHA_JS):
                    raise AttentionRequired('captcha', 'SKU 提交后出现验证码：请人工处理后继续任务')
                body = await page.inner_text('body')
                if '不能为空' in body or '不能包括' in body:
                    es = [l.strip() for l in body.split('\n') if '不能为空' in l or '不能包括' in l][:4]
                    fields = required_fields_from_errors(es)
                    if fields and self.fix_required and fixes < 2:
                        # 属性必填空 → 按规则补填后重提（2026-11-07：编辑补齐曾把已填多选点掉）
                        fixes += 1
                        self.log(5, f'保存校验报必填 {fields} → 补填后第 {fixes} 次重提')
                        await self.fix_required(fields)
                        await page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
                        await _sleep(1.5)
                        await self.presubmit_dialogs()
                        await page.locator("button:has-text('提交宝贝信息')").first.click()
                        await _sleep(5)          # 等旧报错文字刷新，避免读到上一轮的
                        continue
                    await self.shot('fail')
                    raise RuntimeError(f'校验失败: {es}')
                if i % 10 == 9:
                    self.log(5, f'[{i + 1}s]')
            except Exception as e:
                if 'destroyed' not in str(e).lower():
                    raise
        await self.shot('timeout')
        # 超时现场转储（2026-11-06 编辑页提交挂起攻坚）：URL/浮层/按钮/错误文本
        dump = await page.evaluate("""() => ({
            url: location.href.slice(0, 120),
            overlays: [...document.querySelectorAll('.next-overlay-wrapper.opened, .next-dialog, .next-drawer')]
                .filter(e => e.offsetParent).map(e => (e.className || '').toString().slice(0, 40) + ':' + (e.innerText || '').slice(0, 60)),
            submitBtn: (() => { const b = [...document.querySelectorAll('button')]
                .find(x => /提交宝贝信息/.test(x.textContent || '')); 
                return b ? {disabled: b.disabled, rect: JSON.stringify(b.getBoundingClientRect()).slice(0, 80)} : null; })(),
            errs: [...new Set([...document.querySelectorAll('[class*="error"], [class*="Error"], .next-toast, [class*="toast"], [class*="message"]')]
                .filter(e => e.offsetParent && (e.textContent || '').trim()).map(e => (e.textContent || '').trim().slice(0, 50)))].slice(0, 8),
            reqFlag: !!document.querySelector('.next-overlay-wrapper.opened')
        })""")
        self.log(5, f'TIMEOUT-DUMP: {dump}')
        raise RuntimeError('90s 超时')

    # ── SKU 颜色图（批量填充规格主图弹窗；原包 open_sku_image_batch_dialog 对映） ──
    async def fill_sku_images(self) -> Dict[str, Any]:
        """颜色图批量填充：颜色块摘要卡 →「批量填充规格主图」弹窗（左 sucai-selector
        选图/上传＝复用详情攻坚机制；右颜色值逐个选中；点左图即填入选中色）。

        素材映射：SKU图/<色名>.jpg（collect_from_hlg 命名）；多色共图＝同文件多色。
        """
        page = self.page
        want = sku_image_map(self.folder, self.info)   # 与预传共用，序号一致
        if not want:
            self.log(2, '无 SKU 图素材（SKU图/ 目录空或色名不匹配），跳过')
            return {'skipped': 'no-material'}
        self.log(2, f'SKU 颜色图 {len(want)}/{len(self.want_colors)} 色有素材')
        # 1) 打开弹窗（2026-11-06 用户演示+记录器还原的 新 UI 两级入口）：
        #    ① 点颜色行图片入口 .sell-color-option-image-entry → 开内联下拉
        #       （主图 0/1 上身图 0/5）
        #    ② 点下拉槽位内部的 SVG 图标（点槽位 DIV 无效——句柄在 icon 上）→
        #       开「批量填充规格主图」旧弹窗（sucai-selector iframe 流程照旧）
        dlg = None
        for attempt in range(2):
            entry = page.locator('.sell-color-option-image-entry:visible').first
            if not await entry.count():
                self.log(2, '无颜色图入口，跳过 SKU 图')
                return {'skipped': 'no-slot'}
            await entry.scroll_into_view_if_needed()
            await entry.click()
            await _sleep(1.5)
            icon = page.locator(
                '.sell-color-option-image-dropdown .dropdown-section').first \
                .locator('.dropdown-image-item i, .dropdown-image-item svg').first
            try:
                await icon.click(timeout=5000)
            except Exception:
                self.log(2, f'下拉槽位图标不可点（attempt {attempt + 1}）')
                await page.keyboard.press('Escape')
                await _sleep(1)
                continue
            for _ in range(8):
                await _sleep(1)
                dlg = await page.evaluate("""
                    () => { const d = [...document.querySelectorAll('.next-dialog')]
                        .find(e => e.getBoundingClientRect().height > 100 &&
                                   (e.textContent || '').includes('批量填充规格主图'));
                        return d ? true : null; }
                """)
                if dlg:
                    break
            if dlg:
                break
            await page.keyboard.press('Escape')
            await _sleep(1)
        if not dlg:
            # 禁止 reload 重试：本方法在 verify 之后运行（2026-11-06 run() 重排），
            # reload 会洗掉全表已填数据——曾致 14 品提交空白表单（账面过、实际全丢）
            raise RuntimeError('「批量填充规格主图」弹窗未打开（新 UI 入口，见待攻坚）')
        try:
            return await self._sku_images_in_dialog(want)
        except BaseException:
            # 任何失败都点弹窗「取消」丢弃本次分配（2026-11-07 P0：旧实现先点确定再报
            # 「分配不全」——不全的颜色图已进表单并被随后的提交保存）
            try:
                await self._close_sku_img_dialog()
            except Exception:
                pass
            raise

    async def _close_sku_img_dialog(self) -> bool:
        """取消关闭「批量填充规格主图」弹窗（点取消/关闭 X，不删 DOM）。返回是否已关闭。"""
        page = self.page
        for _ in range(3):
            st = await page.evaluate("""
                () => { const d = [...document.querySelectorAll('.next-dialog')]
                    .find(e => e.getBoundingClientRect().height > 100 &&
                               (e.textContent || '').includes('批量填充规格主图'));
                    if (!d) return 'closed';
                    const btn = [...d.querySelectorAll('button')].find(b => b.offsetParent &&
                        (b.textContent || '').trim() === '取消');
                    const x = d.querySelector('.next-dialog-close');
                    (btn || x) ? (btn || x).click() : null;
                    return btn ? 'cancel' : (x ? 'x' : 'none'); }
            """)
            if st == 'closed':
                return True
            if st == 'none':
                await page.keyboard.press('Escape')
            await _sleep(1.2)
        self.log(2, '⚠️ 颜色图弹窗未能正常关闭')
        return False

    async def _sku_images_in_dialog(self, want: Dict[str, Path]) -> Dict[str, Any]:
        """弹窗已打开：上传 → 分配 → 全部分配成功才点确定。"""
        page = self.page
        # 2) 弹窗内 sucai-selector iframe
        sel = None
        for _ in range(10):
            await _sleep(1)
            sel = next((fr for fr in page.frames if 'sucai-selector-ng' in fr.url), None)
            if sel:
                break
        if sel is None:
            raise RuntimeError('弹窗内素材选择器 iframe 未出现')
        # 3) 上传：唯一名 {编码}_sku_{序号}.jpg（多色共图按色各自命名），分批双路投递
        import shutil
        staging = self.shot_d / 'sku_staging'
        staging.mkdir(parents=True, exist_ok=True)
        staged, name2color = [], {}
        for j, (color, src) in enumerate(want.items(), 1):
            dest = staging / image_name(self.info, 'sku', j)
            shutil.copyfile(src, dest)
            staged.append(dest)
            name2color[dest.name] = color
        all_names = [p.name for p in staged]
        # 预传（perf-plan 7.11）：台账说全在库 → 按前缀搜出来直接分配，跳过上传
        pre_ok = False
        if all_preuploaded(all_names):
            miss = await find_preuploaded_in_selector(page, sel, f'{image_code(self.info)}_sku_', all_names)
            if miss:
                self.log(2, f'SKU 图：预传台账有但选择器搜不到 {miss[:3]}，退回现场上传')
                await selector_search(page, sel, '')
            else:
                pre_ok = True
                self.log(2, f'SKU 图：已预传 {len(all_names)} 张，跳过上传直接分配')
        if not pre_ok:
            # 库内去重：已有唯一名（此前任务传过）不重传——重复上传会产生同名重复卡，
            # 干扰勾选语义（实测教训，同 fill_detail 机制）
            existing = await sel.evaluate("""
                (names) => [...document.querySelectorAll('[class*="PicList_PicturesShow_main-show"]')]
                    .filter(c => c.offsetParent)
                    .map(c => (c.querySelector('[class*="tip_title"]')?.textContent || '').trim())
                    .filter(t => names.includes(t) || names.map(x => x.replace(/\.jpg$/i, '')).includes(t))
            """, [p.name for p in staged])
            if existing:
                have = {n for n in existing} | {n.replace('.jpg', '') for n in existing}
                before = len(staged)
                staged = [p for p in staged
                          if p.name not in have and p.name.replace('.jpg', '') not in have]
                self.log(2, f'库中已有 {before - len(staged)} 个 SKU 图唯一名，跳过重传')
            CLICK_UPLOAD_JS = """
                () => { for (const b of document.querySelectorAll('button, [role="button"], span')) {
                    if (!b.offsetParent) continue;
                    if ((b.textContent || '').trim() === '本地上传') { b.click(); return true; } }
                    return false; }
            """

            async def _deliver(batch) -> bool:
                try:
                    async with page.expect_file_chooser(timeout=4000) as fc_info:
                        await sel.evaluate(CLICK_UPLOAD_JS)
                    chooser = await fc_info.value
                    await chooser.set_files([str(p) for p in batch])
                except Exception:
                    try:
                        fi = sel.locator("input[type='file']").first
                        await fi.set_input_files([str(p) for p in batch], timeout=4000)
                    except Exception:
                        return False
                for _ in range(30):
                    await _sleep(1)
                    st = await sel.evaluate(
                        "() => { const p = document.querySelector('[class*=\"UploadPanel\"]');"
                        " if (!p || !p.offsetParent) return {open: false};"
                        " const t = p.textContent || '';"
                        " return {open: true, ok: /个文件上传成功/.test(t) && !/上传中/.test(t)}; }")
                    if st.get('ok'):
                        return True
                return False

            delivered = 0
            for bi in range(0, len(staged), 5):
                batch = staged[bi:bi + 5]
                ok = False
                for _ in range(3):
                    if await _deliver(batch):
                        ok = True
                        break
                    await _sleep(2)
                if not ok:
                    raise RuntimeError(f'SKU 图批次 {bi // 5 + 1} 投递失败')
                delivered += len(batch)
            self.log(2, f'SKU 图 {delivered} 张上传成功')
            # 等网格出新名（点面板完成/重查询同详情机制）
            names = [p.name for p in staged]
            for _ in range(10):
                await sel.evaluate("""
                    () => { const p = document.querySelector('[class*="UploadPanel"]');
                        if (!p || !p.offsetParent) return;
                        for (const b of p.querySelectorAll('button')) {
                            if (b.offsetParent && (b.textContent || '').trim() === '完成' && !b.disabled) { b.click(); return; } } }
                """)
                await _sleep(2)
                hits = await sel.evaluate("""
                    (names) => [...document.querySelectorAll('[class*="PicList_PicturesShow_main-show"]')]
                        .filter(c => c.offsetParent && names.includes(
                            (c.querySelector('[class*="tip_title"]')?.textContent || '').trim())).length
                """, names)
                if hits >= len(names):
                    break
                await sel.evaluate("""
                    () => { for (const e of document.querySelectorAll('span, div')) {
                        if (!e.offsetParent || e.children.length > 0) continue;
                        if ((e.textContent || '').trim() === '全部图片') { e.click(); return; } } }
                """)
        # 4) 分配（2026-11-05 破解：locator 点击自带 hover 可动性检查——卡片的
        #    交互层悬停后才绑定，裸坐标 mouse.click 缺 hover 全部无效；色行
        #    .sku-item 按色文本过滤、图卡按唯一名 stem 过滤，各一下即中）。
        assigned = 0
        for name, color in name2color.items():
            stem = name.rsplit('.', 1)[0]
            try:
                row_loc = page.locator('.sku-item').filter(has_text=color).first
                await row_loc.scroll_into_view_if_needed()
                await row_loc.click()
                await _sleep(1.0)
                card_loc = exact_title_card(sel, stem)
                await card_loc.scroll_into_view_if_needed()
                await card_loc.click()
                await _sleep(1.5)
            except Exception as e:
                self.log(2, f'⚠️ [{color}] 分配点击失败: {type(e).__name__}')
                continue
            got = await page.evaluate("""
                (color) => { const d = [...document.querySelectorAll('.next-dialog')]
                    .find(e => (e.textContent || '').includes('批量填充规格主图'));
                    if (!d) return 0;
                    const it = [...d.querySelectorAll('.sku-item')].find(x => (x.textContent || '').includes(color));
                    return it ? it.querySelectorAll('.sku-images-area img').length : 0; }
            """, color)
            if got:
                assigned += 1
            else:
                self.log(2, f'⚠️ [{color}] 点图后未入行')
        self.log(2, f'SKU 图分配 {assigned}/{len(name2color)} 色')
        if assigned != len(name2color):
            # 不全就不确定：外层 finally 点「取消」丢弃本次分配，表单保持原样
            raise RuntimeError(f'SKU 图分配不全 {assigned}/{len(name2color)}（未点确定，已取消）')
        # 5) 外层确定 → 主表单槽位验证
        ok_btn = await page.evaluate("""
            () => { const d = [...document.querySelectorAll('.next-dialog')]
                .find(e => (e.textContent || '').includes('批量填充规格主图'));
                if (!d) return false;
                for (const b of d.querySelectorAll('button')) {
                    if (b.offsetParent && (b.textContent || '').trim() === '确定' && !b.disabled) { b.click(); return true; } }
                return false; }
        """)
        if not ok_btn:
            raise RuntimeError('SKU 图弹窗「确定」不可用')
        await _sleep(2.5)
        slots = await page.evaluate("""
            () => [...document.querySelectorAll('[class*="sell-color-option-image"]')]
                .filter(e => e.offsetParent).filter(e => e.querySelector('img')).length
        """)
        self.log(2, f'SKU 颜色图填充完成（主表单 {slots} 槽有图）')
        return {'assigned': assigned, 'colors': len(name2color),
                'want_colors': len(self.want_colors), 'slots_with_img': slots}

    async def run(self, opened: bool = False) -> Dict[str, Any]:
        """opened=True：编辑页已由调用方打开（编辑页补齐流程先填属性/详情再走 SKU），
        跳过 open_edit。"""
        self.log(0, f'{self.folder.name[:30]} ({self.item_id})' + (' [DRY]' if self.dry else ''))
        if not opened:
            await self.open_edit()
        if not self.rows:
            raise RuntimeError('源数据无 SKU')
        if self.variant == 'C':
            await self.set_props_drawer()
        else:
            if not await self.type_props('色', '主色', self.want_colors):
                raise RuntimeError('颜色打字失败')
            if not await self.type_props('码', '请选择尺码', self.want_sizes):
                raise RuntimeError('尺码打字失败')
        # 「SKU智能助手」引导弹窗在规格填好后才渲染、每次加载都出现（2026-11-09），每步前清一次
        await dismiss_guides(self.page, lambda m: self.log(2, m))
        params = await self.fill_sku_parameters()  # 新版表必填参数列：信息表值→第一个真实选项+备注
        await dismiss_guides(self.page, lambda m: self.log(2, m))
        size_tbl = await self.fill_size_table()  # 商品尺寸表必填（next-error 格）：120+10n/40+5n
        await dismiss_guides(self.page, lambda m: self.log(2, m))
        await self.fill_rows()
        ok_n, bad, miss = await self.verify_all()
        extra = self.last_table_diff['extra']
        self.log(4, f'验证 ok={ok_n} bad={len(bad)} miss={miss} extra={len(extra)}')
        if bad or miss or extra:
            await self.shot('verify_fail')
            raise RuntimeError(f'全表验证不过 bad={bad[:3]} miss={miss} extra={extra[:3]}（未提交）')
        # 颜色图放验证后：新 UI 入口不稳（内联下拉），失败不阻塞表格提交（2026-11-06 用户指示）
        sku_img = None
        self.sku_images_error = None
        try:
            sku_img = await self.fill_sku_images()
        except AttentionRequired:
            raise
        except Exception as e:
            # 用户 2026-11-06 规则：颜色图失败不阻塞表格提交——但要如实上报（run 返回
            # sku_images_error），弹窗已在 fill_sku_images 内点「取消」关闭，不删 DOM
            self.sku_images_error = f'{type(e).__name__}: {str(e)[:120]}'
            self.log(2, f'⚠️ SKU 颜色图跳过: {self.sku_images_error[:80]}')
            try:
                await self.page.keyboard.press('Escape')  # 关可能残留的内联下拉
            except Exception:
                pass
        if self.dry:
            await self.shot('dry_final')
            self.log(5, f'[dry] 不提交。ok={ok_n}')
            return {'dry': True, 'rows_ok': ok_n, 'sku_images': sku_img,
                    'sku_images_error': self.sku_images_error, 'sku_params': params, 'size_table': size_tbl,
                    'notes': list(self.notes)}
        await self.submit()
        return {'rows_ok': ok_n, 'sku_images': sku_img, 'sku_images_error': self.sku_images_error,
                'sku_params': params, 'notes': list(self.notes), 'submitted': True}


# ── 浏览器会话（async 持久 context；browser/config 出站校验 + 0700 profile） ──


instrument_timings(RealPublisher, [
    'open_publish_by_catid', 'upload_images_34', 'upload_images_11', 'upload_vertical',
    'fill_images_11', 'fill_long_image', 'fill_title', 'fill_guide_title', 'fill_attributes',
    'fill_brand', 'fill_price_stock', 'fill_logistics', 'set_warehouse', 'fill_detail',
    'fill_stock_mode', 'fix_required_fields', 'submit', '_upload_card_images', 'fill_video'])
instrument_timings(SkuFiller, [
    'run', 'open_edit', 'set_props_drawer', 'fill_rows', 'fill_sku_parameters', 'fill_size_table',
    'fill_sku_images', 'presubmit_dialogs', 'submit', 'verify_saved', 'verify_all'])


async def ensure_browser(ctx: RunContext):
    """（幂等）打开/复用系统 Chrome 持久会话；返回 (playwright, context, page)。

    存活引用放 ctx.scratch：同进程 attention 重放复用同一窗口（人工在原窗口
    处理后继续）；进程重启则全新启动（登录态落 profile 复用）。
    """
    scratch = ctx.scratch
    if scratch.get('real_browser_alive'):
        return scratch['real_pw'], scratch['real_ctx'], scratch['real_page']
    from playwright.async_api import async_playwright

    cfg = build_config(shop_id=str(ctx.inputs.get('shop') or None) or None)
    pw = await async_playwright().start()
    context = await pw.chromium.launch_persistent_context(
        user_data_dir=str(cfg.profile_dir),
        channel=cfg.channel,
        headless=cfg.headless,
        slow_mo=cfg.slow_mo_ms,
        no_viewport=True,
        args=['--start-maximized'],
        timeout=cfg.default_timeout_ms,
    )
    context.set_default_timeout(cfg.default_timeout_ms)
    page = context.pages[0] if context.pages else await context.new_page()
    scratch.update({'real_pw': pw, 'real_ctx': context, 'real_page': page,
                    'real_browser_alive': True})
    return pw, context, page


async def close_browser(ctx: RunContext) -> None:
    if not ctx.scratch.get('real_browser_alive'):
        return
    ctx.scratch['real_browser_alive'] = False
    context = ctx.scratch.pop('real_ctx', None)
    pw = ctx.scratch.pop('real_pw', None)
    ctx.scratch.pop('real_page', None)
    try:
        if context is not None:
            await context.close()
    finally:
        if pw is not None:
            await pw.stop()


# ── 发布台账（跨任务幂等：kill/崩溃后重开任务不重复发布） ───────────────────
# 桥侧崩溃任务转 failed 终态（无重试路由），"重启任务"=新建任务=新检查点目录——
# 已提交商品的去重记录必须落在任务目录之外（<data>/taobao-list-ledger.jsonl，
# scripts/batch_hlg_ledger.jsonl 的软件化）。键 = 素材根|商品文件夹名。


def ledger_path(ctx: RunContext) -> Path:
    """台账文件：<数据根>/taobao-list-ledger.jsonl（checkpoints 在 <数据根>/tasks/<id>/ 下）。"""
    if ctx.checkpoints_path is None:
        raise RuntimeError('缺少检查点路径，无法定位台账')
    return ctx.checkpoints_path.parent.parent.parent / 'taobao-list-ledger.jsonl'


def ledger_key(material_root: Path, product: str) -> str:
    return f'{material_root}|{product}'


def ledger_load(path: Path) -> Dict[str, Dict[str, Any]]:
    """读台账：key → {item_id, sku_done}。损坏行忽略（append-only，重启窗口半行不致命）。"""
    done: Dict[str, Dict[str, Any]] = {}
    if not path.is_file():
        return done
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            rec = json.loads(line)
            key = rec.get('key')
            if not key:
                continue
            prev = done.get(key) or {}
            rec.setdefault('item_id', prev.get('item_id'))
            rec['sku_done'] = bool(rec.get('sku_done')) or bool(prev.get('sku_done'))
            done[key] = rec
        except ValueError:
            continue
    return done


def ledger_append(path: Path, key: str, **rec: Any) -> None:
    """追加一行（published / sku_done 事件各追加；load 侧合并）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'key': key, **rec}, ensure_ascii=False) + '\n')


LEDGER_UNRESOLVED = ('submitting', 'unknown')  # 已点提交、结果未确认 → 禁止重发，需对账


def ledger_seed_plan(prior: Optional[Dict[str, Any]]) -> Optional[str]:
    """台账命中 → 本任务内需要预置的检查点计划：'full'（已发布+SKU 全跳）/
    'sku_only'（已发布未补 SKU：跳发布链只跑 sku）/ 'unknown'（已点提交但结果不明：
    跳过该品，去仓库对账后追加 item_id 或 status=reconciled_absent 再跑）/ None（正常跑）。"""
    if not prior:
        return None
    if prior.get('sku_done'):
        return 'full'
    if prior.get('item_id'):
        return 'sku_only'
    if prior.get('status') in LEDGER_UNRESOLVED:
        return 'unknown'
    return None


# ── 检查点整理 ─────────────────────────────────────────────────────────────


def prune_volatile_checkpoints(ctx: RunContext) -> int:
    """冷启动（新进程首轮）作废无 item_id 商品的浏览器态步骤检查点。

    open_publish/fill_form 的页面状态随进程消失——无 autofix_submit 检查点
    （未提交过）的商品必须整品重跑；已提交商品凭 item_id 续跑 sku 链，不受影响。
    只动内存列表（检查点文件保留审计轨迹）。返回作废条数。
    """
    if ctx.scratch.get('real_pruned'):
        return 0
    ctx.scratch['real_pruned'] = True
    submitted = set()
    for cp in ctx.checkpoints:
        seq = int(cp.get('seq') or 0)
        if seq >= SEQ_STRIDE and seq % SEQ_STRIDE == SUB_SUBMIT:
            submitted.add(seq // SEQ_STRIDE)
    kept, dropped = [], 0
    for cp in ctx.checkpoints:
        seq = int(cp.get('seq') or 0)
        if seq >= SEQ_STRIDE:
            idx, sub = divmod(seq, SEQ_STRIDE)
            if sub in (SUB_OPEN, SUB_FILL) and idx not in submitted:
                dropped += 1
                continue
        kept.append(cp)
    ctx._checkpoints = kept  # noqa: SLF001（同包内整理易失检查点，文件不动）
    return dropped


# ── 真实管线 ───────────────────────────────────────────────────────────────


async def run_real_pipeline(executor: Executor, ctx: RunContext) -> Dict[str, Any]:
    """真实上架管线（inputs: real=true, material_root, products?, dry?, matrix_path?, shop?,
    force?=true 忽略发布台账强制重跑——默认凭台账跳过此前任务已发布的商品）。"""
    material_root = Path(str(ctx.inputs.get('material_root') or '')).expanduser()
    if not str(ctx.inputs.get('material_root') or '').strip():
        raise RuntimeError('inputs.material_root 必填（素材根目录：单品文件夹或含商品文件夹的目录）')
    if not material_root.is_dir():
        raise RuntimeError(f'素材根目录不存在或不是目录: {material_root}')
    assert_url_allowed(PUBLISH_URL)
    assert_url_allowed(EDIT_URL.format(item_id='0'))

    matrix_path = Path(str(ctx.inputs.get('matrix_path') or '')) if ctx.inputs.get('matrix_path') \
        else default_matrix_path()
    matrix = json.loads(matrix_path.read_text(encoding='utf-8'))
    dry = bool(ctx.inputs.get('dry'))
    region = parse_region(ctx.inputs.get('ship_region'))  # 发货地设置项（A.6），默认浙江/湖州
    products_filter = [str(p) for p in ctx.inputs.get('products') or []]

    def log(msg: str) -> None:
        ctx.emit({'type': protocol.EVT_LOG, 'level': 'info', 'msg': sanitize(msg)})

    log(f"真实上架启动（{'dry 演练：跑全流程但不点最终提交' if dry else '将真实提交商品'}）"
        f' 素材根: {material_root}')

    ctx.scratch['real_failures'] = ctx.scratch.get('real_failures', [])
    dropped = prune_volatile_checkpoints(ctx)
    if dropped:
        log(f'冷启动续跑：作废 {dropped} 条未提交商品的浏览器态检查点（整品重跑，不重复提交）')

    # 步 1：素材扫描 + 矩阵匹配
    async def _scan(c: RunContext) -> Dict[str, Any]:
        return scan_products(material_root, products_filter, matrix)

    scan = await executor.run_step(ctx, 1, 'scan_products', _scan)

    # 步 2：登录态（打开持久 Chrome → 卖家页判定；login/风控 → waiting_user）
    async def _login(c: RunContext) -> Dict[str, Any]:
        pw, context, page = await ensure_browser(c)
        await page.goto(TAOBAO_SELLER_ON_SALE_URL, wait_until='domcontentloaded', timeout=30000)
        await _sleep(3)
        state = classify_page(page.url, await page.title())
        if state == 'login':
            raise AttentionRequired('login_expired',
                                    '淘宝登录态缺失：请在打开的 Chrome 窗口完成登录（含验证码），然后回到软件点「继续」')
        if state == 'risk_control':
            raise AttentionRequired('risk_control',
                                    '卖家页触发风控/验证：请在打开的 Chrome 窗口人工完成验证，然后点「继续」')
        if await page.evaluate(CAPTCHA_JS):
            raise AttentionRequired('captcha', '登录页出现验证码：请人工完成后点「继续」')
        log(f'登录态 OK（{state}）——发布将从当前窗口进行')
        return {'state': state, 'profile': str(build_config().profile_dir)}

    await executor.run_step(ctx, 2, 'ensure_login', _login)

    items: List[Dict[str, Any]] = scan['products']
    force = bool(ctx.inputs.get('force'))
    ledger = ledger_path(ctx)
    done = {} if force else ledger_load(ledger)
    try:
        for i, prod in enumerate(items, start=1):
            await _sleep(0)  # 商品边界让步：pause/cancel 命令得以生效
            base = i * SEQ_STRIDE
            name = prod['name']
            if ctx.step_completed(base + SUB_FAIL):
                log(f'商品 {i}/{len(items)} {name[:24]}：此前已失败，跳过（详见任务结果）')
                continue
            # 台账命中（此前任务已发布）：预置检查点跳过已完成链，绝不重复发布。
            # ponytail: 全局单台账文件（并发任务同根目录会交错行，load 侧 last-wins 合并可容忍）
            prior = done.get(ledger_key(material_root, name))
            plan = ledger_seed_plan(prior)
            if plan == 'unknown':
                err = '此前已点提交但结果不明：宝贝可能已在仓库，先按商家编码对账，禁止自动重发'
                if not ctx.step_completed(base + SUB_FAIL):
                    ctx.scratch['real_failures'].append(
                        {'product': name, 'step': base + SUB_SUBMIT, 'key': 'autofix_submit', 'error': err})
                    ctx.checkpoint(base + SUB_FAIL, 'product_failed', {'detail': {'error': err}})
                ctx.emit({'type': protocol.EVT_LOG, 'level': 'error',
                          'msg': sanitize(f'商品 {i}/{len(items)} {name[:24]}：{err}')})
                continue
            if plan is not None:
                seeds = [(SUB_OPEN, 'open_publish', {'ledger': True, 'item_id': prior.get('item_id', '')}),
                         (SUB_FILL, 'fill_form', {'ledger': True})]
                if plan == 'full':
                    seeds.append((SUB_SKU, 'sku_fill', {'ledger': True}))
                seeds.append((SUB_SUBMIT, 'autofix_submit', {'item_id': prior.get('item_id', '')}))
                for sub, key_, detail in seeds:
                    if not ctx.step_completed(base + sub):
                        ctx.checkpoint(base + sub, key_, {'detail': detail})
                log(f'商品 {i}/{len(items)} {name[:24]}：台账命中（'
                    f'{"已发布+SKU 完成" if plan == "full" else "已发布未补 SKU，直跳 sku_fill"}），跳过发布')
            else:
                log(f'商品 {i}/{len(items)} 开始: {prod["title"][:30]}'
                    f'（类目 {prod["category_leaf"]} / 变体 {prod["variant"]} / SKU {prod["sku_count"]}）')

            async def _run_product(c: RunContext, _base: int = base, _prod: Dict[str, Any] = prod,
                                   _i: int = i, _key: str = ledger_key(material_root, prod['name']),
                                   _ledger: Path = ledger) -> Dict[str, Any]:
                pw, context, page = await ensure_browser(c)
                folder = Path(_prod['folder'])
                cat = match_category(
                    json.loads((folder / '商品信息.json').read_text(encoding='utf-8')), matrix)
                cat_id = (cat or {}).get('cat_id') or None
                pub = RealPublisher(page, folder, c.checkpoints_path.parent, log,
                                    cat_entry=cat, dry=dry, cat_id=cat_id, region=region)

                async def _open(cc: RunContext) -> Dict[str, Any]:
                    # 数据驱动优先：矩阵 catId 直连表单（类目=源数据，不依赖 AI 识图）；
                    # 无 catId 退 AI 识图（严格匹配，无兜底盲选）
                    if pub.cat_id:
                        return await pub.open_publish_by_catid()
                    await pub.category_stage()
                    return {'form_url': 'ok'}

                async def _fill(cc: RunContext) -> Dict[str, Any]:
                    await pub.fill_title()
                    await pub.fill_images_11()
                    r_video = await pub.fill_video()
                    await pub.fill_guide_title()
                    r = await pub.fill_attributes()
                    r['price_stock'] = await pub.fill_price_stock()
                    r['logistics'] = await pub.fill_logistics()
                    await pub.set_warehouse()
                    r['detail'] = await pub.fill_detail()
                    r['video'] = r_video
                    r['notes'] = list(pub.notes)  # 非信息表来的值（推导/默认规则），检查页必看
                    return r

                async def _submit(cc: RunContext) -> Dict[str, Any]:
                    # 提交成功返回 item_id；先记台账再落检查点——进程在两写之间被杀时，
                    # 重开任务凭台账跳过该品（绝不重复发布；红线：不重试已提交）。
                    # 点击前写「提交中」，结果不明写 unknown（2026-11-07 P0）：attention
                    # 恢复后本步重放时先查台账，已点过提交就不再点。
                    now = ledger_load(_ledger).get(_key) or {}
                    if now.get('status') in LEDGER_UNRESOLVED and not now.get('item_id'):
                        raise SubmitOutcomeUnknown('此前已点提交但结果不明：先对账，禁止重发')
                    if not dry:
                        pub.before_submit_click = lambda: ledger_append(_ledger, _key, status='submitting')
                    try:
                        item_id = await pub.submit()
                    except AttentionRequired as exc:
                        if pub.submit_clicked:
                            ledger_append(_ledger, _key, status='unknown', error=f'attention:{exc.kind}')
                        raise
                    except SubmitOutcomeUnknown as exc:
                        ledger_append(_ledger, _key, status='unknown', error=str(exc)[:160])
                        raise
                    except Exception as exc:
                        # 已点提交后的其他异常也按不明处理；未点提交（预检失败等）记 fail 可重试
                        ledger_append(_ledger, _key, status='unknown' if pub.submit_clicked else 'fail',
                                      error=f'{type(exc).__name__}: {str(exc)[:140]}')
                        raise
                    if item_id:
                        ledger_append(_ledger, _key, item_id=item_id, status='published')
                    return {'item_id': item_id, 'notes': list(pub.notes)}  # 含提交前补齐登记的备注

                async def _sku(cc: RunContext) -> Dict[str, Any]:
                    sub = cc.step_detail(_base + SUB_SUBMIT) or {}
                    item_id = str(sub.get('item_id') or '')
                    if not item_id or item_id == '?':
                        if dry:
                            return {'skipped': 'dry 未提交，无 item_id，SKU 补齐跳过'}
                        raise RuntimeError('无 item_id，无法进入 SKU 补齐')
                    r = await SkuFiller(page, folder, item_id, cc.checkpoints_path.parent,
                                        log, variant=_prod['variant'], dry=dry).run()
                    if not r.get('dry'):
                        ledger_append(_ledger, _key, item_id=item_id, sku_done=True)
                    return r

                await executor.run_step(c, _base + SUB_OPEN, 'open_publish', _open)
                await executor.run_step(c, _base + SUB_FILL, 'fill_form', _fill)
                sub_detail = await executor.run_step(c, _base + SUB_SUBMIT, 'autofix_submit', _submit)
                await executor.run_step(c, _base + SUB_SKU, 'sku_fill', _sku)
                return {'item_id': (sub_detail or {}).get('item_id', '')}

            try:
                await _run_product(ctx)
                log(f'商品 {i}/{len(items)} 完成: {name[:24]}')
            except AttentionRequired:
                raise  # 人工介入不吞
            except asyncio.CancelledError:
                raise  # 取消不吞
            except StepFailed as exc:
                # 失败品：记 failures 继续 next（红线：不重试已提交、不删平台数据）。
                # 写 +99 检查点标记，resume/重放时跳过该品（不反复撞同一失败）。
                err = f'{exc.key}: {exc.cause}'[:200]
                ctx.scratch['real_failures'].append(
                    {'product': name, 'step': exc.seq, 'key': exc.key, 'error': err})
                ctx.checkpoint(base + SUB_FAIL, 'product_failed', {'detail': {'error': err}})
                ctx.emit({'type': protocol.EVT_LOG, 'level': 'error',
                          'msg': sanitize(f'商品 {i} {name[:24]} 失败（跳过继续）: {err}')})
                try:  # 清理残留弹层，避免污染下一品
                    page = ctx.scratch.get('real_page')
                    if page is not None:
                        await page.evaluate(
                            "() => document.querySelectorAll('.next-overlay-backdrop, .next-overlay-wrapper.opened')"
                            '.forEach(e => e.remove())')
                except Exception:
                    pass
                await _sleep(5)
    finally:
        await close_browser(ctx)

    # 末步：汇总（从检查点回放，resume 后仍准确）
    async def _writeback(c: RunContext) -> Dict[str, Any]:
        results: List[Dict[str, Any]] = []
        for i, prod in enumerate(items, start=1):
            base = i * SEQ_STRIDE
            sub = c.step_detail(base + SUB_SUBMIT) or {}
            sku = c.step_detail(base + SUB_SKU) or {}
            failed = c.step_detail(base + SUB_FAIL)
            if failed:
                status = 'failed'
            elif dry:
                status = 'dry'
            elif sub.get('item_id'):
                status = 'success'
            else:
                status = 'incomplete'
            results.append({
                'product': prod['name'], 'title': prod['title'], 'variant': prod['variant'],
                'category_leaf': prod['category_leaf'], 'item_id': sub.get('item_id') or '',
                'sku': {'rows_ok': sku.get('rows_ok'), 'submitted': sku.get('submitted', False)},
                'status': status,
                'error': (failed or {}).get('error', ''),
            })
        ok = sum(1 for r in results if r['status'] == 'success')
        return {
            'dry_run': False,
            'real': True,
            'dry': dry,
            'task_type': 'taobao_list',
            'material_root': str(material_root),
            'matrix_path': str(matrix_path),
            'total': len(results),
            'success_count': ok,
            'failed_count': sum(1 for r in results if r['status'] == 'failed'),
            'items': results,
            'skipped_folders': scan.get('skipped') or [],
            'shots_dir': str(ctx.checkpoints_path.parent / 'shots') if ctx.checkpoints_path else None,
            'note': ('真实演练（dry）：完整走发布与 SKU 流程但不点最终提交按钮'
                     if dry else '真实上架：已提交至店铺仓库（放入仓库 + SKU 补齐提交）'),
        }

    return await executor.run_step(ctx, (len(items) + 1) * SEQ_STRIDE + 1, 'writeback', _writeback)


__all__ = [
    'RealPublisher', 'SkuFiller', 'run_real_pipeline', 'scan_products', 'parse_attrs', 'parse_skus',
    'source_attrs_missing', 'SKIP_NO_ATTRS', 'video_skip_reason',
    'match_category', 'inject_required_defaults', 'build_leaf_map', 'default_matrix_path',
    'prune_volatile_checkpoints', 'ensure_browser', 'close_browser', 'truncate_width',
    'ledger_path', 'ledger_key', 'ledger_load', 'ledger_append', 'ledger_seed_plan',
    'LEDGER_UNRESOLVED', 'SubmitOutcomeUnknown', 'guard_page', 'read_stock_mode', 'diff_sku_rows',
    'DEFAULT_REGION', 'BRAND_PRIMARY', 'BRAND_FALLBACK', 'BRAND_NO_BRAND', 'BRAND_FALLBACKS', 'BRAND_PRIMARY_RE', 'MAX_MAIN_IMAGES', 'MAX_DETAIL_IMAGES', 'sku_image_map', 'upload_manifest', 'make_note', 'parse_sku_prices',
    'same_price', 'sku_row_matches', 'sku_stock_total', 'parse_tag_price', 'parse_region', 'expected_image_count',
    'PUBLISH_URL', 'EDIT_URL', 'REGION', 'SEQ_STRIDE', 'SUB_OPEN', 'SUB_FILL', 'SUB_SUBMIT', 'SUB_SKU', 'SUB_FAIL',
]
