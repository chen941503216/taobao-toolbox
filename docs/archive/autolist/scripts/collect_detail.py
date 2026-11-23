"""素材补采（详情图 + 竖图/透明图）→ 素材412/<品>/。

链路（只读 + CDN 直下，不碰任何编辑控件）：
  详情图: partEdit 装修页 #sell-field-descRepublicOfSell img（DOM 序=详情序）
          → 剔 .svg/tfs → 去缩略后缀 → 裸链直下（750px 全尺寸 JPEG）
  竖图/透明图: hlg 导出表 BI/BJ 列裸链直下（800×1200 全尺寸）
  视频: 2026-11-10 起不在这里下，改用 scripts/collect_video.py（按宝贝ID一一对应 + 合规检查）

按资产缺失增量补齐：详情图已存在则不重开装修页；单品根目录支持。
用法: .venv/bin/python scripts/collect_detail.py [N] [--only 宝贝ID[,宝贝ID...]]
  N=前 N 品（默认 5 试跑）；台账 scripts/detail_ledger.jsonl。
  源表默认 412 品那份；新导出表用 HLG_XLSX=路径 指定（2026-11-10）。
  前提：Chrome（CDP 19222）里已在 HERLAND 会话打开任一商品的装修页（partEdit）。
"""
import asyncio, json, os, re, sys, zipfile
from pathlib import Path
from typing import Optional
from xml.etree import ElementTree as ET
import aiohttp
from playwright.async_api import async_playwright

MATERIAL = Path.home() / "Downloads/素材412"
LEDGER = Path(__file__).parent / "detail_ledger.jsonl"
CDP = "http://127.0.0.1:19222"
EDIT = "https://sell.publish.tmall.com/tmall/partEdit/publish.htm?partEditScene=material&itemId={pid}"

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
IMG_HEADERS = {"User-Agent": UA, "Accept": "image/jpeg,image/png"}
VIDEO_HEADERS = {"User-Agent": UA, "Referer": "https://sell.publish.tmall.com/"}


def load_groups():
    """hlg 导出表 → {宝贝ID: 首行列dict}（含 I标题/BI竖图/BJ透明图/CC视频）。"""
    xlsx = Path(os.environ.get("HLG_XLSX") or Path.home() / "Downloads/hlg_export_4561412_261102155232_1_8364.xlsx")
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    z = zipfile.ZipFile(xlsx)
    shared = ["".join(t.text or "" for t in si.findall(".//m:t", ns))
              for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns)]
    sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    groups = {}
    for row in sheet.findall(".//m:row", ns)[1:]:
        d = {}
        for c in row.findall("m:c", ns):
            col = re.match(r"([A-Z]+)", c.get("r")).group(1)
            v = c.find("m:v", ns)
            if v is not None:
                d[col] = shared[int(v.text)] if c.get("t") == "s" else v.text
        pid = str(d.get("A", "")).strip()
        if pid and pid not in groups:
            groups[pid] = d
    return groups


# 装修页详情图清单（只读）：DOM 序、绝对 src
IMGS_JS = """
    () => {
        const f = document.querySelector('#sell-field-descRepublicOfSell');
        if (!f) return null;
        return [...f.querySelectorAll('img')].map(i => i.src).filter(Boolean);
    }
"""


def clean_src(src: str) -> Optional[str]:
    """缩略后缀 → 裸链；平台资产（svg/tfs横幅/tps）返回 None。"""
    if '.svg' in src or '/tfs/TB' in src or 'tps-' in src:
        return None
    m = re.search(r'\.(jpg|jpeg|png|webp)_[\w.]*$', src)
    if m:
        base = src[:m.start()] + ('.jpg' if m.group(1) != 'png' else '.png')
        return base
    return src


def record(rec):
    with open(LEDGER, "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def find_material_folder(title: str, pid: str = "") -> Path:
    """先按宝贝ID（商品信息.json 的 product_id）找素材目录；没有再按标题前 20 字找，仍无则按标题建目录。

    2026-11-10：只按标题前 20 字会认错——【老肩巨猾】长裙/背心前 20 字相同，长裙的详情图/竖图/
    透明图/视频/导购标题全写进了背心目录。按标题回退时，跳过已登记成别的宝贝ID的目录。"""
    if pid:
        for d in sorted(MATERIAL.iterdir()):
            f = d / "商品信息.json"
            if d.is_dir() and f.is_file():
                try:
                    if str(json.loads(f.read_text(encoding="utf-8")).get("product_id") or "") == pid:
                        return d
                except ValueError:
                    pass
    t = title.replace(" ", "")
    for d in sorted(MATERIAL.iterdir()):
        f = d / "商品信息.json"
        if pid and f.is_file():
            try:
                other = str(json.loads(f.read_text(encoding="utf-8")).get("product_id") or "")
            except ValueError:
                other = ""
            if other and other != pid:
                continue
        if d.is_dir() and t[:20] in d.name.replace(" ", ""):
            return d
    safe = re.sub(r'[\\/:*?"<>|]', '', title)[:40]
    d = MATERIAL / safe
    d.mkdir(parents=True, exist_ok=True)
    return d


async def dl(http, sem, url: str, dest: Path, headers, min_bytes: int) -> bool:
    if not url or dest.exists():
        return bool(url)
    async with sem:
        try:
            async with http.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=60)) as r:
                if r.status == 200:
                    b = await r.read()
                    # 2026-11-10：CDN 曾按 UA 回 WebP（主图 56 品被拒）。图片按文件头核对，WebP/GIF 不存
                    if min_bytes < 100000 and (b[:4] == b"RIFF" and b[8:12] == b"WEBP" or b[:6] in (b"GIF87a", b"GIF89a")):
                        print(f"  ⚠ 不是 JPG/PNG，不保存：{dest.parent.name}/{dest.name}", flush=True)
                        return False
                    if len(b) > min_bytes:
                        dest.write_bytes(b)
                        return True
        except Exception:
            pass
        return False


