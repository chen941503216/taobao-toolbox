"""HERLAND hlg_export(412品) → 素材五件套（纯CDN下载，零浏览器零风控）。
一行一SKU，按宝贝ID分组；视频跳过（v7 发布不用视频）。
用法: .venv/bin/python scripts/collect_from_hlg.py [n]   # n=前N品，默认全部；可续跑
      .venv/bin/python scripts/collect_from_hlg.py --backfill-expect
          # 只给已采集的品补写 image_expect（源表主图链接数），不下载、不改其他字段
      .venv/bin/python scripts/collect_from_hlg.py --backfill-code
          # 只给已采集的品补写 merchant_code（源表 F 列「商家编码」原值），不下载、不改其他字段
merchant_code（2026-11-07）：图片唯一名前缀取其首段（多编码空格分隔，412 品首段互不重复）；
发布侧 image_code() 解析，缺失退完整 product_id。
image_expect（A.6，2026-11-07）：源表里 3:4/1:1 主图各有几条链接 = 应有张数；
check 与发布按「本地张数 = 应有张数且 ≥1」判素材是否齐（不再写死 5 张）。
"""
import asyncio, json, re, sys, zipfile
import os
from pathlib import Path
from xml.etree import ElementTree as ET
import aiohttp

# 源表：默认 412 品那份；新导出表用环境变量 HLG_XLSX=路径 指定（2026-11-09，免得临时改代码）
XLSX = Path(os.environ.get('HLG_XLSX') or Path.home() / 'Downloads/hlg_export_4561412_261102155232_1_8364.xlsx')
# 2026-11-09：图片 CDN 改为按 User-Agent 协商格式——非浏览器 UA 即使 Accept 只写 jpeg 也回 WebP；
# 带浏览器 UA + Accept jpeg 才回真 JPEG（与以前采集到的同尺寸）。
BROWSER_UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 '
              '(KHTML, like Gecko) Version/14.0 Safari/605.1.15')
OUT = Path(os.environ.get('MATERIAL_ROOT') or Path.home() / 'Downloads' / '素材412')
COLS_34 = ['AY', 'AZ', 'BA', 'BB', 'BC']   # 3:4主图1-5
COLS_11 = ['AT', 'AU', 'AV', 'AW', 'AX']   # 1:1主图1-5

def load_groups():
    ns = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    z = zipfile.ZipFile(XLSX)
    shared = [''.join(t.text or '' for t in si.findall('.//m:t', ns))
              for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('m:si', ns)]
    sheet = ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
    rows = []
    for row in sheet.findall('.//m:row', ns):
        vals = {}
        for c in row.findall('m:c', ns):
            col = re.match(r'([A-Z]+)', c.get('r')).group(1)
            v = c.find('m:v', ns)
            if v is not None:
                vals[col] = shared[int(v.text)] if c.get('t') == 's' else v.text
        rows.append(vals)
    groups = {}
    for r in rows[1:]:
        pid = str(r.get('A', '')).strip()
        if pid:
            groups.setdefault(pid, []).append(r)
    return groups

def spec_color(spec):
    """规格里的颜色值。规格键有「颜色分类」「主要颜色」「颜色」几种（2026-11-07：旧版只认
    「颜色分类:」，其余存成「主要颜色雅致黑.jpg」，发布侧配不上 SKU 图）。"""
    m = re.search(r'(?:主要颜色|颜色分类|颜色)[:：]([^;]+)', spec or '')
    return m.group(1).strip() if m else str(spec or '').split(';')[0]


def build_product(pid, g):
    r0 = g[0]
    title = (r0.get('I') or '').replace(' ', '')
    skus = []
    for r in g:
        spec = str(r.get('AG', '')).strip()
        if not spec:
            continue
        skus.append({
            'color': spec_color(spec),
            'spec': spec,
            'price': str(r.get('AJ') or r0.get('R') or ''),
            'stock': str(r.get('AL') or '100'),
            'code': str(r.get('AM') or f'{pid[-6:]}p{len(skus)+1:03d}'),
            'sku_img': str(r.get('AR') or '').strip(),
        })
    return {
        'product_id': pid, 'title': title,
        'merchant_code': str(r0.get('F') or '').strip(),  # 商家编码（图片命名前缀）
        'category_path': r0.get('D', ''),
        'brand': r0.get('L', ''), 'price': str(r0.get('R') or ''),
        'material': r0.get('W', ''), 'attributes': r0.get('Y', ''),
        'shipping_from': r0.get('Z', '') or '浙江/湖州',
        'skus': skus,
    }, {c: str(r0.get(c, '')).strip() for c in COLS_34 + COLS_11}


def image_expect_of(imgs):
    """源表主图链接数（应有张数）。"""
    return {'m34': sum(1 for c in COLS_34 if imgs.get(c)),
            'm11': sum(1 for c in COLS_11 if imgs.get(c))}


def product_dir(info):
    return OUT / re.sub(r'[\\/:*?"<>|]', '', info['title'])[:40]


def backfill_expect():
    """已采集品补写 image_expect；只动这一个字段。"""
    done = absent = 0
    for pid, g in load_groups().items():
        info, imgs = build_product(pid, g)
        f = product_dir(info) / '商品信息.json'
        if not f.is_file():
            absent += 1
            continue
        cur = json.loads(f.read_text(encoding='utf-8'))
        exp = image_expect_of(imgs)
        if cur.get('image_expect', {}).get('m34') == exp['m34'] and \
                cur.get('image_expect', {}).get('m11') == exp['m11']:
            continue
        cur.setdefault('image_expect', {}).update(exp)
        f.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding='utf-8')
        done += 1
    print(f'image_expect 补写 {done} 品；未采集 {absent} 品')


