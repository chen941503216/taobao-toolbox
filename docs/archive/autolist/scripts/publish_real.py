"""单品真发 ×5（用户 2026-11-05 授权）：数据驱动类目 → 三卡图 → 全表单 → 提交(仓库)
→ SKU 补齐(含颜色图) → 全表验证 → 提交。台账 publish_real_ledger.jsonl。

风险递增排序：奎妮(4SKU/AB) → 豹一点(8/AB) → 冷都女(30/AB) → 羊毛灯芯绒(12/C+品牌) → 五光十色(60/AB)。
人工介入(验证码/登录) → 记录并停(需人工后重跑，台账断点续)。
用法: .venv/bin/python scripts/publish_real.py
      SHIP_REGION=浙江/湖州 .venv/bin/python scripts/publish_real.py
      ONLY=双飞燕,一帘幽梦 .venv/bin/python scripts/publish_real.py   # 只跑这几个品（片段须唯一）
      REDO=1 ONLY=剪秋 .venv/bin/python scripts/publish_real.py          # 已 done 的品也重新编辑补齐   # 发货地设置项（默认浙江/湖州）
"""
import asyncio, json, os, sys, time, traceback
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for _p in (REPO / 'services' / 'task-runner', REPO / 'services',
           REPO / 'packages' / 'contracts' / 'python'):
    sys.path.insert(0, str(_p))

from playwright.async_api import async_playwright
from task_runner.executors.taobao_list_real import (  # noqa: E402
    EDIT_URL, LEDGER_UNRESOLVED, timing_summary, AttentionRequired, RealPublisher, SkuFiller, SubmitOutcomeUnknown,
    SKIP_NO_ATTRS, build_leaf_map, guard_page, match_category, parse_region, source_attrs_missing,
    video_skip_reason)