async def fetch_details(http, sem, tab, pid: str, folder: Path) -> int:
    """装修页抓详情图（已存在则跳过页面访问）。返回本品详情图数。"""
    dest_dir = folder / "详情图"
    if dest_dir.is_dir() and any(dest_dir.iterdir()):
        return len(list(dest_dir.iterdir()))
    srcs = await tab.evaluate(IMGS_JS)
    if srcs is None:
        raise RuntimeError("无 #sell-field-descRepublicOfSell（可能未登录/页面改版）")
    urls, seen = [], set()
    for s in srcs:
        base = clean_src(s)
        if base and base not in seen:
            seen.add(base)
            urls.append(base)
    if not urls:
        raise RuntimeError(f"清洗后 0 图（原始 {len(srcs)}）")
    dest_dir.mkdir(parents=True, exist_ok=True)
    # 串行下载保顺序编号；aiohttp keep-alive 下单图很快
    ok = 0
    for j, u in enumerate(urls, 1):
        if await dl(http, sem, u, dest_dir / f"{j:02d}.jpg", IMG_HEADERS, 5000):
            ok += 1
    if ok < len(urls):
        raise RuntimeError(f"详情下载不全 {ok}/{len(urls)}")
    # 应有张数落到商品信息.json（A.6）：check/回读按它核对详情图张数
    info_path = folder / "商品信息.json"
    if info_path.is_file():
        info = json.loads(info_path.read_text(encoding='utf-8'))
        info.setdefault('image_expect', {})['detail'] = len(urls)
        info_path.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding='utf-8')
    return ok


async def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    limit = int(args[0]) if args and args[0].isdigit() else 5
    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
    only_set = {x.strip() for x in only.split(",") if x.strip()} if only else None

    groups = load_groups()
    todo = [(pid, g) for pid, g in groups.items() if (not only_set or pid in only_set)]
    if not only_set:
        todo = todo[:limit]
    print(f"目标 {len(todo)} 品", flush=True)
    if not todo:
        return

    sem = asyncio.Semaphore(6)
    stats = {"ok": 0, "fail": 0}
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(CDP)
        # 复用装修页所在 context（HERLAND 无痕会话）；新开 tab 导航，不动用户窗口
        ref = next((p for c in browser.contexts for p in c.pages if "partEdit" in p.url), None)
        if ref is None:
            print("❌ 未找到装修页——请先在无痕窗口打开任一 HERLAND 商品装修页再跑")
            return
        tab = await ref.context.new_page()

        async with aiohttp.ClientSession() as http:
            for i, (pid, g) in enumerate(todo):
                title = str(g.get("I") or pid).replace(" ", "")
                print(f"\n[{i+1}/{len(todo)}] {pid} {title[:28]}", flush=True)
                try:
                    folder = find_material_folder(title, pid)
                    # ① 详情图（装修页，重资产）——只在缺时访问
                    need_page = not (folder / "详情图").is_dir() or not any((folder / "详情图").iterdir())
                    if need_page:
                        await tab.goto(EDIT.format(pid=pid), wait_until="domcontentloaded", timeout=30000)
                        await asyncio.sleep(8)
                    n_detail = await fetch_details(http, sem, tab, pid, folder)
                    # ② 竖图/透明图（xlsx 裸链，缺啥补啥；视频见 collect_video.py）
                    assets = {}
                    for col, name, headers, min_b in (
                        ("BI", "竖图.jpg", IMG_HEADERS, 5000),
                        ("BJ", "透明图.png", IMG_HEADERS, 5000),
                    ):
                        url = str(g.get(col) or "").split(",")[0].strip()
                        if url and await dl(http, sem, url, folder / name, headers, min_b):
                            assets[name] = True
                        elif not url:
                            assets[name] = None  # 源表无值
                        else:
                            raise RuntimeError(f"{name} 下载失败")
                    # ③ 导购标题回填（J 列 → 商品信息.json.guide_title，已有则跳过）
                    guide = str(g.get("J") or "").strip()
                    info_path = folder / "商品信息.json"
                    if guide and info_path.is_file():
                        info = json.loads(info_path.read_text(encoding='utf-8'))
                        if not info.get("guide_title"):
                            info["guide_title"] = guide
                            info_path.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding='utf-8')
                    record({"pid": pid, "title": title, "detail_n": n_detail,
                            "assets": {k: bool(v) for k, v in assets.items()},
                            "dir": str(folder), "status": "ok"})
                    stats["ok"] += 1
                    have = [k for k, v in assets.items() if v]
                    print(f"  ✅ 详情{ n_detail }张 + {have}", flush=True)
                except Exception as e:
                    stats["fail"] += 1
                    record({"pid": pid, "title": title, "status": "fail", "err": str(e)[:120]})
                    print(f"  ❌ {type(e).__name__}: {str(e)[:100]}", flush=True)
                await asyncio.sleep(4)
            await tab.close()
    print(f"\n计: ok={stats['ok']} fail={stats['fail']} 台账: {LEDGER}")

if __name__ == "__main__":   # 2026-11-10：以前没守卫，被 import 就会开跑采集
    asyncio.run(main())
