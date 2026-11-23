"""主图视频素材（2026-11-10 用户定）：源表「新版视频1」列 → 素材目录/视频.mp4 → 发布页「商品视频」。

用户定的规则：
- 视频只取源表「新版视频1」列（按表头名找列，不写死 CC），且必须和链接一一对应：
  按 商品信息.json 的 product_id（= 源表 A 列宝贝ID）找素材目录，不按标题猜。
- 源表这个链接没有视频 → 不加视频，照常发布；有视频但素材不合规 → **整个链接不发**，交人工。
- 素材原样上传，不剪辑、不转码。
- 上传路线：先预传到素材库，发布时在「商品视频」选择器里按名字点取（同图片）。

平台要求（2026-11-10 真页探查，发布表单 #sell-field-auctionVideos「商品视频」）：
  时长 5 秒–5 分钟；宽高比 1:1、3:4、9:16；像素不低于 720p；格式 mp4/mkv/mov；最多 5 个。
本模块只做纯逻辑（解析 mp4 头、检查、命名），不碰网络和浏览器，Windows 上也不依赖 ffprobe。
"""
from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

VIDEO_FILE = '视频.mp4'
SOURCE_COLUMN = '新版视频1'

MIN_SECONDS = 5.0
MAX_SECONDS = 300.0
MIN_SHORT_SIDE = 720
# 允许的宽高比（宽:高）。720×960=3:4；按 ±2% 容差认，防 834×1112 这类取整误差
ALLOWED_RATIOS = {'1:1': 1.0, '3:4': 3 / 4, '9:16': 9 / 16}
RATIO_TOLERANCE = 0.02


# 视频库标题只留文件名前 20 个字符（11-10 真传：q530979p_video_01.mp4 → 「q530979p_video_01.mp」）
LIBRARY_TITLE_LEN = 20


def video_name(info: Dict[str, Any], idx: int = 1) -> str:
    """素材库里的唯一名：{编码}_video_{NN}.mp4（编码规则同图片 image_code）。
    去掉 .mp4 后必须 ≤ 20 字，否则库里截断后序号丢失、不同视频撞名 → 直接报错，不悄悄截。"""
    from task_runner.executors.taobao_list_real import image_code
    stem = f'{image_code(info)}_video_{idx:02d}'
    if len(stem) > LIBRARY_TITLE_LEN:
        raise ValueError(f'视频名 {stem} 超过 {LIBRARY_TITLE_LEN} 字，视频库会截断，换短编码')
    return stem + '.mp4'


def library_title_matches(title: str, name: str) -> bool:
    """选择器卡片标题（库里截断到 20 字）是否就是这个视频名。"""
    return (title or '').strip()[:LIBRARY_TITLE_LEN] == name[:LIBRARY_TITLE_LEN]


# ── mp4 头解析（只读 moov 里的 mvhd / tkhd / hdlr，不解码）─────────────────────

_CONTAINERS = {b'moov', b'trak', b'mdia', b'edts', b'minf', b'stbl'}


