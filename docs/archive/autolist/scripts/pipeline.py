"""上架流水线工具（docs/pipeline-tool-plan.md，2026-11-06 与用户对齐）。

状态单位=品×模块；重跑只补缺；事件日志可排查；流程知识不再散落对话。
命令:
  plan / check / status / run [--names] [--modules] [--batch N] [--gap S] [--dry] / errors / report
  reconcile <名称片段> <item_id|absent>   结果不明的发布对账后补记
用法: .venv/bin/python scripts/pipeline.py <命令> [参数]
"""
import asyncio
import os
import tempfile
import json
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for _p in (REPO / 'services' / 'task-runner', REPO / 'services',
           REPO / 'packages' / 'contracts' / 'python'):
    sys.path.insert(0, str(_p))

from playwright.async_api import async_playwright  # noqa: E402
from task_runner.executors.taobao_list_real import (  # noqa: E402
    EDIT_URL, MAX_MAIN_IMAGES, AttentionRequired, RealPublisher, SkuFiller, build_leaf_map,
    expected_image_count, guard_page, match_category)

MATERIAL = Path(os.environ.get('MATERIAL_ROOT') or Path.home() / 'Downloads' / '素材412')
MATRIX = json.loads((REPO / 'scripts' / 'category_matrix.json').read_text(encoding='utf-8'))
MANIFEST = REPO / 'scripts' / 'pipeline_manifest.jsonl'
EVENTS = REPO / 'scripts' / 'pipeline_events.jsonl'
LEDGER = REPO / 'scripts' / 'publish_ledger.jsonl'
CDP = 'http://127.0.0.1:19222'
MODULES = ['m34', 'm11', 'vertical', 'title', 'attrs', 'detail',
           'sku_table', 'ship', 'stock_mode', 'place', 'sku_img']


def log(msg):
    print(msg, flush=True)