def code_head(code):
    """商家编码首段（多编码按空白分隔取第一个）。"""
    parts = str(code or '').split()
    return parts[0] if parts else ''


def duplicate_code_heads(codes):
    """{pid: 商家编码} → {重复首段: [pid...]}；图片唯一名靠首段跨品不撞。"""
    seen = {}
    for pid, c in codes.items():
        h = code_head(c)
        if h:
            seen.setdefault(h, []).append(pid)
    return {h: ps for h, ps in seen.items() if len(ps) > 1}


def backfill_code():
    """已采集品补写 merchant_code；只动这一个字段。首段跨品重复时只报告、不写。"""
    groups = load_groups()
    codes = {pid: str(g[0].get('F') or '').strip() for pid, g in groups.items()}
    dups = duplicate_code_heads(codes)
    if dups:
        print(f'⚠️ 商家编码首段跨品重复，图片名会撞，先人工处理：{dups}')
        return
    done = absent = empty = 0
    for pid, g in groups.items():
        info, _ = build_product(pid, g)
        f = product_dir(info) / '商品信息.json'
        if not f.is_file():
            absent += 1
            continue
        if not info['merchant_code']:
            empty += 1
        cur = json.loads(f.read_text(encoding='utf-8'))
        if cur.get('merchant_code') == info['merchant_code']:
            continue
        cur['merchant_code'] = info['merchant_code']
        f.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding='utf-8')
        done += 1
    print(f'merchant_code 补写 {done} 品；源表为空 {empty} 品（发布退用 product_id）；未采集 {absent} 品')

def sniff_image(head: bytes) -> str:
    """按文件头认图片格式（与 taobao_list_real.sniff_image 相同；本脚本不依赖 task_runner）。"""
    if head[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    if head[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'webp'
    if head[:6] in (b'GIF87a', b'GIF89a'):
        return 'gif'
    return ''


async def dl(session, url, path, sem):
    if not url or path.exists():
        return False
    if not url.startswith('http'):
        url = 'https:' + url
    async with sem:
        try:
            # Accept 必须声明 image/jpeg——否则 CDN 协商返回 webp 内容伪装 .jpg 名，
            # 原生上传按内容校验直接拒（2026-11-05 实测教训，全库 4698 张返工）
            # 2026-11-09：只 Accept 已不够，CDN 还看 UA；存盘前按文件头核对，不是 JPEG/PNG 就不存
            # （当下载失败报出来，素材检查会拦），不再悄悄存成假 .jpg。
            async with session.get(url, headers={"Accept": "image/jpeg,image/png", "User-Agent": BROWSER_UA},
                                   timeout=aiohttp.ClientTimeout(total=30)) as r:
                if r.status == 200:
                    b = await r.read()
                    kind = sniff_image(b[:12])
                    if kind not in ('jpeg', 'png'):
                        print(f'  ⚠ 不是 JPG/PNG（{kind or "未知格式"}），不保存：{path.parent.name}/{path.name}', flush=True)
                        return False
                    if len(b) > 5000:
                        path.write_bytes(b)
                        return True
        except Exception:
            pass
        return False

async def collect_one(session, pid, g, sem):
    info, imgs = build_product(pid, g)
    info['image_expect'] = image_expect_of(imgs)
    d = product_dir(info)
    if (d / '商品信息.json').exists():
        return 'skip'
    for sub in ('3:4主图', '1:1主图', 'SKU图'):
        (d / sub).mkdir(parents=True, exist_ok=True)
    n = 0
    for i, c in enumerate(COLS_34, 1):
        n += await dl(session, imgs[c].split(',')[0], d / '3:4主图' / f'{i:02d}.jpg', sem)
    for i, c in enumerate(COLS_11, 1):
        n += await dl(session, imgs[c].split(',')[0], d / '1:1主图' / f'{i:02d}.jpg', sem)
    seen_img = set()
    for sk in info['skus']:
        u = sk.pop('sku_img').split(',')[0]
        if u and u not in seen_img:
            seen_img.add(u)
            safe = re.sub(r'[\\/:*?"<>|]', '', sk['color'])
            await dl(session, u, d / 'SKU图' / (safe + '.jpg'), sem)
    (d / '商品信息.json').write_text(json.dumps(info, ensure_ascii=False, indent=1))
    return f'ok {n}图 {len(info["skus"])}sku'

async def main():
    if '--backfill-expect' in sys.argv[1:]:
        backfill_expect()
        return
    if '--backfill-code' in sys.argv[1:]:
        backfill_code()
        return
    limit = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 10**9
    groups = load_groups()
    OUT.mkdir(exist_ok=True)
    pids = list(groups)[:limit]
    sem = asyncio.Semaphore(6)
    async with aiohttp.ClientSession() as session:
        ok = skip = fail = 0
        for i, pid in enumerate(pids):
            try:
                r = await collect_one(session, pid, groups[pid], sem)
                if r == 'skip':
                    skip += 1
                else:
                    ok += 1
                    print(f"[{i+1}/{len(pids)}] {r} {groups[pid][0].get('I','')[:26]}", flush=True)
            except Exception as e:
                fail += 1
                print(f"[{i+1}] FAIL {type(e).__name__} {str(e)[:60]}", flush=True)
            await asyncio.sleep(0.4)
        print(f"\n计: ok={ok} skip={skip} fail={fail} → {OUT}")

if __name__ == '__main__':  # batch_hlg 会 import 本模块取 load_groups，导入时不能开跑采集
    asyncio.run(main())
