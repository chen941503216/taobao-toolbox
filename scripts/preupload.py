"""预传图：发布前把一批品的全部图片原样传进图片空间「自动上架」文件夹（perf-plan 7.7–7.9）。

用法（在仓库根目录，用 .venv/bin/python）：
  scripts/preupload.py --names 奶糖裤 威化          # 名称片段，每个须唯一命中素材目录
  scripts/preupload.py --publish-names             # 用 publish_real.py 里的 NAMES（这一批要发的品）
  scripts/preupload.py --names 奶糖裤 --plan       # 只列要传什么，不开浏览器

规则（用户 2026-11-07 定）：
- 素材原样上传，只改文件名（{商家编码首段}_{m34|m11|long|sku|detail}_{NN}.jpg），不做任何处理。
- 每品一次放入上传弹窗；逐张以 upload.api 响应为准记台账（fileName/fileId/url）。
- 没确认成功的（被拒 PICTURE_NOT_SAFE / 被前端取消 / 无响应）：先在素材中心按名字查，在库就补记；
  不在才重传。最多重传 2 轮，仍缺 → 该品记 rejected/fail，写备注并跳过这个链接。
- 断点续传：台账里已成功且 md5 相同的名字跳过。同名但 md5 变了 → 该品记 conflict，不传，交人工。
- 操作要慢、像人：鼠标移动 + 随机停顿，品与品之间随机停 5–15s；出现人机验证立即整批停（退出码 3）。

台账：scripts/preupload_ledger.jsonl（追加写）。type=file 每张图一行；type=product 每品每次一行。
"""
from __future__ import annotations

import argparse
import os
import tempfile
import ast
import asyncio
import hashlib
import json
import random
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[1]
for _p in (REPO / 'services' / 'task-runner', REPO / 'services',
           REPO / 'packages' / 'contracts' / 'python'):
    sys.path.insert(0, str(_p))

from task_runner.executors.taobao_list_real import (  # noqa: E402
    image_code, source_attrs_missing, upload_manifest, video_skip_reason)

MATERIAL = Path(os.environ.get('MATERIAL_ROOT') or Path.home() / 'Downloads' / '素材412')
LEDGER = Path(os.environ.get('PREUPLOAD_LEDGER') or REPO / 'scripts' / 'preupload_ledger.jsonl')  # 没切换的机器指向旧仓库台账
STAGING = (Path(tempfile.gettempdir()) / 'preupload-staging')
CDP = 'http://127.0.0.1:19222'
SUCAI_URL = 'https://myseller.taobao.com/home.htm/sucai-tu/home'
FOLDER_NAME = '自动上架'
MAX_RETRY_ROUNDS = 2          # 首轮之外最多再传 2 轮（用户定：重传 2 次仍被拒 → 跳过链接）
REJECT_CODE = 'PICTURE_NOT_SAFE'


# ── 纯逻辑（单测覆盖）────────────────────────────────────────────────────────

def now() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def md5_of(path: Path) -> str:
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def load_ledger(path: Path = LEDGER) -> Dict[str, Dict[str, Any]]:
    """{图片名: 最近一条成功记录}（只收 type=file 且 status=ok）。坏行跳过。"""
    ok: Dict[str, Dict[str, Any]] = {}
    if not path.is_file():
        return ok
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get('type') == 'file' and rec.get('status') == 'ok' and rec.get('name'):
            ok[rec['name']] = rec
    return ok