def _boxes(buf: bytes, start: int = 0, end: Optional[int] = None):
    end = len(buf) if end is None else end
    i = start
    while i + 8 <= end:
        size, kind = struct.unpack('>I4s', buf[i:i + 8])
        hdr = 8
        if size == 1:
            if i + 16 > end:
                return
            size = struct.unpack('>Q', buf[i + 8:i + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - i
        if size < hdr or i + size > end:
            return
        yield kind, i + hdr, i + size
        i += size


def _read_moov(path: Path) -> Optional[bytes]:
    """顶层逐个 box 跳读，只把 moov 读进内存（moov 在文件头或尾都行）。"""
    with open(path, 'rb') as f:
        f.seek(0, 2)
        total = f.tell()
        pos = 0
        while pos + 8 <= total:
            f.seek(pos)
            head = f.read(16)
            size, kind = struct.unpack('>I4s', head[:8])
            hdr = 8
            if size == 1:
                size = struct.unpack('>Q', head[8:16])[0]
                hdr = 16
            elif size == 0:
                size = total - pos
            if size < hdr:
                return None
            if kind == b'moov':
                f.seek(pos)
                return f.read(size)
            pos += size
    return None


def _fix16(v: int) -> float:
    if v >= 1 << 31:
        v -= 1 << 32
    return v / 65536.0


def parse_mp4(path: Path) -> Dict[str, Any]:
    """→ {container, duration, width, height}；解析不了的字段为 None。
    width/height 已按 tkhd 旋转矩阵换算成显示方向（手机竖拍常见 90° 旋转）。"""
    out: Dict[str, Any] = {'container': None, 'duration': None, 'width': None, 'height': None}
    with open(path, 'rb') as f:
        head = f.read(12)
    if len(head) >= 12 and head[4:8] == b'ftyp':
        brand = head[8:12]
        out['container'] = 'mov' if brand == b'qt  ' else 'mp4'
    else:
        return out
    moov = _read_moov(path)
    if not moov:
        return out

    def walk(s: int, e: int, track: Dict[str, Any], tracks: List[Dict[str, Any]]):
        for kind, b, end in _boxes(moov, s, e):
            if kind == b'mvhd':
                ver = moov[b]
                if ver == 1:
                    ts, dur = struct.unpack('>IQ', moov[b + 20:b + 32])
                else:
                    ts, dur = struct.unpack('>II', moov[b + 12:b + 20])
                if ts:
                    out['duration'] = round(dur / ts, 3)
            elif kind == b'trak':
                t: Dict[str, Any] = {}
                walk(b, end, t, tracks)
                tracks.append(t)
            elif kind == b'tkhd':
                # tkhd（ISO 14496-12）：v0 matrix 在 +40、宽高在 +76；v1 时间字段 64 位，各后移 12
                mat_at = b + (52 if moov[b] == 1 else 40)
                a, _b, _u, _c, d = struct.unpack('>iiiii', moov[mat_at:mat_at + 20])
                w, h = struct.unpack('>II', moov[mat_at + 36:mat_at + 44])
                track['w'], track['h'] = round(_fix16(w)), round(_fix16(h))
                track['rot90'] = (a == 0 and d == 0)
            elif kind == b'hdlr':
                track['handler'] = moov[b + 8:b + 12]
            elif kind in _CONTAINERS:
                walk(b, end, track, tracks)

    tracks: List[Dict[str, Any]] = []
    for kind, b, end in _boxes(moov, 0, len(moov)):
        if kind == b'moov':
            walk(b, end, {}, tracks)
    vids = [t for t in tracks if t.get('handler') == b'vide' and t.get('w')]
    if vids:
        t = vids[0]
        w, h = t['w'], t['h']
        if t.get('rot90'):
            w, h = h, w
        out['width'], out['height'] = w, h
    return out


def ratio_label(width: int, height: int) -> Optional[str]:
    if not width or not height:
        return None
    r = width / height
    for name, want in ALLOWED_RATIOS.items():
        if abs(r - want) / want <= RATIO_TOLERANCE:
            return name
    return None


def video_problems(meta: Dict[str, Any]) -> List[str]:
    """按平台要求检查（parse_mp4 的结果）；返回问题列表，空 = 合规。"""
    probs: List[str] = []
    if meta.get('container') not in ('mp4', 'mov'):
        return ['不是 mp4/mov 文件（文件头不对，可能下载坏了）']
    dur = meta.get('duration')
    if dur is None:
        probs.append('读不出时长')
    elif dur < MIN_SECONDS:
        probs.append(f'时长 {dur:.1f} 秒，短于 {MIN_SECONDS:.0f} 秒')
    elif dur > MAX_SECONDS:
        probs.append(f'时长 {dur:.1f} 秒，超过 5 分钟')
    w, h = meta.get('width'), meta.get('height')
    if not w or not h:
        probs.append('读不出画面尺寸')
    else:
        if ratio_label(w, h) is None:
            probs.append(f'宽高比 {w}×{h} 不是 1:1 / 3:4 / 9:16')
        if min(w, h) < MIN_SHORT_SIDE:
            probs.append(f'清晰度 {w}×{h} 低于 720p')
    return probs


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def video_status(folder: Path, info: Dict[str, Any]) -> Tuple[str, str]:
    """发布前判定（publish / preupload / 名单脚本共用）：
      ('none', '')        源表没视频 → 不加视频，照常发
      ('ok', '')          有视频且合规 → 发布时带上
      ('blocked', 原因)   源表有视频但缺文件/不合规/没核对 → 整个链接不发（用户定）
    依据 商品信息.json 的 video 字段（collect_video.py 写入）。"""
    v = info.get('video')
    if not v or not v.get('url'):
        return 'none', ''
    if str(v.get('source_pid') or '') != str(info.get('product_id') or ''):
        return 'blocked', '视频记录的宝贝ID和本链接对不上'
    p = folder / VIDEO_FILE
    if not p.is_file():
        return 'blocked', '源表有视频，但素材里没有视频.mp4（先跑 collect_video.py）'
    if v.get('size') and p.stat().st_size != v['size']:
        return 'blocked', '视频.mp4 和下载记录的大小不一致（文件被换过？重跑 collect_video.py）'
    if v.get('problems'):
        return 'blocked', '视频不合规：' + '；'.join(v['problems'])
    return 'ok', ''


# ═════════ 浏览器：发布/编辑页「商品视频」块 + 视频选择器（2026-11-10 真页探查/真传）═════════
# 选择器每次打开、每次搜索都请求视频列表接口——节奏同图片选择器（见 taobao_list_real.selector_search），
# 不压缩等待；出现风控层只停不绕。

VIDEO_BLOCK = '#sell-field-auctionVideos'
SELECTOR_FRAME = 'videoSelector.htm'
VIDEO_SEARCH = 'input[placeholder*="搜索视频名称"]'
PUBLISH_API = 'mtop.taobao.seller.content.video.publish'
SKIP_VIDEO_BLOCKED = '源表有主图视频但不能用（{why}），整个链接不发（用户 11-10 定）'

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

# 卡片：.VideoList--videoItem--*（类名带哈希后缀，按前缀认）；标题 .VideoList--card-title--*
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

CONFIRM_COUNT_JS = r"""() => {
    const b = [...document.querySelectorAll('button')].find(x => /确认上传/.test(x.textContent || ''));
    if (!b) return null;
    const m = (b.textContent || '').match(/\(\s*(\d+)\s*\)/);
    return {n: m ? +m[1] : 0, disabled: b.disabled || /disabled/.test(String(b.className))};
}"""


def pick_card(cards: List[Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    """搜索结果里第一张标题对得上的卡（库里可能有同名重复条目，11-10 实测 1 次上传出 2 条；取第一张）。"""
    return next((c for c in cards if library_title_matches(c.get('title') or '', name)), None)


async def _nap(a: float, b: float) -> None:
    import random
    from task_runner.executors.taobao_list_real import _sleep
    await _sleep(random.uniform(a, b))


async def _risk_stop(page, where: str) -> None:
    from task_runner.executors.taobao_list_real import AttentionRequired, risk_widget_visible
    hit = await risk_widget_visible(page)
    if hit:
        raise AttentionRequired('captcha', f'[商品视频] {where}时出现验证/风控层（{hit}）：请人工处理后再继续，不要绕过')


async def block_state(page) -> Optional[Dict[str, Any]]:
    return await page.evaluate(BLOCK_STATE_JS)


def selector_frame(page):
    return next((fr for fr in page.frames if SELECTOR_FRAME in fr.url), None)


async def open_selector(page):
    """悬停 + 点「商品视频」空槽 → 等视频选择器 iframe。打不开返回 None。"""
    from task_runner.executors.taobao_list_real import _sleep
    xy = await page.evaluate(EMPTY_SLOT_XY_JS)
    if not xy:
        return None
    await _sleep(0.8)
    xy = await page.evaluate(EMPTY_SLOT_XY_JS)
    await page.mouse.move(xy['x'], xy['y'], steps=8)
    await _nap(0.8, 1.5)
    await page.mouse.click(xy['x'], xy['y'])
    for _ in range(15):
        await _sleep(1)
        sel = selector_frame(page)
        if sel:
            await _nap(3, 4.5)              # 列表接口回来、网格渲染完
            await _risk_stop(page, '打开视频选择器')
            return sel
    return None


async def selector_frame_xy(page, sel, x: float, y: float) -> Tuple[float, float]:
    """iframe 内坐标 → 页面坐标。"""
    fe = await sel.frame_element()
    bx = await fe.bounding_box()
    return bx['x'] + x, bx['y'] + y


async def search(page, sel, word: str) -> List[Dict[str, Any]]:
    """选择器里按名字搜一次（慢、像人），返回可见卡片。"""
    await _risk_stop(page, '搜索视频')
    box = sel.locator(VIDEO_SEARCH).first
    await _nap(1.0, 2.5)
    await box.click()
    await page.keyboard.press('ControlOrMeta+a')
    await page.keyboard.press('Backspace')
    import random
    await page.keyboard.type(word, delay=random.randint(70, 130))
    await _nap(0.3, 0.8)
    await page.keyboard.press('Enter')
    await _nap(3.5, 5)
    await _risk_stop(page, '搜索视频')
    return await sel.evaluate(CARDS_JS)


async def upload(page, sel, path: Path, timeout: float = 300) -> Dict[str, Any]:
    """选择器「本地上传」：放文件 → 等 video.publish 接口成功 → 点「完成」回列表。
    返回 {'ok': bool, 'contentId': …, 'seconds': …, 'reason': …}。"""
    import time
    from task_runner.executors.taobao_list_real import _sleep
    got: Dict[str, Any] = {}

    async def on_resp(r):
        if PUBLISH_API in r.url:
            try:
                got['body'] = await r.text()
            except Exception as e:  # noqa: BLE001
                got['body'] = f'读响应失败 {e}'
    handler = lambda r: __import__('asyncio').ensure_future(on_resp(r))  # noqa: E731
    page.on('response', handler)
    t0 = time.time()
    try:
        await sel.locator('input[type=file]').first.set_input_files(str(path))
        while time.time() - t0 < timeout:
            await _sleep(2)
            await _risk_stop(page, '上传视频')
            if 'body' in got:
                break
            txt = await sel.evaluate("() => (document.body.innerText || '')")
            if '上传失败' in txt or '发布失败' in txt:
                return {'ok': False, 'reason': '选择器显示上传/发布失败', 'seconds': round(time.time() - t0)}
    finally:
        page.remove_listener('response', handler)
    body = got.get('body') or ''
    ok = 'SUCCESS' in body
    cid = None
    try:
        cid = json.loads(body).get('data', {}).get('contentId')
    except ValueError:
        pass
    await _nap(1.5, 3)
    done = sel.get_by_role('button', name='完成')
    if await done.count():
        await done.first.hover()
        await _nap(0.5, 1.0)
        await done.first.click()
        await _nap(2.5, 4)
    return {'ok': ok, 'contentId': cid, 'seconds': round(time.time() - t0),
            'reason': '' if ok else (body[:120] or f'{timeout:.0f}s 内没等到发布结果')}


async def choose(page, sel, card: Dict[str, Any]) -> bool:
    """点选一张卡 → 「确认上传(1)」→ 点确认 → 等选择器关、块里出现视频。"""
    from task_runner.executors.taobao_list_real import _sleep
    x, y = await selector_frame_xy(page, sel, card['x'], card['y'])
    await page.mouse.move(x, y, steps=10)
    await _nap(0.8, 1.4)
    await page.mouse.click(x, y)
    await _nap(1.0, 1.8)
    cnt = await sel.evaluate(CONFIRM_COUNT_JS)
    if not cnt or cnt['n'] != 1:
        return False
    btn = sel.get_by_role('button', name=__import__('re').compile('确认上传'))
    await btn.first.hover()
    await _nap(0.5, 1.0)
    await btn.first.click()
    for _ in range(20):
        await _sleep(1)
        st = await block_state(page)
        if st and st['filled'] >= 1 and not selector_frame(page):
            return True
    st = await block_state(page)
    return bool(st and st['filled'] >= 1)


KIND_SELECT_XY_JS = r"""() => {
    const w = document.querySelector('#sell-field-auctionVideos');
    const s = w && [...w.querySelectorAll('.next-select')].find(e => e.offsetParent);
    if (!s) return null;
    s.scrollIntoView({block: 'center'});
    const r = s.getBoundingClientRect();
    return {x: r.x + r.width / 2, y: r.y + r.height / 2, text: (s.innerText || '').trim()};
}"""

KIND_OPTIONS_JS = r"""() => [...document.querySelectorAll('.next-overlay-wrapper.opened [role="option"], .next-overlay-wrapper.opened .next-menu-item')]
    .filter(e => e.offsetParent).map(e => {
        const r = e.getBoundingClientRect();
        return {text: (e.innerText || '').trim(), x: r.x + r.width / 2, y: r.y + r.height / 2};
    })"""


async def set_kind(page, kind: str) -> Dict[str, Any]:
    """视频下面的类型下拉（默认「宝贝讲解」）选成源表「新版视频1类型」。返回 {'ok', 'options', 'now'}。"""
    from task_runner.executors.taobao_list_real import _sleep
    xy = await page.evaluate(KIND_SELECT_XY_JS)
    if not xy:
        return {'ok': False, 'reason': '视频下面没有类型下拉'}
    if xy['text'] == kind:
        return {'ok': True, 'now': kind}
    await _sleep(0.6)
    xy = await page.evaluate(KIND_SELECT_XY_JS)
    await page.mouse.move(xy['x'], xy['y'], steps=6)
    await _nap(0.5, 1.0)
    await page.mouse.click(xy['x'], xy['y'])
    await _nap(1.0, 1.6)
    opts = await page.evaluate(KIND_OPTIONS_JS)
    hit = next((o for o in opts if o['text'] == kind), None)
    if not hit:
        await page.keyboard.press('Escape')
        return {'ok': False, 'options': [o['text'] for o in opts], 'reason': f'下拉里没有「{kind}」'}
    await page.mouse.move(hit['x'], hit['y'], steps=5)
    await _nap(0.4, 0.8)
    await page.mouse.click(hit['x'], hit['y'])
    await _nap(1.0, 1.5)
    now = (await page.evaluate(KIND_SELECT_XY_JS) or {}).get('text')
    return {'ok': now == kind, 'now': now, 'options': [o['text'] for o in opts]}


async def close_selector(page) -> None:
    sel = selector_frame(page)
    if not sel:
        return
    try:
        await page.keyboard.press('Escape')
        await _nap(1, 2)
        if selector_frame(page):
            x = page.locator('.next-dialog .next-dialog-close:visible').last
            if await x.count():
                await x.click()
                await _nap(1, 2)
    except Exception:  # noqa: BLE001
        pass


async def fill_video(page, folder: Path, info: Dict[str, Any], staging: Path,
                     log: Callable[[str], None]) -> Dict[str, Any]:
    """发布/编辑页填主图视频（用户 11-10 定的规则见模块头）。
    源表没视频 → 不动；块里已有视频 → 不动（编辑补齐不重复加）；否则选择器里按名字搜：
    有就点取第一张，没有就本地上传后再搜、再点取。填不上 → 抛错（不带视频发布 = 违背一一对应）。"""
    import shutil
    from task_runner.executors.taobao_list_real import _sleep
    st, why = video_status(folder, info)
    if st == 'none':
        return {'video': 'none'}
    if st == 'blocked':
        raise RuntimeError(SKIP_VIDEO_BLOCKED.format(why=why))
    name = video_name(info)
    state = None
    for _ in range(10):
        state = await block_state(page)
        if state and state['slots']:
            break
        await _sleep(1)
    if not state:
        raise RuntimeError('[商品视频] 页面上没有「商品视频」块（#sell-field-auctionVideos）')
    if state['filled'] >= 1:
        log(f'[商品视频] 已有 {state["filled"]} 个视频，不动')
        return {'video': 'kept', 'filled': state['filled']}
    sel = await open_selector(page)
    if sel is None:
        raise RuntimeError('[商品视频] 视频选择器没打开')
    uploaded = None
    try:
        stem = name.rsplit('.', 1)[0]
        card = pick_card(await search(page, sel, stem), name)
        if card is None:
            staging.mkdir(parents=True, exist_ok=True)
            dest = staging / name
            shutil.copyfile(folder / VIDEO_FILE, dest)          # 只改名，内容不动
            log(f'[商品视频] 库里没有 {name}，现场上传…')
            uploaded = await upload(page, sel, dest)
            if not uploaded['ok']:
                raise RuntimeError(f"[商品视频] 上传没成功：{uploaded['reason']}")
            log(f"[商品视频] 已上传（{uploaded['seconds']}s，contentId {uploaded['contentId']}）")
            await _nap(2, 4)
            card = pick_card(await search(page, sel, stem), name)
            if card is None:
                raise RuntimeError(f'[商品视频] 上传成功但搜不到 {name}')
        if not await choose(page, sel, card):
            raise RuntimeError(f'[商品视频] 点选 {name} 后块里没出现视频')
    finally:
        await close_selector(page)
    state = await block_state(page)
    log(f'[商品视频] 已填 {name}（块里 {state["filled"] if state else "?"} 个）')
    out: Dict[str, Any] = {'video': 'filled', 'name': name, 'uploaded': uploaded}
    kind = str((info.get('video') or {}).get('kind') or '')
    if kind:
        k = await set_kind(page, kind)
        out['kind'] = k
        log(f"[商品视频] 类型 → {k.get('now')}" if k['ok'] else f"[商品视频] 类型没设成「{kind}」：{k.get('reason') or k}")
    return out
