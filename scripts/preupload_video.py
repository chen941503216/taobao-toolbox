"""预传主图视频：发布前把一批品的 视频.mp4 原样传进视频库（2026-11-10 用户定：先预传，发布时按名字点取）。

用法（仓库根目录）：
  .venv/bin/python scripts/preupload_video.py --names 四合一打底裤 天蓬      # 名称片段，每个须唯一命中
  .venv/bin/python scripts/preupload_video.py --publish-names              # publish_real.py 的 NAMES
  .venv/bin/python scripts/preupload_video.py --names 天蓬 --plan          # 只列要传什么
  preupload.py 预传完图片后会自动接着跑这个（--no-video 可关）。

怎么传：视频空间的独立页面没探查过，用的是发布表单「商品视频」的视频选择器（11-10 真传验证）：
  新开标签页 → 空白发布表单（不填、不提交）→ 开一次选择器 → 每品：按名字搜 → 有就记台账不传；
  没有就「本地上传」→ 等 video.publish 成功 → 再搜一次确认 → 记台账。最后关标签页（不保存）。
规则：
- 只传 video_status=ok 的品（源表有视频、文件和下载记录一致、合规）；blocked 的报出来，整个链接不发。
- 文件名 {编码}_video_01.mp4，内容不动。库里同名可能出现重复条目（11-10 实测），点取取第一张，所以**有就不传**。
- 慢、像人：品与品之间随机停 5–15s；出现验证/风控层立即整批停（退出码 3）。
台账：scripts/preupload_ledger.jsonl，type=video 一品一行。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

REPO = Path(__file__).resolve().parents[1]
for _p in (REPO / 'services' / 'task-runner', REPO / 'services',
           REPO / 'packages' / 'contracts' / 'python'):
    sys.path.insert(0, str(_p))

from task_runner.executors import taobao_video as tv  # noqa: E402

MATERIAL = Path(os.environ.get('MATERIAL_ROOT') or Path.home() / 'Downloads' / '素材412')
LEDGER = Path(os.environ.get('PREUPLOAD_LEDGER') or REPO / 'scripts' / 'preupload_ledger.jsonl')
STAGING = Path(tempfile.gettempdir()) / 'preupload-video-staging'
CDP = 'http://127.0.0.1:19222'
FORM = 'https://item.upload.taobao.com/sell/v2/publish.htm?catId=50000697'   # 只借它的视频选择器，不填不提交


def now() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def append_ledger(rec: Dict[str, Any], path: Path = LEDGER) -> None:
    rec.setdefault('ts', now())
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def uploaded_videos(path: Path = LEDGER) -> Dict[str, Dict[str, Any]]:
    """{视频名: 最近一条成功记录}（type=video、status=ok）。"""
    out: Dict[str, Dict[str, Any]] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get('type') == 'video' and r.get('status') == 'ok' and r.get('name'):
            out[r['name']] = r
    return out


def plan_videos(folders: List[Path], done: Dict[str, Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """→ {'todo': [...], 'have': [...], 'none': [...], 'blocked': [...]}，每项 {folder, product, name, md5, why}。
    台账里同名但 md5 不同 → 当作要处理（库里那个是旧文件；搜到同名也不能算数 → 记 conflict 交人工）。"""
    out: Dict[str, List[Dict[str, Any]]] = {'todo': [], 'have': [], 'none': [], 'blocked': [], 'conflict': []}
    for f in folders:
        info = json.loads((f / '商品信息.json').read_text(encoding='utf-8'))
        st, why = tv.video_status(f, info)
        item = {'folder': f, 'product': f.name, 'why': why}
        if st != 'ok':
            out['none' if st == 'none' else 'blocked'].append(item)
            continue
        item['name'] = tv.video_name(info)
        item['md5'] = (info.get('video') or {}).get('md5') or tv.md5_of(f / tv.VIDEO_FILE)
        prev = done.get(item['name'])
        if prev is None:
            out['todo'].append(item)
        elif prev.get('md5') == item['md5']:
            out['have'].append(item)
        else:
            out['conflict'].append(item)
    return out


def resolve_folders(frags, material: Path = MATERIAL) -> List[Path]:
    dirs = [d for d in material.iterdir() if (d / '商品信息.json').is_file()]
    out = []
    for frag in frags:
        hits = [d for d in dirs if frag in d.name]
        if len(hits) != 1:
            raise SystemExit(f'名称片段「{frag}」命中 {len(hits)} 个品，需唯一：{[h.name[:30] for h in hits[:5]]}')
        out.append(hits[0])
    return out


async def run(folders: List[Path], log: Callable[[str], None]) -> int:
    """返回 0 正常 / 1 有失败 / 3 风控或登录停批。"""
    from playwright.async_api import async_playwright
    from task_runner.executors.taobao_list_real import AttentionRequired, dismiss_guides, guard_page
    plan = plan_videos(folders, uploaded_videos())
    for it in plan['blocked']:
        log(f'⛔ {it["product"][:30]} 视频不能用（{it["why"]}）→ 整个链接不发')
    for it in plan['conflict']:
        log(f'⚠ {it["product"][:30]} 本地视频和已传的不是同一个文件（md5 变了），不传，交人工')
        append_ledger({'type': 'video', 'product': it['product'], 'name': it['name'], 'md5': it['md5'],
                       'status': 'conflict', 'note': '本地视频 md5 与已传的不同'})
    log(f'视频：要传 {len(plan["todo"])}，已在库 {len(plan["have"])}，源表无视频 {len(plan["none"])}，'
        f'不能用 {len(plan["blocked"])}，冲突 {len(plan["conflict"])}')
    if not plan['todo']:
        return 0
    STAGING.mkdir(parents=True, exist_ok=True)
    code = 0
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(CDP)
        ctx = next((c for c in browser.contexts if any('taobao.com' in p.url for p in c.pages)), browser.contexts[0])
        page = await ctx.new_page()
        sel = None
        try:
            await page.goto(FORM, wait_until='domcontentloaded', timeout=45000)
            for _ in range(15):
                await asyncio.sleep(2)
                await guard_page(page)
                if (await tv.block_state(page) or {}).get('slots'):
                    break
            else:
                raise RuntimeError('空白发布表单没加载出「商品视频」块')
            await asyncio.sleep(random.uniform(4, 6))
            await dismiss_guides(page)
            for i, it in enumerate(plan['todo'], 1):
                head = f'[{i}/{len(plan["todo"])}] {it["product"][:28]}（{it["name"]}）'
                t0 = time.time()
                rec = {'type': 'video', 'product': it['product'], 'name': it['name'], 'md5': it['md5']}
                try:
                    if sel is None or tv.selector_frame(page) is None:
                        sel = await tv.open_selector(page)
                        if sel is None:
                            raise RuntimeError('视频选择器没打开')
                    stem = it['name'].rsplit('.', 1)[0]
                    if tv.pick_card(await tv.search(page, sel, stem), it['name']):
                        rec.update(status='ok', via='search')
                        log(f'{head} 库里已有，补记')
                    else:
                        dest = STAGING / it['name']
                        shutil.copyfile(it['folder'] / tv.VIDEO_FILE, dest)
                        up = await tv.upload(page, sel, dest)
                        if not up['ok']:
                            raise RuntimeError(f"上传没成功：{up['reason']}")
                        await asyncio.sleep(random.uniform(2, 4))
                        if not tv.pick_card(await tv.search(page, sel, stem), it['name']):
                            raise RuntimeError('上传成功但按名字搜不到')
                        rec.update(status='ok', via='upload', contentId=up['contentId'], upload_seconds=up['seconds'])
                        log(f'{head} 已上传（{up["seconds"]}s）')
                except AttentionRequired as e:
                    rec.update(status='attention', note=str(e)[:200])
                    append_ledger(rec)
                    log(f'⛔ {head} {e}')
                    code = 3
                    break
                except Exception as e:  # noqa: BLE001
                    rec.update(status='fail', note=f'{type(e).__name__}: {str(e)[:160]}')
                    code = 1
                    log(f'❌ {head} {rec["note"]}')
                    await tv.close_selector(page)
                    sel = None
                rec['seconds'] = round(time.time() - t0, 1)
                append_ledger(rec)
                if i < len(plan['todo']):
                    await asyncio.sleep(random.uniform(5, 15))
        finally:
            await tv.close_selector(page)
            await page.close(run_before_unload=False)
    return code


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description='预传主图视频到视频库')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--names', nargs='+', help='名称片段（每个须唯一命中素材目录）')
    g.add_argument('--publish-names', action='store_true', help='用 publish_real.py 的 NAMES')
    ap.add_argument('--plan', action='store_true', help='只列要传什么，不开浏览器')
    a = ap.parse_args(argv)
    if a.names:
        folders = resolve_folders(a.names)
    else:
        from preupload import publish_names  # noqa: WPS433（同目录脚本）
        folders = resolve_folders(publish_names())

    def log(msg: str) -> None:
        print(msg, flush=True)

    if a.plan:
        p = plan_videos(folders, uploaded_videos())
        for k in ('todo', 'have', 'none', 'blocked', 'conflict'):
            for it in p[k]:
                log(f'{k:8} {it["product"][:30]} {it.get("name", "")} {it.get("why", "")}')
        return 0
    return asyncio.run(run(folders, log))


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).parent))
    sys.exit(main())