MATERIAL = Path(os.environ.get('MATERIAL_ROOT') or Path.home() / 'Downloads' / '素材412')
MATRIX = json.loads((REPO / 'scripts' / 'category_matrix.json').read_text(encoding='utf-8'))
LEDGER = Path(os.environ.get('PUBLISH_LEDGER') or REPO / 'scripts' / 'publish_ledger.jsonl')  # 没切换的机器指向旧仓库台账
CDP = 'http://127.0.0.1:19222'
REGION = parse_region(os.environ.get('SHIP_REGION'))  # 发货地设置项（A.6），不设=默认 浙江/湖州，必回读核验
NAMES = [
         'HERLAND崔婶儿【一握腰】polo领竖坑条短袖针织衫女夏季修身上衣', 'HERLAND崔婶儿【亚麻短裤】极简风休闲五分裤女夏季抗皱显瘦短裤',
         'HERLAND崔婶儿【修容T】休闲拼色短袖T恤女夏小个子圆领显瘦上衣', 'HERLAND崔婶儿【修容T】时尚撞色长袖T恤女秋季新款修身显瘦上衣',
         'HERLAND崔婶儿【再别康桥】简约高级感防晒衬衫裙女夏季凉感显瘦', 'HERLAND崔婶儿【冬至】老钱风羊毛镂空针织衫女秋松弛感宽松毛衣',
         'HERLAND崔婶儿【冷白皮】羊绒高领打底衫女秋季气质百搭内搭上衣', 'HERLAND崔婶儿【凡尔赛】优雅网纱半身裙女秋季新款气质蕾丝长裙',
         'HERLAND崔婶儿【初荷】白色羊毛花苞裙女秋季新款气质显瘦半身裙', 'HERLAND崔婶儿【剪秋】一字肩长袖T恤女秋季新款26修身显瘦打底衫',
         'HERLAND崔婶儿【加冕】加冕立体盘花刺绣衬衫女秋松弛感翻领上衣', 'HERLAND崔婶儿【劳拉羊毛版】半拉链开衫外套女秋季修身显瘦上衣',
         'HERLAND崔婶儿【包瘦的】羊毛针织衫女秋修身显瘦半开拉链打底衫', 'HERLAND崔婶儿【匹马】休闲百搭直筒裤女夏高腰抽绳宽松显瘦长裤',
         'HERLAND崔婶儿【千涧裤】优雅高级感灯笼裤女夏季宽松遮肉休闲裤', 'HERLAND崔婶儿【半开时】波浪边衬衫女秋设计感气质翻领长袖上衣',
         'HERLAND崔婶儿【单开门】高智感格纹大衣外套女秋冬季中长款毛呢', 'HERLAND崔婶儿【去度假】松弛设计感印花长裙女夏季通勤穿搭显瘦',
         'HERLAND崔婶儿【双宫】简约基础款撞色假两件针织短袖女夏季', 'HERLAND崔婶儿【双束】羊毛阔腿休闲裤女秋季新款26高腰显瘦裤子',
         'HERLAND崔婶儿【双眼皮】羊毛假两件长袖针织衫女秋百搭圆领上衣', 'HERLAND崔婶儿【双飞燕】双褶阔腿休闲裤女秋季通勤裤子高腰显瘦',
         'HERLAND崔婶儿【变革蓝绿】通勤翻领衬衫女秋设计感气质收腰上衣', 'HERLAND崔婶儿【只此青绿】复古羊毛印花半身裙女秋季A字大摆长裙',
         'HERLAND崔婶儿【可机洗真丝短裤】休闲百搭短裤女夏季时尚裤子', 'HERLAND崔婶儿【史迪奇】高智感翻领衬衫女秋冬修身显瘦长袖上衣',
         'HERLAND崔婶儿【吉维尼鸢尾】碎花法式连衣裙女夏新款V领收腰长裙', 'HERLAND崔婶儿【后浪】通勤白色翻领衬衫女秋松弛感气质长袖上衣',
         'HERLAND崔婶儿【吸咖装】高级感羊毛针织衫女秋冬款修身显瘦上衣', 'HERLAND崔婶儿【唐晶】松弛感抽绳直筒半身裙女秋季撞色腰边裙子',
         'HERLAND崔婶儿【回忆录】牦牛绒圆领针织衫女秋季松弛感宽松毛衣', 'HERLAND崔婶儿【士多啤梨】法式松弛感T恤女夏季宽松百搭显瘦短袖',
         'HERLAND崔婶儿【夏洛克】轻奢土耳其小羊皮风衣女秋复古长款皮衣', 'HERLAND崔婶儿【夜莺】丝绒扭结V领连衣裙女秋高级感修身显瘦长裙',
         'HERLAND崔婶儿【大V毛衣】100%牦牛绒圆领针织衫秋冬慵懒风上衣', 'HERLAND崔婶儿【大表姐】通勤羊毛阔腿西装裤女秋季垂坠感休闲裤',
         'HERLAND崔婶儿【天蓬】慵懒风羊毛大衣女秋冬季复古长款毛呢外套', 'HERLAND崔婶儿【夫妻共同财产】纯色T恤短袖夏季松弛感通勤穿搭女',
         'HERLAND崔婶儿【奶皮子】时尚短款翻领外套女秋季气质通勤上衣', 'HERLAND崔婶儿【奶糖裤】羊毛阔腿休闲裤女秋季26松弛感宽松裤子',
         'HERLAND崔婶儿【姑姑】轻奢优雅V领衬衫裙女夏季通勤松弛感连衣裙', 'HERLAND崔婶儿【威化】羊毛条纹针织衫女秋季松弛感宽松长袖上衣',
         'HERLAND崔婶儿【孝利pro】高级感天丝醋酸T恤女基础百搭显瘦短袖', 'HERLAND崔婶儿【孟菲斯】复古羊毛撞色条纹针织衫女松弛感宽松T恤',
         'HERLAND崔婶儿【小男孩】高级感慵懒七分阔腿裤女高腰显瘦气球裤', 'HERLAND崔婶儿【小白】韩式松弛感短款外套女秋慵懒百搭毛呢外套',
         'HERLAND崔婶儿【小苍兰】简约松弛感短袖T恤女夏季宽松透气上衣', 'HERLAND崔婶儿【屏风】复古优雅头层真皮半裙女秋季高腰气质A字裙',
         'HERLAND崔婶儿【巢】慵懒宽松毛衣套装女秋冬叠穿圆领绞花针织衫', 'HERLAND崔婶儿【巧乐兹】法式撞色一字肩荡领T恤女秋修身显瘦上衣',
]


def log(msg):
    print(msg, flush=True)