def append_ledger(rec: Dict[str, Any], path: Path = LEDGER) -> None:
    rec.setdefault('ts', now())
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def plan_product(folder: Path, done: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """一个品的上传计划：全部图、要传的、已在库的、md5 冲突的、素材问题。"""
    info = json.loads((folder / '商品信息.json').read_text(encoding='utf-8'))
    man = upload_manifest(folder, info)
    todo, have, conflicts = [], [], []
    for it in man['items']:
        it = dict(it, md5=md5_of(it['src']), size=it['src'].stat().st_size)
        prev = done.get(it['name'])
        if prev is None:
            todo.append(it)
        elif prev.get('md5') == it['md5']:
            have.append(it)
        else:
            conflicts.append(it)
    return {'folder': folder, 'product': folder.name, 'code': image_code(info),
            'items': [dict(i) for i in man['items']], 'todo': todo, 'have': have,
            'conflicts': conflicts, 'problems': man['problems']}


def attribute_responses(names: List[str], events: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """把本轮 upload.api 请求结果归到文件名上。

    弹窗按放入顺序逐张发请求（实测第 i 个请求 = 第 i 个文件，失败后才出现两两并发），
    成功响应自带 fileName——以它为准；没有 fileName 的（被拒/取消/无响应）按顺序归位。
    返回 {name: {'status': ok|rejected|unconfirmed, ...}}；没归到的名字一律 unconfirmed。"""
    out: Dict[str, Dict[str, Any]] = {}
    for i, ev in enumerate(events):
        body = parse_body(ev.get('body'))
        obj = (body or {}).get('object') or {}
        if body and body.get('success') and obj.get('fileName') in names:
            out[obj['fileName']] = {'status': 'ok', 'fileId': obj.get('fileId'), 'url': obj.get('url'),
                                    'folderId': obj.get('folderId'), 'pix': obj.get('pix'), 'via': 'response'}
            continue
        if i >= len(names) or names[i] in out:
            continue
        if body and body.get('errorCode') == REJECT_CODE:
            out[names[i]] = {'status': 'rejected', 'reason': f"{REJECT_CODE} {body.get('message', '')}".strip()}
        else:
            why = ev.get('failure') or (body or {}).get('errorCode') or (body or {}).get('message') or '无响应'
            out[names[i]] = {'status': 'unconfirmed', 'reason': str(why)[:80]}
    for n in names:
        out.setdefault(n, {'status': 'unconfirmed', 'reason': '无请求'})
    return out


def parse_body(text: Optional[str]) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    try:
        v = json.loads(text)
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def product_verdict(missing: Dict[str, str]) -> Tuple[str, str]:
    """重传轮次用完后仍缺的名字 → (品状态, 备注)。有被拒的记 rejected，否则 fail。"""
    if not missing:
        return 'ready', ''
    rejected = [n for n, why in missing.items() if why.startswith(REJECT_CODE)]
    status = 'rejected' if rejected else 'fail'
    head = '平台拒收' if rejected else '没传上'
    note = f"{head} {len(missing)} 张，跳过该链接：" + '、'.join(sorted(missing)[:6]) + ('…' if len(missing) > 6 else '')
    return status, note


def names_in_text(text: str, code: str) -> List[str]:
    """从页面文字里捞本品的唯一名（素材中心网格/搜索结果）。"""
    return sorted(set(re.findall(re.escape(code) + r'_(?:m34|m11|long|sku|detail)_\d{2,3}\.jpg', text or '')))


def resolve_folders(frags: Iterable[str], material: Path = MATERIAL) -> List[Path]:
    """名称片段 → 素材目录；每个片段须唯一命中（同 pipeline.py reconcile）。"""
    dirs = [d for d in material.iterdir() if (d / '商品信息.json').is_file()]
    out = []
    for frag in frags:
        hits = [d for d in dirs if frag in d.name]
        if len(hits) != 1:
            raise SystemExit(f'名称片段「{frag}」命中 {len(hits)} 个品，需唯一：{[h.name[:30] for h in hits[:5]]}')
        out.append(hits[0])
    return out


def publish_names(path: Path = REPO / 'scripts' / 'publish_real.py') -> List[str]:
    """读 publish_real.py 的 NAMES（只解析不执行）。"""
    for node in ast.parse(path.read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Assign) and any(getattr(t, 'id', '') == 'NAMES' for t in node.targets):
            return list(ast.literal_eval(node.value))
    raise SystemExit('publish_real.py 里没找到 NAMES')


# ── 浏览器（慢、像人）──────────────────────────────────────────────────────

CAPTCHA_JS = "() => !!document.querySelector('.baxia-dialog, .baxia-dialog-mask, #baxia-dialog-content')"


class CaptchaStop(RuntimeError):
    pass


def nap(a: float, b: float):
    return asyncio.sleep(random.uniform(a, b))


class Uploader:
    def __init__(self, page, log):
        self.page, self.log = page, log
        self.events: List[Dict[str, Any]] = []
        self.listening = False
        page.on('request', self._on_req)
        page.on('requestfinished', lambda r: asyncio.ensure_future(self._on_done(r)))
        page.on('requestfailed', self._on_fail)

    # 只记本轮 upload.api
    def _on_req(self, r):
        if self.listening and r.method == 'POST' and 'stream-upload.taobao.com/api/upload.api' in r.url:
            self.events.append({'req': r, 'folderId': (re.search(r'folderId=(\d+)', r.url) or [None, None])[1]})

    async def _on_done(self, r):
        for ev in self.events:
            if ev['req'] is r:
                try:
                    resp = await r.response()
                    ev['status'] = resp.status if resp else None
                    ev['body'] = await resp.text() if resp else None
                except Exception as e:  # noqa: BLE001
                    ev['failure'] = f'读响应失败 {e}'[:80]
                ev['done'] = True

    def _on_fail(self, r):
        for ev in self.events:
            if ev['req'] is r:
                ev['failure'] = r.failure or 'failed'
                ev['done'] = True

    async def guard(self, where: str):
        if await self.page.evaluate(CAPTCHA_JS):
            await self.page.screenshot(path=str(STAGING / f'captcha_{int(time.time())}.png'))
            raise CaptchaStop(f'出现人机验证（{where}），整批停下，请人工处理后重跑')

    async def click(self, loc):
        bx = await loc.bounding_box()
        if not bx:
            await loc.scroll_into_view_if_needed()
            bx = await loc.bounding_box()
        await self.page.mouse.move(bx['x'] + bx['width'] / 2 + random.uniform(-4, 4),
                                   bx['y'] + bx['height'] / 2 + random.uniform(-3, 3), steps=random.randint(8, 16))
        await nap(0.3, 0.9)
        await loc.click()

    async def open_home(self):
        for attempt in range(3):
            try:
                await self.page.goto(SUCAI_URL, wait_until='domcontentloaded', timeout=45000)
                break
            except Exception as e:  # noqa: BLE001
                self.log(f'  素材中心打开失败（{type(e).__name__}），{30 * (attempt + 1)}s 后重试')
                await asyncio.sleep(30 * (attempt + 1))
        else:
            raise RuntimeError('素材中心连续 3 次打不开（网络？）')
        await nap(7, 11)
        await self.guard('打开素材中心')

    async def close_dialogs(self):
        for _ in range(3):
            x = self.page.locator('.next-dialog .next-dialog-close:visible').first
            if not await x.count():
                return
            await self.click(x)
            await nap(1, 2)

    async def upload_round(self, files: List[Path]) -> List[Dict[str, Any]]:
        """开弹窗 → 上传至「自动上架」（核对选中）→ 放入 files → 等请求全部结束。返回本轮请求事件。"""
        page = self.page
        await self.close_dialogs()
        await self.click(page.locator('button', has_text='上传文件').first)
        await nap(2.5, 4)
        dlg = page.locator('.next-dialog', has_text='上传至').last
        if not await dlg.count():
            raise RuntimeError('上传弹窗没出现')
        head = ' '.join((await dlg.inner_text()).split('\n')[:4])
        if FOLDER_NAME not in head:
            await self.click(dlg.locator('.next-select, [class*=select]').first)
            await nap(1.5, 2.5)
            opt = page.locator('.next-overlay-wrapper.opened').get_by_text(FOLDER_NAME, exact=True).last
            if not await opt.count():
                raise RuntimeError(f'「上传至」下拉里没有文件夹「{FOLDER_NAME}」')
            await self.click(opt)
            await nap(1.2, 2.2)
            head = ' '.join((await dlg.inner_text()).split('\n')[:4])
            if FOLDER_NAME not in head:
                raise RuntimeError(f'「上传至」没切到「{FOLDER_NAME}」，不往别处传')
        await nap(1, 2.5)
        self.events, self.listening = [], True
        await dlg.locator('input[type=file]').first.set_input_files([str(f) for f in files])
        t0 = last_new = time.time()
        seen = 0
        while True:
            await asyncio.sleep(1)
            await self.guard('上传中')
            if len(self.events) != seen:
                seen, last_new = len(self.events), time.time()
            all_done = all(ev.get('done') for ev in self.events)
            if all_done and seen >= len(files):
                break
            if all_done and time.time() - last_new > 15:      # 请求停了、没在传的
                break
            if time.time() - t0 > 60 + 3 * len(files):
                self.log(f'  上传超时：请求 {seen}/{len(files)}')
                break
        self.listening = False
        await nap(1.5, 3)
        await self.close_dialogs()
        return [{k: v for k, v in ev.items() if k != 'req'} for ev in self.events]

    async def search_names(self, word: str) -> str:
        """素材中心按名字搜（全库，含子文件夹），返回页面文字。"""
        page = self.page
        await self.close_dialogs()
        box = page.locator('input[placeholder*="搜索图片和文件夹"]').first
        await self.click(box)
        await nap(0.3, 0.7)
        await page.keyboard.press('ControlOrMeta+a')
        await page.keyboard.press('Backspace')
        for ch in word:
            await page.keyboard.type(ch)
            await nap(0.08, 0.22)
        await nap(0.4, 0.9)
        await page.keyboard.press('Enter')
        await nap(4, 6)
        await self.guard('搜索')
        return await page.evaluate("() => document.body.innerText")


SEARCH_PAGE_GUESS = 30     # 搜索结果首屏大约能看到的张数；命中这么多就可能有下一页
MAX_SINGLE_SEARCH = 8      # 逐个名字再搜的上限（多了容易招风控，宁可重传）


async def find_in_library(up: 'Uploader', code: str, wanted: List[str]) -> set:
    """先按本品前缀搜一次；结果可能分页，首屏没看到的再逐个按名字搜（有上限）。"""
    found = set(names_in_text(await up.search_names(code + '_'), code))
    missing = [n for n in wanted if n not in found]
    if missing and len(found) >= SEARCH_PAGE_GUESS:
        for n in missing[:MAX_SINGLE_SEARCH]:
            await nap(2, 5)
            found |= set(names_in_text(await up.search_names(n.rsplit('.', 1)[0]), code))
    return found


async def upload_product(up: Uploader, plan: Dict[str, Any], log) -> Dict[str, Any]:
    """一品：首轮 + 最多 2 轮补传；每轮后没确认的先按名字查库再决定补传。"""
    stage = STAGING / plan['code']
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    by_name = {it['name']: it for it in plan['todo']}
    for it in plan['todo']:
        shutil.copyfile(it['src'], stage / it['name'])      # 只改名，内容不动
    pending = [it['name'] for it in plan['todo']]
    last_why: Dict[str, str] = {}
    rounds = 0
    responses = {}
    require_response = plan.get('require_response', False)
    while pending and rounds <= (0 if require_response else MAX_RETRY_ROUNDS):
        if rounds:
            await nap(20, 40)                                # 被拒/取消的隔一会儿再传
        log(f'  第 {rounds + 1} 轮：放入 {len(pending)} 张')
        t0 = time.time()
        events = await up.upload_round([stage / n for n in pending])
        res = attribute_responses(pending, events)
        ok = [n for n, r in res.items() if r['status'] == 'ok']
        for n in ok:
            responses[n] = res[n]
            it = by_name[n]
            append_ledger({'type': 'file', 'name': n, 'product': plan['product'], 'kind': it['kind'],
                           'src': str(it['src']), 'md5': it['md5'], 'size': it['size'], 'status': 'ok',
                           **{k: res[n].get(k) for k in ('fileId', 'url', 'folderId', 'pix', 'via')}})
        rest = [n for n in pending if res[n]['status'] != 'ok']
        for n in rest:
            last_why[n] = res[n].get('reason', '')
        log(f'  第 {rounds + 1} 轮：成功 {len(ok)}，未确认 {len(rest)}（{time.time() - t0:.0f}s）'
            + (f" 例：{rest[0]} {last_why[rest[0]]}" if rest else ''))
        if rest and not require_response:
            # 被取消/无响应的多半已落库（实测）：先查名字，在库就补记，不重传
            await nap(8, 15)
            found = await find_in_library(up, plan['code'], rest)
            hit = [n for n in rest if n in found]
            for n in hit:
                it = by_name[n]
                append_ledger({'type': 'file', 'name': n, 'product': plan['product'], 'kind': it['kind'],
                               'src': str(it['src']), 'md5': it['md5'], 'size': it['size'],
                               'status': 'ok', 'via': 'search'})
            rest = [n for n in rest if n not in found]
            if hit:
                log(f'  查库：{len(hit)} 张其实已在库，补记；仍缺 {len(rest)}')
        pending = rest
        rounds += 1
    status, note = product_verdict({n: last_why.get(n, '') for n in pending})
    result = {'status': status, 'note': note, 'missing': pending, 'rounds': rounds}
    if require_response:
        result['responses'] = responses
    return result


async def run(folders: List[Path], log) -> int:
    from playwright.async_api import async_playwright
    t_run = time.time()
    STAGING.mkdir(parents=True, exist_ok=True)
    done = load_ledger()
    plans = [plan_product(f, done) for f in folders]
    summary: Dict[str, int] = {}
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(CDP)
        await nap(2, 4)
        page = await browser.contexts[0].new_page()
        up = Uploader(page, log)
        code = 0
        try:
            await up.open_home()
            for i, plan in enumerate(plans, 1):
                name = plan['product'][:30]
                head = f'[{i}/{len(plans)}] {name}（{plan["code"]}）'
                t_prod = time.time()
                rec = {'type': 'product', 'product': plan['product'], 'code': plan['code'],
                       'total': len(plan['items']), 'ts': now()}
                if plan['problems'] or plan['conflicts']:
                    why = plan['problems'] + [f"{c['name']} 本地图片变了（md5 与已传的不同）" for c in plan['conflicts']]
                    rec.update(status='conflict' if plan['conflicts'] else 'skipped', note='；'.join(why))
                    log(f'{head} 跳过：{rec["note"]}')
                elif not plan['todo']:
                    rec.update(status='ready', note='全部已在库')
                    log(f'{head} 全部 {len(plan["items"])} 张已在库')
                else:
                    log(f'{head} 共 {len(plan["items"])} 张，已在库 {len(plan["have"])}，要传 {len(plan["todo"])}')
                    t0 = time.time()
                    r = await upload_product(up, plan, log)
                    rec.update(status=r['status'], note=r['note'], missing=r['missing'],
                               rounds=r['rounds'], seconds=round(time.time() - t0))
                    log(f'{head} → {r["status"]}（{rec["seconds"]}s）{r["note"]}')
                rec['seconds_total'] = round(time.time() - t_prod, 1)   # 提速阶段 0：含「全部已在库」的品
                append_ledger(rec)
                summary[rec['status']] = summary.get(rec['status'], 0) + 1
                if i < len(plans):
                    await nap(5, 15)
        except CaptchaStop as e:
            log(f'⛔ {e}')
            code = 3
        finally:
            await nap(1, 2)
            await page.close(run_before_unload=False)
    log(f'结果：{summary}')
    # 提速阶段 0：整次运行耗时（含连浏览器、开素材中心、品间停顿），算跑批周期用
    append_ledger({'type': 'run', 'ts': now(), 'seconds': round(time.time() - t_run, 1),
                   'products': len(plans), 'summary': summary})
    return code


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description='预传图到图片空间「自动上架」')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--names', nargs='+', help='名称片段（每个须唯一命中素材目录）')
    g.add_argument('--publish-names', action='store_true', help='用 publish_real.py 的 NAMES')
    ap.add_argument('--plan', action='store_true', help='只列要传什么，不开浏览器')
    ap.add_argument('--no-video', action='store_true', help='只传图，不接着预传主图视频')
    a = ap.parse_args(argv)
    folders = resolve_folders(a.names if a.names else publish_names())

    def log(msg: str):
        print(msg, flush=True)

    # 11-10 用户定：Y 列（类目属性）为空的新品不发，图也不预传（publish_real 同样跳过）
    keep = []
    for f in folders:
        try:
            info = json.loads((f / '商品信息.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            info = {}
        if info and source_attrs_missing(info):
            log(f'{f.name[:30]} 类目属性为空（Y 列），跳过预传')
        elif info and video_skip_reason(f, info):
            log(f'{f.name[:30]} {video_skip_reason(f, info)}，跳过预传')
        else:
            keep.append(f)
    folders = keep
    if not folders:
        log('没有要预传的品')
        return 0

    if a.plan:
        done = load_ledger()
        for f in folders:
            p = plan_product(f, done)
            kinds: Dict[str, int] = {}
            for it in p['items']:
                kinds[it['kind']] = kinds.get(it['kind'], 0) + 1
            mb = sum(it['size'] for it in p['todo']) / 1e6
            log(f"{p['product'][:30]}（{p['code']}）{kinds} 已在库 {len(p['have'])} 要传 {len(p['todo'])}"
                f"（{mb:.1f}MB）" + (f" ⚠️ {p['problems']}" if p['problems'] else '')
                + (f" ⚠️ md5 冲突 {[c['name'] for c in p['conflicts']]}" if p['conflicts'] else ''))
        if not a.no_video:
            sys.path.insert(0, str(Path(__file__).parent))
            import preupload_video
            log('── 主图视频 ──')
            preupload_video.main(['--plan', '--names', *[f.name for f in folders]])
        return 0
    code = asyncio.run(run(folders, log))
    if code == 0 and not a.no_video:
        # 2026-11-10：图传完接着预传主图视频（源表「新版视频1」有视频的品）；图片阶段停批（3）就不传视频
        sys.path.insert(0, str(Path(__file__).parent))
        import preupload_video
        log('── 主图视频 ──')
        code = asyncio.run(preupload_video.run(folders, log))
    return code


if __name__ == '__main__':
    sys.exit(main())