def event(folder, module, action, result, evidence=None):
    rec = {'ts': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'run_id': RUN_ID,
           'folder': folder, 'module': module, 'action': action,
           'result': result, 'evidence': evidence or ''}
    with open(EVENTS, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


RUN_ID = datetime.now().strftime('%m%d_%H%M')


# ── plan：素材+台账 → manifest ───────────────────────────────────────────────
def load_ledger_latest():
    latest = {}
    if LEDGER.is_file():
        for l in LEDGER.read_text(encoding='utf-8').splitlines():
            if l.strip():
                r = json.loads(l)
                prev = latest.get(r['product']) or {}
                if not r.get('item_id') and prev.get('item_id'):
                    r = {**r, 'item_id': prev['item_id']}  # item_id 一经取得不被后续行抹掉
                latest[r['product']] = r
    return latest


def cmd_plan(names=None):
    leaf2var = build_leaf_map(MATRIX)
    ledger = load_ledger_latest()
    rows = []
    for d in sorted(MATERIAL.iterdir()):
        if not (d / '商品信息.json').is_file():
            continue
        if names and not any(n in d.name for n in names):
            continue
        info = json.loads((d / '商品信息.json').read_text(encoding='utf-8'))
        cat = match_category(info, MATRIX)
        leaf = str(info.get('category_path', '')).split('->')[-1].strip()
        variant, _ = leaf2var.get((cat or {}).get('kb_leaf') or leaf, ('AB', False))
        lg = ledger.get(d.name) or {}
        item_id = lg.get('item_id') or ''
        # 只认回读核验过的 done（2026-11-07 P0：发布链旧 'ok' 未回读，不能当完成）
        done_before = item_id and str(lg.get('status', '')) == 'done'
        m = {k: 'todo' for k in MODULES}
        m.update({
            'm34': 'ok' if done_before else 'todo',
            'm11': 'ok' if done_before else 'todo',
            'vertical': 'todo',            # 旧验证器长图检查有假阳性 → 一律重验/补传
            'stock_mode': 'todo',          # 历史上从未填过
            'sku_img': 'todo',             # 2026-11-06 攻坚成功（entry→下拉→槽内图标→旧弹窗）
            'place': 'ok' if item_id else 'todo',
            'title': 'ok' if done_before else 'todo',
            'attrs': 'ok' if done_before else 'todo',
            'detail': 'ok' if done_before else 'todo',
            'sku_table': 'ok' if done_before else 'todo',
            'ship': 'ok' if done_before else 'todo',
        })
        # 素材齐缺
        if not (d / '竖图.jpg').is_file():
            m['vertical'] = 'missing'
        rows.append({'folder': d.name, 'product_id': info.get('product_id'),
                     'cat_id': (cat or {}).get('cat_id'), 'variant': variant,
                     'item_id': item_id, 'place': 'warehouse',
                     'stock_mode': info.get('stock_mode') or '拍下减库存',
                     'modules': m})
    MANIFEST.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n')
    log(f'plan: {len(rows)} 品 → {MANIFEST.name}')
    return rows


def load_manifest():
    return [json.loads(l) for l in MANIFEST.read_text(encoding='utf-8').splitlines() if l.strip()]


# ── status：模块齐缺矩阵 ─────────────────────────────────────────────────────
def cmd_status():
    rows = load_manifest()
    from collections import Counter
    cnt = Counter()
    for r in rows:
        for k, v in r['modules'].items():
            cnt[f'{k}:{v}'] += 1
    log(f'共 {len(rows)} 品')
    for k in MODULES:
        parts = [f'{v}×{cnt[f"{k}:{v}"]}' for v in ('ok', 'todo', 'missing', 'blocked', 'fail')
                 if cnt[f'{k}:{v}']]
        log(f'  {k:11s} ' + '  '.join(parts))


# ── run：补缺模块（编辑链；发布链 M2） ───────────────────────────────────────
RETRY_STATES = ('todo', 'fail')   # run 处理的模块状态（fail 也重试；missing 需先补素材）


def _want(row, modules, m):
    return m in modules and row['modules'].get(m) in RETRY_STATES


def _save_manifest(all_rows):
    MANIFEST.write_text('\n'.join(json.dumps(x, ensure_ascii=False) for x in all_rows) + '\n')


async def _patch_product(tab, row, modules, dry=False):
    """编辑页补缺模块 → 单次提交 → 回读验证 → **每个模块按自己的回读结果判定**。

    返回 (vr, outcomes)：outcomes={模块: 'ok' | 'missing' | 'fail:原因'}，只含本次处理的模块。
    2026-11-07 P0：旧实现用一个回读 ok 覆盖全部模块——颜色图失败、库存扣减没填也记 ok。
    顺序铁律：vertical/stock_mode 必须在 sku_table 全流程【之前】填（run() 尾部
    会提交并跳页——曾致成功页上二次提交 30s 假超时+模块漏填）。"""
    folder = MATERIAL / row['folder']
    out = (Path(tempfile.gettempdir()) / 'pipeline'); out.mkdir(parents=True, exist_ok=True)
    item_id = row['item_id']
    await tab.goto(EDIT_URL.format(item_id=item_id), wait_until='domcontentloaded', timeout=30000)
    await asyncio.sleep(10)
    await guard_page(tab)  # 登录过期/风控/验证码 → AttentionRequired → 停批
    await tab.evaluate('document.querySelectorAll(\'[class*="PendantWrapper"]\').forEach(el => el.remove())')
    pub = RealPublisher(tab, folder, out, log, dry=dry, cat_id=row.get('cat_id'))
    sf = SkuFiller(tab, folder, item_id, out, log, dry=dry, variant=row.get('variant') or 'AB')
    sf.fix_required = pub.fix_required_fields  # 保存报属性必填 → 按规则补填重提
    fill_err = {}   # 模块 → 填写阶段失败原因（回读不过时作为原因上报）

    # ① 详情图（2026-11-06 用户实查抓漏：收口跑曾漏传详情，回读只查>0 被
    #    平台自动填充的主图凑数假通过——现并入补齐链+回读数量≥采集数）
    if _want(row, modules, 'detail') and not dry:
        try:
            r = await pub.fill_detail()
            event(row['folder'], 'detail', 'fill', f"ok:{r.get('uploaded', r)}" if not r.get('skipped') else f"skip:{r.get('skipped')}")
        except AttentionRequired:
            raise
        except Exception as e:
            fill_err['detail'] = f'{type(e).__name__} {str(e)[:60]}'
            event(row['folder'], 'detail', 'fill', f"fail:{fill_err['detail']}")

    # ② 长图（先填——不依赖 SKU 表）
    if _want(row, modules, 'vertical'):
        have = await tab.evaluate("""() => {
            for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap, .sell-catProp-item')) {
                if (!w.offsetParent) continue;
                const lab = w.querySelector('[class*="label-container"], label.label, label');
                const t = lab ? (lab.textContent||'').replace(/[*\\s]/g,'') : '';
                if (t === '宝贝长图') return !!w.querySelector('img');
            }
            return false;
        }""")
        if have:
            event(row['folder'], 'vertical', 'check', 'ok(already)')
        elif not dry:
            try:
                nv = await pub.upload_vertical()
                if not (nv and nv > 0):
                    fill_err['vertical'] = f'upload({nv})'
                event(row['folder'], 'vertical', 'upload', 'ok' if nv and nv > 0 else f'fail({nv})')
            except AttentionRequired:
                raise
            except Exception as e:
                fill_err['vertical'] = f'{type(e).__name__} {str(e)[:60]}'
                event(row['folder'], 'vertical', 'upload', f"fail:{fill_err['vertical']}")

    # ③ 库存扣减方式（先填；fill_stock_mode 点击后会复读选中值）
    stock_mode = row.get('stock_mode') or '拍下减库存'
    if _want(row, modules, 'stock_mode') and not dry:
        try:
            okm = await pub.fill_stock_mode(stock_mode)
            if not okm:
                fill_err['stock_mode'] = 'not-set'
            event(row['folder'], 'stock_mode', 'fill', 'ok' if okm else 'fail:not-set')
        except AttentionRequired:
            raise
        except Exception as e:
            fill_err['stock_mode'] = type(e).__name__
            event(row['folder'], 'stock_mode', 'fill', f'fail:{type(e).__name__}')

    if dry:
        log('  [dry] 不提交')
        return None, {}

    # ④ SKU 表全流程（run 内置 颜色图+提交）或 轻路径（颜色图→提交）
    run_table = _want(row, modules, 'sku_table')
    want_img = _want(row, modules, 'sku_img')
    img, img_err = None, None
    if run_table:
        r = await sf.run(opened=True)   # 全表验证不过直接抛（未提交）
        img, img_err = r.get('sku_images'), r.get('sku_images_error')
    else:
        if want_img:
            try:
                img = await sf.fill_sku_images()
            except AttentionRequired:
                raise
            except Exception as e:
                img_err = f'{type(e).__name__} {str(e)[:60]}'
        await sf.submit()
    if want_img or run_table:
        event(row['folder'], 'sku_img', 'fill',
              f'fail:{img_err}' if img_err else
              (f"skip:{img.get('skipped')}" if (img or {}).get('skipped') else
               f"ok:{(img or {}).get('assigned', 0)}/{(img or {}).get('want_colors', 0)}"))

    # ⑤ 回读：每个模块看自己的检查项
    vr = await sf.verify_saved(stock_mode=stock_mode if 'stock_mode' in modules else None)
    ch = vr.get('checks') or {}
    outcomes = {}

    def judge(m, passed, why=''):
        outcomes[m] = 'ok' if passed else f"fail:{fill_err.get(m) or why or 'readback'}"

    if _want(row, modules, 'detail'):
        judge('detail', ch.get('detail'), f"detail {vr.get('detail_imgs')}/{vr.get('detail_expect')}")
    if _want(row, modules, 'vertical'):
        judge('vertical', ch.get('long_img'), 'no-long-img')
    if _want(row, modules, 'stock_mode'):
        judge('stock_mode', ch.get('stock_mode'), f"readback={vr.get('stock_mode')}")
    if run_table:
        judge('sku_table', ch.get('colors') and ch.get('sizes') and ch.get('rows'),
              f"colors={ch.get('colors')} sizes={ch.get('sizes')} rows={ch.get('rows')}")
    if want_img:
        if img_err:
            outcomes['sku_img'] = f'fail:{img_err}'
        elif not img or img.get('skipped') == 'no-slot':
            outcomes['sku_img'] = f"fail:{(img or {}).get('skipped') or 'no-result'}"
        elif img.get('skipped') == 'no-material' or img.get('assigned', 0) < img.get('want_colors', 0):
            outcomes['sku_img'] = 'missing'   # 有素材的颜色都已分配，其余颜色缺 SKU 图
        else:
            outcomes['sku_img'] = 'ok'
    for m, v in outcomes.items():
        event(row['folder'], m, 'readback', v)
    event(row['folder'], 'verify', 'readback', 'ok' if vr['ok'] else f"fail:{json.dumps(ch, ensure_ascii=False)[:120]}")
    vr['notes'] = _emit_notes(row['folder'], pub.notes + sf.notes)
    return vr, outcomes


def _emit_notes(folder, notes):
    """备注（非信息表来的值）逐条写事件；返回去重后的列表供 manifest 的 remarks 存档。"""
    seen, out = set(), []
    for n in notes:
        k = (n.get('source'), n.get('field'), n.get('value'))
        if k in seen:
            continue
        seen.add(k)
        out.append(n)
        event(folder, 'note', n.get('source', ''), f"{n.get('field')}={n.get('value')}", n.get('detail', ''))
    return out


async def cmd_run(names=None, modules=None, batch=10, gap=30, dry=False):
    mods = [m for m in (modules or ['detail', 'sku_table', 'sku_img', 'vertical', 'stock_mode', 'verify'])
            if m in MODULES + ['verify']]
    all_rows = load_manifest()
    rows = [r for r in all_rows
            if r.get('item_id')
            and (not names or any(n in r['folder'] for n in names))
            and any(r['modules'].get(m) in RETRY_STATES for m in mods if m != 'verify')]
    log(f'run: 目标 {min(len(rows), batch)}/{len(rows)} 品，模块 {mods}')
    if not rows:
        return
    done_n = 0
    attention_stop = False
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(CDP)
        ref = next(p for c in browser.contexts for p in c.pages
                   if 'taobao' in p.url and 'tmall.com' not in p.url)
        tab = await ref.context.new_page()
        try:
            for r in rows[:batch]:
                log(f"\n═══ {r['folder'][:32]} ({r['item_id']}) ═══")
                try:
                    vr, outcomes = await _patch_product(tab, r, mods, dry=dry)
                    ok = bool(outcomes) and all(v == 'ok' for v in outcomes.values())
                    log(f"  {'✅' if ok else ('⏸' if dry else '⚠️')} {r['folder'][:24]} "
                        + ' '.join(f'{m}={v[:24]}' for m, v in outcomes.items()))
                    done_n += 1
                    # 回写 manifest：每个模块用自己的结果；原因记 notes（重跑只补缺的依据）
                    if not dry:
                        for m, v in outcomes.items():
                            r['modules'][m] = 'ok' if v == 'ok' else ('missing' if v == 'missing' else 'fail')
                            if v != 'ok':
                                r.setdefault('notes', {})[m] = v
                            else:
                                (r.get('notes') or {}).pop(m, None)
                        if vr and vr.get('notes'):
                            # 备注（推导/默认规则的值）单独存 remarks——notes 字段是模块失败原因
                            r['remarks'] = vr['notes']
                        _save_manifest(all_rows)   # 每品落盘：进程被杀也不丢已完成的品
                except Exception as e:
                    cls = 'attention' if isinstance(e, AttentionRequired) else 'fail'
                    log(f'  {"⚠️ 人工介入，停批" if cls == "attention" else "❌"} '
                        f'{type(e).__name__}: {str(e)[:100]}')
                    event(r['folder'], 'run', 'patch', f'{cls}:{type(e).__name__} {str(e)[:80]}')
                    if cls == 'attention':
                        attention_stop = True
                    else:
                        # 换新标签页，失败品的页面状态（残留弹窗/下拉）不带给下一品
                        try:
                            await tab.close()
                        except Exception:
                            pass
                        tab = await ref.context.new_page()
                if attention_stop:
                    break
                await asyncio.sleep(gap)
        finally:
            try:
                await tab.close()
            except Exception:
                pass
            if not dry:
                _save_manifest(all_rows)
    log(f'计: {done_n}/{min(len(rows), batch)}'
        + ('（⚠️ attention 熔断，处理后 errors 查看重试清单）' if attention_stop else '')
        + f'（事件见 {EVENTS.name}）')


# ── reconcile：结果不明的发布 → 去仓库对账后补记 ─────────────────────────────
def cmd_reconcile(args):
    """pipeline.py reconcile <名称片段> <item_id|absent>

    已点提交但结果不明（台账 status=submitting/unknown）的品，publish_real 会一直跳过。
    你在千牛仓库按商家编码查过后：查到了 → 补记 item_id（之后走编辑补齐）；
    确认没有 → absent（允许重新发布）。"""
    if len(args) < 2:
        print(cmd_reconcile.__doc__)
        return
    frag, val = args[0], args[1].strip()
    hits = [d.name for d in MATERIAL.iterdir() if frag in d.name and (d / '商品信息.json').is_file()]
    if len(hits) != 1:
        log(f'reconcile: 名称片段「{frag}」匹配 {len(hits)} 个品，需唯一：{[h[:30] for h in hits[:5]]}')
        return
    if val != 'absent' and not val.isdigit():
        log('reconcile: 第二个参数须为数字 item_id 或 absent')
        return
    rec = {'product': hits[0], 'ts': datetime.now().strftime('%Y-%m-%d %H:%M'),
           **({'status': 'reconciled_absent'} if val == 'absent'
              else {'status': 'published(对账补记)', 'item_id': val})}
    with open(LEDGER, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    event(hits[0], 'publish', 'reconcile', rec['status'] + (f" {val}" if val != 'absent' else ''))
    log(f"reconcile: {hits[0][:30]} → {rec['status']}" + (f' item_id={val}' if val != 'absent' else ''))


# ── check：素材完整度检查（跑批前防患） ──────────────────────────────────────
MATERIAL_RULES = [
    # (模块, 目录/文件, 规则说明)
    ('m34', '3:4主图', '= 采集应有张数且 ≥1（A.6；源头 4 张就是 4 张）'),
    ('m11', '1:1主图', '= 采集应有张数（0 张则 3:4 裁剪，登记推导）'),
    ('sku_img', 'SKU图', '每源色一张 <色名>.jpg（色名取 spec 颜色段去重）'),
    ('detail', '详情图', '≥1 张（缺→需先 collect）'),
    ('vertical', '竖图.jpg', '1 张（缺→需先 collect）'),
]


def _src_colors(info):
    import re as _re
    out = []
    for s in info.get('skus', []) or []:
        m = _re.match(r'(?:主要)?颜色(?:分类)?:(.+?);', s.get('spec', ''))
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def cmd_check(names=None):
    rows = load_manifest()
    problems = []
    for r in rows:
        if names and not any(n in r['folder'] for n in names):
            continue
        d = MATERIAL / r['folder']
        info = json.loads((d / '商品信息.json').read_text(encoding='utf-8')) \
            if (d / '商品信息.json').is_file() else {}
        miss = []
        n34 = len(list((d / '3:4主图').glob('*.jpg'))) if (d / '3:4主图').is_dir() else 0
        n11 = len(list((d / '1:1主图').glob('*.jpg'))) if (d / '1:1主图').is_dir() else 0
        nd = len(list((d / '详情图').glob('*.jpg'))) if (d / '详情图').is_dir() else 0
        has_v = (d / '竖图.jpg').is_file()
        if not (d / '商品信息.json').is_file():
            miss.append('商品信息.json 缺失')
        else:
            if not info.get('title'):
                miss.append('无标题')
            if not info.get('skus'):
                miss.append('无 SKU 数据')
        e34, rec34 = expected_image_count(info, 'm34', n34, MAX_MAIN_IMAGES)
        e11, _ = expected_image_count(info, 'm11', n11, MAX_MAIN_IMAGES)
        ed, _ = expected_image_count(info, 'detail', nd)
        m34_bad = e34 < 1 or n34 < e34
        if m34_bad:
            miss.append(f'3:4主图 {n34}/{e34}' + ('' if rec34 else '(采集未记应有张数)'))
        if n11 < e11:
            miss.append(f'1:1主图 {n11}/{e11}')
        if nd < max(ed, 1):
            miss.append(f'详情图 {nd}/{max(ed, 1)}(需采集)')
        if not has_v:
            miss.append('竖图缺(需采集)')
        colors = _src_colors(info)
        have_sku = {p.stem for p in (d / 'SKU图').glob('*.jpg')} if (d / 'SKU图').is_dir() else set()
        lack_colors = [c for c in colors if c not in have_sku]
        if colors and lack_colors:
            miss.append(f'SKU图缺色: {lack_colors[:3]}')
        # 回写 manifest（缺素材模块标 missing，不进 run 目标）
        for mod, val in (('m34', 'missing' if m34_bad else None),
                         ('detail', 'missing' if nd < max(ed, 1) else None),
                         ('vertical', 'missing' if not has_v else None)):
            if val and r['modules'].get(mod) == 'todo':
                r['modules'][mod] = val
        if miss:
            problems.append((r['folder'], miss))
    MANIFEST.write_text('\n'.join(json.dumps(x, ensure_ascii=False) for x in rows) + '\n')
    log(f'check: {len(problems)} 品有素材问题（已标 missing，run 自动跳过）')
    for f, miss in problems[:20]:
        log(f'  ✗ {f[:30]}: {"；".join(miss)}')
    if len(problems) > 20:
        log(f'  … 其余 {len(problems) - 20} 品见 manifest')
    return problems


# ── errors：错误处理（分类/重试建议） ────────────────────────────────────────
ERR_CLASS = [
    ('attention', '人工介入(验证码/登录)——整批停，处理后重跑'),
    ('missing', '素材缺失——先 collect 或补素材'),
    ('timeout', '页面超时——可 --retry 重跑（偶发时序）'),
    ('structure', '页面结构/选择器——人工看截图，可能平台改版'),
    ('upload', '上传失败——看证据截图，多为图片空间时序'),
    ('fail', '其他——看事件详情'),
]


def _classify(result: str) -> str:
    s = str(result)
    if 'attention' in s or 'captcha' in s:
        return 'attention'
    if 'missing' in s:
        return 'missing'
    if 'timeout' in s or '超时' in s:
        return 'timeout'
    if '选择器' in s or '未找到' in s or '未开' in s or 'structure' in s:
        return 'structure'
    if 'upload' in s or '上传' in s:
        return 'upload'
    return 'fail'


def cmd_errors():
    if not EVENTS.is_file():
        log('无事件日志')
        return
    from collections import Counter
    evs = [json.loads(l) for l in EVENTS.read_text(encoding='utf-8').splitlines() if l.strip()]
    bad = [e for e in evs if not str(e.get('result', '')).startswith('ok')]
    log(f'事件 {len(evs)} 条，其中失败 {len(bad)} 条')
    cnt = Counter()
    by_prod = {}
    for e in bad:
        c = _classify(e.get('result', ''))
        cnt[c] += 1
        by_prod.setdefault(e['folder'], []).append(f"{e['module']}:{str(e['result'])[:40]}")
    for c, tip in ERR_CLASS:
        if cnt[c]:
            log(f'  [{c}] ×{cnt[c]} —— {tip}')
    if by_prod:
        log('重试清单（--retry 或 --names 指定）:')
        for f, es in list(by_prod.items())[:10]:
            log(f'  · {f[:30]} {"；".join(es[:2])}')


# ── report：对账（codex 阶段5） ───────────────────────────────────────────────
def cmd_report():
    rows = load_manifest()
    n = len(rows)
    has_item = sum(1 for r in rows if r.get('item_id'))
    from collections import Counter
    st = Counter('ok' if all(v == 'ok' or v == 'blocked' for v in r['modules'].values())
                 else 'todo' for r in rows)
    log(f'素材 {n} 品 | 已发布 {has_item} | 待发布 {n - has_item}')
    log(f'全模块完成(不含blocked) {st["ok"]} | 有缺 {st["todo"]}')
    for r in rows[:0]:
        pass
    log(f'明细: {MANIFEST} / 事件: {EVENTS}')


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'status'
    args = sys.argv[2:]
    def take(flag, default=None):
        return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else default
    names = [s for s in take('--names', '').split(',') if s] if '--names' in args else None
    if cmd == 'plan':
        cmd_plan(names)
    elif cmd == 'status':
        cmd_status()
    elif cmd == 'check':
        cmd_check(names)
    elif cmd == 'errors':
        cmd_errors()
    elif cmd == 'run':
        asyncio.run(cmd_run(names=names,
                            modules=take('--modules', '').split(',') if '--modules' in args else None,
                            batch=int(take('--batch', 10) or 10),
                            gap=int(take('--gap', 30) or 30),
                            dry='--dry' in args))
    elif cmd == 'report':
        cmd_report()
    elif cmd == 'reconcile':
        cmd_reconcile(args)
    else:
        print(__doc__)


if __name__ == '__main__':
    main()
