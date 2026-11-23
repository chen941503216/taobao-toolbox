"""已发布的链接补主图视频（2026-11-10 用户定：源表有视频的链接，新发布 + 已发布都要带视频）。

只动「商品视频」一块：编辑页 → 块里已有视频就不动 → 没有就在视频选择器里按名字点取（库里没有就现场上传）
→ 编辑页「提交宝贝信息」保存 → 重开编辑页回读块里 ≥1 个视频才记 done。

用法（仓库根目录）：
  .venv/bin/python scripts/add_video.py --plan                 # 列出台账里已发布、源表有视频、还没补的
  .venv/bin/python scripts/add_video.py --limit 3              # 按台账顺序补前 3 个
  .venv/bin/python scripts/add_video.py --only 天蓬,婵玉         # 只补这几个（名称片段，须唯一）
建议先跑 preupload_video.py 把这批视频预传好（这里也能现场上传，但每品多一次上传）。

来源：scripts/publish_ledger.jsonl 里有 item_id 且最新状态 done 的品（本机发布的）；别的机器发的不在这里。
台账：scripts/video_attach_ledger.jsonl（一品一行；status done/kept/fail/attention/skip）。
慢、像人：品与品之间停 8–20s；验证/登录过期/风控 → 整批停（退出码 3），不绕过。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO = Path(__file__).resolve().parents[1]
for _p in (REPO / 'services' / 'task-runner', REPO / 'services',
           REPO / 'packages' / 'contracts' / 'python'):
    sys.path.insert(0, str(_p))

from task_runner.executors import taobao_video as tv  # noqa: E402

MATERIAL = Path(os.environ.get('MATERIAL_ROOT') or Path.home() / 'Downloads' / '素材412')
PUBLISH_LEDGER = Path(os.environ.get('PUBLISH_LEDGER') or REPO / 'scripts' / 'publish_ledger.jsonl')   # 没切换的机器指向旧仓库台账
LEDGER = REPO / 'scripts' / 'video_attach_ledger.jsonl'
MATRIX_PATH = REPO / 'scripts' / 'category_matrix.json'
CDP = 'http://127.0.0.1:19222'


def now() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def record(rec: Dict[str, Any]) -> None:
    rec.setdefault('ts', now())
    with open(LEDGER, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def latest_by_product(path: Path) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get('product'):
            out[r['product']] = r      # 最新一行为准
    return out


def published_items(path: Path = PUBLISH_LEDGER) -> Dict[str, str]:
    """{素材目录名: item_id}——最新一行带 item_id 且状态 done 的品。"""
    last_with_id: Dict[str, Dict[str, Any]] = {}
    last_any: Dict[str, Dict[str, Any]] = {}
    if path.is_file():
        for line in path.read_text(encoding='utf-8').splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            p = r.get('product')
            if not p:
                continue
            last_any[p] = r
            if r.get('item_id'):
                last_with_id[p] = r
    return {p: str(r['item_id']) for p, r in last_with_id.items()
            if str(r.get('status')) == 'done' and str(last_any[p].get('status')) == 'done'}


def plan(items: Dict[str, str], attached: Dict[str, Dict[str, Any]], only: Optional[List[str]] = None,
         material: Path = MATERIAL) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {'todo': [], 'done': [], 'none': [], 'blocked': [], 'missing': []}
    names = list(items)
    if only:
        picked = []
        for frag in only:
            hits = [n for n in names if frag in n]
            if len(hits) != 1:
                raise SystemExit(f'片段「{frag}」在已发布台账里命中 {len(hits)} 个，需唯一：{[h[:30] for h in hits[:5]]}')
            picked.append(hits[0])
        names = picked
    for n in names:
        it = {'product': n, 'item_id': items[n], 'folder': material / n}
        if not (it['folder'] / '商品信息.json').is_file():
            out['missing'].append(it)
            continue
        info = json.loads((it['folder'] / '商品信息.json').read_text(encoding='utf-8'))
        st, why = tv.video_status(it['folder'], info)
        it['why'] = why
        if st == 'none':
            out['none'].append(it)
        elif st == 'blocked':
            out['blocked'].append(it)
        elif str((attached.get(n) or {}).get('status')) in ('done', 'kept') and \
                str((attached.get(n) or {}).get('item_id')) == items[n]:
            out['done'].append(it)
        else:
            out['todo'].append(it)
    return out


async def run(todo: List[Dict[str, Any]], log) -> int:
    from playwright.async_api import async_playwright
    from task_runner.executors.taobao_list_real import (
        EDIT_URL, AttentionRequired, RealPublisher, SkuFiller, build_leaf_map, dismiss_guides, guard_page,
        match_category)
    matrix = json.loads(MATRIX_PATH.read_text(encoding='utf-8'))
    leaf2var = build_leaf_map(matrix)
    out = Path(tempfile.gettempdir()) / 'add-video'
    out.mkdir(parents=True, exist_ok=True)
    code = 0
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(CDP)
        ctx = next((c for c in browser.contexts if any('taobao.com' in p.url for p in c.pages)), browser.contexts[0])
        for i, it in enumerate(todo, 1):
            head = f'[{i}/{len(todo)}] {it["product"][:28]}（{it["item_id"]}）'
            rec: Dict[str, Any] = {'product': it['product'], 'item_id': it['item_id'], 'status': 'fail'}
            t0 = time.time()
            tab = await ctx.new_page()
            try:
                folder = it['folder']
                info = json.loads((folder / '商品信息.json').read_text(encoding='utf-8'))
                cat = match_category(info, matrix)
                leaf = str(info.get('category_path', '')).split('->')[-1].strip()
                variant, _b = leaf2var.get((cat or {}).get('kb_leaf') or leaf, ('AB', False))
                await tab.goto(EDIT_URL.format(item_id=it['item_id']), wait_until='domcontentloaded', timeout=30000)
                await asyncio.sleep(10)
                await guard_page(tab)
                await dismiss_guides(tab)
                pub = RealPublisher(tab, folder, out, log, cat_entry=cat, dry=False, cat_id=(cat or {}).get('cat_id'))
                r = await pub.fill_video()
                rec['video'] = r
                if r.get('video') == 'kept':
                    rec['status'] = 'kept'
                    log(f'{head} 已有视频，不动')
                else:
                    sf = SkuFiller(tab, folder, it['item_id'], out, log, variant=variant, dry=False)
                    sf.fix_required = pub.fix_required_fields
                    await sf.submit()
                    await sf.open_edit()
                    st = await tv.block_state(tab)
                    rec['filled_after'] = (st or {}).get('filled')
                    rec['status'] = 'done' if st and st['filled'] >= 1 else 'fail_verify'
                    rec['notes'] = pub.notes
                    log(f"{head} {'✅ 已补视频并回读' if rec['status'] == 'done' else '⚠ 保存后回读没看到视频'}")
            except AttentionRequired as e:
                rec.update(status='attention', error=f'{e.kind}: {e.detail}'[:200])
                log(f'⛔ {head} {rec["error"]}')
                code = 3
            except Exception as e:  # noqa: BLE001
                rec['error'] = f'{type(e).__name__}: {str(e)[:180]}'
                log(f'❌ {head} {rec["error"]}')
                code = code or 1
            finally:
                rec['seconds'] = round(time.time() - t0)
                record(rec)
                try:
                    await tab.close(run_before_unload=False)
                except Exception:  # noqa: BLE001
                    pass
            if code == 3:
                break
            if i < len(todo):
                await asyncio.sleep(random.uniform(8, 20))
    return code


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description='已发布链接补主图视频')
    ap.add_argument('--plan', action='store_true')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--only', help='名称片段，逗号分隔')
    a = ap.parse_args(argv)
    only = [x.strip() for x in a.only.split(',') if x.strip()] if a.only else None
    p = plan(published_items(), latest_by_product(LEDGER), only)
    print(f"已发布（本机台账 done）：要补 {len(p['todo'])}，已补/本来就有 {len(p['done'])}，"
          f"源表无视频 {len(p['none'])}，视频不能用 {len(p['blocked'])}，找不到素材目录 {len(p['missing'])}")
    for it in p['blocked']:
        print(f"  ⛔ {it['product'][:30]} {it['why']}")
    todo = p['todo'][:a.limit] if a.limit else p['todo']
    if a.plan:
        for it in todo:
            print(f"  todo {it['item_id']} {it['product'][:30]}")
        return 0
    if not todo:
        return 0
    return asyncio.run(run(todo, lambda m: print(m, flush=True)))


if __name__ == '__main__':
    sys.exit(main())