def _time_failed(rec, t_item, pub, sf):
    """失败的品也记耗时和分步计时（提速阶段 0：以前只有 DONE 的品有计时，看不到失败浪费的时间）。"""
    rec.setdefault('seconds', round(time.monotonic() - t_item))
    if 'timings' not in rec and pub is not None:
        rec['timings'] = timing_summary(pub.timings + (sf.timings if sf is not None else []))


def record(rec):
    with open(LEDGER, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


async def main():
    leaf2var = build_leaf_map(MATRIX)
    folders = []
    only = [x.strip() for x in os.environ.get('ONLY', '').split(',') if x.strip()]
    if only:
        # ONLY=片段1,片段2：只处理这些品（可不在 NAMES 里，如批1批2 的编辑补齐）；每个片段须唯一命中
        dirs = [p for p in MATERIAL.iterdir() if (p / '商品信息.json').is_file()]
        for frag in only:
            hits = [p for p in dirs if frag in p.name]
            if len(hits) != 1:
                raise SystemExit(f'ONLY 片段「{frag}」命中 {len(hits)} 个品，需唯一：{[h.name[:30] for h in hits[:5]]}')
            folders.append(hits[0])
    for n in ([] if only else NAMES):
        d = next(p for p in MATERIAL.iterdir() if n in p.name and (p / '商品信息.json').is_file())
        folders.append(d)
    # 台账已有 item_id：未完成 → 编辑页补齐；已完成（ok/sku_complete/updated）→ 跳过
    prior_by_name = {}
    latest_any = {}   # 每品最新一行（不论有无 item_id）——识别「提交中/结果不明」
    if LEDGER.is_file():
        for l in LEDGER.read_text(encoding='utf-8').splitlines():
            if l.strip():
                r = json.loads(l)
                latest_any[r['product']] = r
                if r.get('item_id'):
                    prior_by_name[r['product']] = r  # 后行覆盖前行（最新状态为准）
    out = (Path(tempfile.gettempdir()) / 'publish-real')
    out.mkdir(parents=True, exist_ok=True)
    results = {}
    stop = False
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(CDP)
        ref = next(p for c in browser.contexts for p in c.pages
                   if 'taobao' in p.url and 'tmall.com' not in p.url)
        tab = await ref.context.new_page()
        for i, folder in enumerate(folders, 1):
            name = folder.name[:30]
            prior = prior_by_name.get(folder.name)
            # REDO=1（须同时给 ONLY）：已 done 的品也走一遍编辑补齐（如补缺失的 SKU 颜色图）
            if prior and str(prior.get('status', '')) == 'done' and not (only and os.environ.get('REDO') == '1'):
                log(f'\n═══ [{i}/{len(folders)}] {name} 台账 done（回读过），跳过 ═══')
                results[name] = 'DONE'
                continue
            last = latest_any.get(folder.name) or {}
            if not prior and str(last.get('status', '')) in LEDGER_UNRESOLVED:
                # 已点提交但结果不明（2026-11-07 P0 防重复发布）：去仓库按商家编码对账后
                # 用 pipeline.py reconcile 补记 item_id 或 absent，才会再发
                log(f'\n═══ [{i}/{len(folders)}] {name} 结果不明（{last.get("error", "")[:40]}），'
                    f'跳过——先对账：pipeline.py reconcile <名称> <item_id|absent> ═══')
                results[name] = 'UNKNOWN(需对账)'
                continue
            if not prior:
                try:
                    _info = json.loads((folder / '商品信息.json').read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    _info = {}
                if _info and source_attrs_missing(_info):
                    # 11-10 用户定：Y 列（类目属性）为空的新品先跳过，不猜着填必填属性；不记台账（不算失败）
                    log(f'\n═══ [{i}/{len(folders)}] {name} {SKIP_NO_ATTRS} ═══')
                    results[name] = 'SKIP(类目属性空)'
                    continue
            # 11-10 用户定：源表有主图视频但缺文件/不合规 → 整个链接不发（新发、编辑补齐都不动），不记台账
            _vinfo = json.loads((folder / '商品信息.json').read_text(encoding='utf-8'))
            _vskip = video_skip_reason(folder, _vinfo)
            if _vskip:
                log(f'\n═══ [{i}/{len(folders)}] {name} {_vskip} ═══')
                results[name] = 'SKIP(视频)'
                continue
            mode = '编辑补齐' if prior else '真发'
            log(f'\n═══ {mode} [{i}/{len(folders)}] {name} ═══')
            # started：每品开始的墙钟时间（提速阶段 0：和上一品结束时间相减 = 品间空档）
            rec = {'product': folder.name, 'status': 'fail',
                   'started': __import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
            t_item = time.monotonic()
            pub = None
            sf = None
            try:
                info = json.loads((folder / '商品信息.json').read_text(encoding='utf-8'))
                cat = match_category(info, MATRIX)
                cat_id = (cat or {}).get('cat_id')
                leaf = str(info.get('category_path', '')).split('->')[-1].strip()
                variant, _brand = leaf2var.get((cat or {}).get('kb_leaf') or leaf, ('AB', False))
                rec.update({'cat_id': cat_id, 'variant': variant})
                if prior:
                    # 编辑页补齐：三卡图（含宝贝长图，竖图.jpg 今日采集齐）+ 属性（含可选）
                    # + 详情图 + SKU 表，一次提交；提交后回读验证，全过才记 done（codex P0 防幻影）
                    item_id = prior['item_id']
                    rec['item_id'] = item_id
                    log(f'  ↩️ 台账已有 {item_id} → 编辑页补齐')
                    await tab.goto(EDIT_URL.format(item_id=item_id), wait_until='domcontentloaded', timeout=30000)
                    await asyncio.sleep(10)
                    await guard_page(tab)  # 登录过期/风控/验证码 → 停批等人工
                    await tab.evaluate('document.querySelectorAll(\'[class*="PendantWrapper"]\').forEach(el => el.remove())')
                    try:
                        await tab.evaluate("""() => {
                            const b = [...document.querySelectorAll('button')].find(x => x.offsetParent && /我知道了/.test(x.textContent));
                            if (b) b.click(); }""")
                    except Exception:
                        pass
                    pub = RealPublisher(tab, folder, out, log, cat_entry=cat, dry=False, cat_id=cat_id,
                                        region=REGION)
                    try:
                        await pub.fill_images_11()      # 1:1：原图够数不动、裁剪图换原图、空卡点取
                    except Exception as e:
                        log(f'  ⚠️ 1:1 主图跳过: {type(e).__name__} {str(e)[:60]}')
                    try:
                        await pub.fill_long_image()     # 宝贝长图：卡空才补（2026-11-07 前编辑分支从没补过）
                    except Exception as e:
                        log(f'  ⚠️ 宝贝长图跳过: {type(e).__name__} {str(e)[:60]}')
                    rec['video'] = await pub.fill_video()   # 主图视频：已有不动；填不上整品失败（11-10）
                    await pub.fill_attributes()
                    await pub.fill_detail()
                    sf = SkuFiller(tab, folder, item_id, out, log, variant=variant, dry=False)
                    sf.fix_required = pub.fix_required_fields  # 保存报属性必填 → 按规则补填重提
                    sku_r = await sf.run(opened=True)
                    vr = await sf.verify_saved()
                    rec.update({'status': 'done' if vr['ok'] else 'fail_verify',
                                'sku': sku_r, 'verify': {k: v for k, v in vr.items() if k != 'ok'},
                                'notes': pub.notes + sf.notes,  # 非信息表来的值，人工检查必看
                            'seconds': round(time.monotonic() - t_item), 'timings': timing_summary(pub.timings + sf.timings),
                                'ts': __import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')})
                    results[name] = f"DONE {item_id}" if vr['ok'] else f'VERIFY-FAIL {item_id}'
                    log(f"  {'✅✅' if vr['ok'] else '⚠️'} {name} 编辑补齐{'完成（回读验证过）' if vr['ok'] else '（回读未过，待重跑）'}")
                    try:
                        await tab.close()
                        tab = await ref.context.new_page()
                    except Exception:
                        pass
                    if not stop:
                        record(rec)
                        await asyncio.sleep(8)
                    continue
                pub = RealPublisher(tab, folder, out, log, cat_entry=cat, dry=False, cat_id=cat_id,
                                        region=REGION)
                await pub.open_publish_by_catid()   # 类目+三卡图
                await pub.fill_title()
                await pub.fill_images_11()          # 已填自动跳过
                rec['video'] = await pub.fill_video()   # 主图视频（源表有才填；填不上不提交）
                await pub.fill_guide_title()
                await pub.fill_attributes()
                await pub.fill_price_stock()
                await pub.fill_logistics()
                await pub.set_warehouse()
                await pub.fill_detail()
                # 点提交前先落「提交中」：进程在点击后被杀，重跑也能识别、不重发
                pub.before_submit_click = lambda: record(
                    {'product': folder.name, 'status': 'submitting', 'cat_id': cat_id,
                     'ts': __import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')})
                item_id = await pub.submit()        # 真提交 → 仓库（结果不明抛 SubmitOutcomeUnknown）
                rec['item_id'] = item_id
                record({'product': folder.name, 'status': 'published', 'item_id': item_id,
                        'cat_id': cat_id, 'variant': variant})  # item_id 立即落盘，不等 SKU
                log(f'  ✅ 已提交仓库 itemId={item_id}，进入 SKU 补齐…')
                sf = SkuFiller(tab, folder, item_id, out, log, variant=variant, dry=False)
                sf.fix_required = pub.fix_required_fields  # 保存报属性必填 → 按规则补填重提
                sku_r = await sf.run()
                vr = await sf.verify_saved()        # 回读核验通过才算 done（旧实现记 ok 不回读）
                rec.update({'status': 'done' if vr['ok'] else 'fail_verify',
                            'sku': sku_r, 'verify': {k: v for k, v in vr.items() if k != 'ok'},
                            'notes': pub.notes + sf.notes,  # 非信息表来的值，人工检查必看
                            'seconds': round(time.monotonic() - t_item), 'timings': timing_summary(pub.timings + sf.timings),
                            'ts': __import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')})
                results[name] = f'DONE {item_id}' if vr['ok'] else f'VERIFY-FAIL {item_id}'
                log(f"  {'✅✅' if vr['ok'] else '⚠️'} {name} 发布+SKU{'完成（回读验证过）' if vr['ok'] else '（回读未过，待重跑）'}")
                # 用户建议：成功后关 tab 防堆积
                try:
                    await tab.close()
                    tab = await ref.context.new_page()
                    log(f'  ✅ tab 已关+新开（防堆积）')
                except Exception:
                    pass
            except AttentionRequired as e:
                clicked_unknown = pub is not None and pub.submit_clicked and not rec.get('item_id')
                rec.update({'status': 'unknown' if clicked_unknown else 'attention',
                            'error': f'{e.kind}: {e.detail}'})
                results[name] = f'ATTN {e.kind}' + ('（已点提交，结果不明）' if clicked_unknown else '')
                log(f'  ⚠️ 人工介入：{e.kind} {e.detail[:80]}')
                _time_failed(rec, t_item, pub, sf)
                record(rec)
                stop = True  # 登录/验证码挂了后续都会挂，停下等人工
            except Exception as e:
                rec['error'] = f'{type(e).__name__}: {str(e)[:160]}'
                if isinstance(e, SubmitOutcomeUnknown) or (
                        pub is not None and pub.submit_clicked and not rec.get('item_id')):
                    rec['status'] = 'unknown'   # 已点提交、未拿到 item_id：禁止自动重发
                results[name] = f'FAIL {type(e).__name__}' + ('（结果不明，需对账）' if rec['status'] == 'unknown' else '')
                log(f'  ❌ {rec["error"]}')
                traceback.print_exc()
                try:
                    await tab.evaluate(
                        "() => document.querySelectorAll('.next-overlay-backdrop, .next-overlay-wrapper.opened')"
                        ".forEach(e => e.remove())")
                except Exception:
                    pass
            if not stop:
                _time_failed(rec, t_item, pub, sf)
                record(rec)
                await asyncio.sleep(8)
            else:
                break
        await tab.close()
    log('\n' + '=' * 60)
    for k, v in results.items():
        log(f'  {k[:28]:30s} {v}')
    ok = sum(1 for v in results.values() if v.startswith(('OK', 'DONE')))   # 结果写的是 DONE，旧计数恒为 0
    log(f'计: ok={ok}/{len(results)}（详情见 {LEDGER}）')


asyncio.run(main())
