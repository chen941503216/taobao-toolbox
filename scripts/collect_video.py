"""主图视频下载 + 核对：源表「新版视频1」列 → 素材目录/视频.mp4，并写入 商品信息.json 的 video 字段。

只下 CDN（cloud.video.taobao.com），不开浏览器、不碰店铺。规则见 task_runner/executors/taobao_video.py：
- 按表头名「新版视频1」找列；按宝贝ID（A 列）↔ 商品信息.json product_id 一一对应找素材目录。
- 已有 视频.mp4 但没核对过的（11-10 前 collect_detail 按标题前 20 字找目录下的）：
  用 HEAD 的 Content-Length 和本地大小比对，一致才认；不一致 → 旧文件改名 视频_旧.mp4，重下。
- 下载先写 .part，核对文件头/时长/宽高比/清晰度后再改名落位；不合规也落位，但 video.problems 记原因
  （发布侧据此整个链接不发，用户定）。
- 源表某链接没有视频而素材里有 视频.mp4：不删，只报告（发布时不带）。

用法（仓库根目录）：
  .venv/bin/python scripts/collect_video.py --plan           # 只列要做什么
  .venv/bin/python scripts/collect_video.py                  # 全部（缺的下，已有的核对）
  .venv/bin/python scripts/collect_video.py --only 宝贝ID[,宝贝ID...]
源表：HLG_XLSX=路径[,路径...]（默认本机两份 hlg 导出表）；素材根 MATERIAL_ROOT。
台账：scripts/video_ledger.jsonl（追加写）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET

REPO = Path(__file__).resolve().parents[1]
for _p in (REPO / 'services' / 'task-runner', REPO / 'services',
           REPO / 'packages' / 'contracts' / 'python'):
    sys.path.insert(0, str(_p))

from task_runner.executors.taobao_video import (  # noqa: E402
    SOURCE_COLUMN, VIDEO_FILE, md5_of, parse_mp4, video_problems)

MATERIAL = Path(os.environ.get('MATERIAL_ROOT') or Path.home() / 'Downloads' / '素材412')
DEFAULT_XLSX = [Path.home() / 'Downloads' / 'hlg_export_4561412_261102155232_1_8364.xlsx',
                Path.home() / 'Downloads' / 'hlg_export_4561412_261102160021_3_5342.xlsx']
LEDGER = Path(__file__).parent / 'video_ledger.jsonl'
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36')
HEADERS = {'User-Agent': UA, 'Referer': 'https://sell.publish.tmall.com/'}  # 不带会 490（11-09 实测）
ALLOWED_HOST = 'cloud.video.taobao.com'
NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


# ── 纯逻辑（单测覆盖）────────────────────────────────────────────────────────

def read_rows(xlsx: Path) -> List[Dict[str, str]]:
    z = zipfile.ZipFile(xlsx)
    try:
        shared = ["".join(t.text or "" for t in si.findall(".//m:t", NS))
                  for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS)]
    except KeyError:
        shared = []
    sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    rows = []
    for row in sheet.findall(".//m:row", NS):
        d: Dict[str, str] = {}
        for c in row.findall("m:c", NS):
            col = re.match(r"([A-Z]+)", c.get("r")).group(1)
            v = c.find("m:v", NS)
            if v is None:
                t = c.find(".//m:t", NS)
                val = t.text if t is not None else None
            else:
                val = shared[int(v.text)] if c.get("t") == "s" else v.text
            if val is not None:
                d[col] = val
        rows.append(d)
    return rows


def video_urls(rows: List[Dict[str, str]]) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
    """→ ({宝贝ID: 视频地址}, {宝贝ID: [互相矛盾的多个地址]})。表头按名字找「新版视频1」。
    一个链接多行（每 SKU 一行）地址应相同；不同 → 记冲突，该链接不取。"""
    if not rows:
        return {}, {}
    head = rows[0]
    col = next((c for c, v in head.items() if str(v).strip() == SOURCE_COLUMN), None)
    if col is None:
        raise RuntimeError(f'源表没有「{SOURCE_COLUMN}」列')
    seen: Dict[str, set] = {}
    for r in rows[1:]:
        pid = str(r.get('A', '')).strip()
        url = str(r.get(col, '') or '').split(',')[0].strip()
        if pid and url:
            seen.setdefault(pid, set()).add(url)
    urls = {p: next(iter(s)) for p, s in seen.items() if len(s) == 1}
    conflicts = {p: sorted(s) for p, s in seen.items() if len(s) > 1}
    return urls, conflicts


def video_kinds(rows: List[Dict[str, str]]) -> Dict[str, str]:
    """{宝贝ID: 「新版视频1类型」}（如 宝贝讲解）；没有这列返回空。发布页默认类型对不上时登记备注。"""
    if not rows:
        return {}
    col = next((c for c, v in rows[0].items() if str(v).strip() == SOURCE_COLUMN + '类型'), None)
    if col is None:
        return {}
    out: Dict[str, str] = {}
    for r in rows[1:]:
        pid = str(r.get('A', '')).strip()
        if pid and r.get(col):
            out.setdefault(pid, str(r[col]).strip())
    return out


def url_ok(url: str) -> bool:
    m = re.match(r'https?://([^/]+)/', url)
    return bool(m) and m.group(1) == ALLOWED_HOST and url.lower().split('?')[0].endswith('.mp4')


def folders_by_pid(root: Path) -> Dict[str, Path]:
    out: Dict[str, Path] = {}
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        f = d / '商品信息.json'
        if d.is_dir() and f.is_file():
            try:
                pid = str(json.loads(f.read_text(encoding='utf-8')).get('product_id') or '').strip()
            except ValueError:
                continue
            if pid:
                if pid in out:
                    raise RuntimeError(f'两个素材目录是同一个宝贝ID {pid}：{out[pid].name} / {d.name}')
                out[pid] = d
    return out


def plan_action(folder: Path, info: Dict[str, Any], url: str, kind: str = '') -> str:
    """'skip' 已核对过且文件没变；'verify' 有文件没核对（或换了地址/类型）；'download' 没文件。"""
    p = folder / VIDEO_FILE
    v = info.get('video') or {}
    if p.is_file():
        if (v.get('url') == url and v.get('size') == p.stat().st_size
                and v.get('source_pid') == info.get('product_id') and (v.get('kind') or '') == kind):
            return 'skip'
        return 'verify'
    return 'download'


def video_record(pid: str, url: str, path: Path, kind: str = '') -> Dict[str, Any]:
    meta = parse_mp4(path)
    return {'source_pid': pid, 'url': url, 'kind': kind, 'file': VIDEO_FILE, 'size': path.stat().st_size,
            'md5': md5_of(path), 'duration': meta['duration'], 'width': meta['width'],
            'height': meta['height'], 'container': meta['container'],
            'problems': video_problems(meta),
            'checked': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}


def write_info_video(folder: Path, rec: Dict[str, Any]) -> None:
    f = folder / '商品信息.json'
    info = json.loads(f.read_text(encoding='utf-8'))
    info['video'] = rec
    f.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding='utf-8')


def ledger(rec: Dict[str, Any]) -> None:
    rec = {'ts': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), **rec}
    with open(LEDGER, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


# ── 网络 ────────────────────────────────────────────────────────────────────

async def remote_size(http, url: str) -> Optional[int]:
    import aiohttp
    async with http.head(url, headers=HEADERS, allow_redirects=True,
                         timeout=aiohttp.ClientTimeout(total=30)) as r:
        if r.status != 200:
            raise RuntimeError(f'HEAD {r.status}')
        n = r.headers.get('Content-Length')
        return int(n) if n and n.isdigit() else None


async def download(http, url: str, dest: Path) -> None:
    import aiohttp
    part = dest.with_name('.' + dest.name + '.part')
    try:
        async with http.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=600)) as r:
            if r.status != 200:
                raise RuntimeError(f'GET {r.status}')
            want = r.headers.get('Content-Length')
            n = 0
            with open(part, 'wb') as f:
                async for chunk in r.content.iter_chunked(1 << 16):
                    f.write(chunk)
                    n += len(chunk)
            if want and want.isdigit() and int(want) != n:
                raise RuntimeError(f'下载不全 {n}/{want}')
        with open(part, 'rb') as f:
            if f.read(12)[4:8] != b'ftyp':
                raise RuntimeError('下回来的不是 mp4（文件头不对）')
        os.replace(part, dest)
    finally:
        if part.exists():
            part.unlink()


async def handle(http, sem, pid: str, url: str, folder: Path, action: str, kind: str = '') -> Dict[str, Any]:
    dest = folder / VIDEO_FILE
    async with sem:
        if action == 'verify':
            size = await remote_size(http, url)
            if size is not None and size == dest.stat().st_size:
                rec = video_record(pid, url, dest, kind)
                write_info_video(folder, rec)
                return {'status': 'verified', 'problems': rec['problems']}
            old = dest.with_name('视频_旧.mp4')
            os.replace(dest, old)
            note = f'本地 {old.stat().st_size} ≠ 源 {size}，旧文件改名 视频_旧.mp4'
            await download(http, url, dest)
            rec = video_record(pid, url, dest, kind)
            write_info_video(folder, rec)
            return {'status': 'replaced', 'note': note, 'problems': rec['problems']}
        await download(http, url, dest)
        rec = video_record(pid, url, dest, kind)
        write_info_video(folder, rec)
        return {'status': 'downloaded', 'problems': rec['problems']}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', help='宝贝ID，逗号分隔')
    ap.add_argument('--plan', action='store_true', help='只列计划，不下载')
    args = ap.parse_args()

    xlsxs = [Path(x) for x in os.environ['HLG_XLSX'].split(',')] if os.environ.get('HLG_XLSX') else DEFAULT_XLSX
    urls: Dict[str, str] = {}
    conflicts: Dict[str, List[str]] = {}
    kinds: Dict[str, str] = {}
    for x in xlsxs:
        rows = read_rows(x)
        for pid, k in video_kinds(rows).items():
            kinds.setdefault(pid, k)
        u, c = video_urls(rows)
        for pid, url in u.items():
            if pid in urls and urls[pid] != url:
                conflicts[pid] = sorted({urls[pid], url})
            urls.setdefault(pid, url)
        conflicts.update(c)
    for pid in conflicts:
        urls.pop(pid, None)
    only = {s.strip() for s in args.only.split(',') if s.strip()} if args.only else None
    folders = folders_by_pid(MATERIAL)

    todo: List[Tuple[str, str, Path, str]] = []
    no_folder, bad_url = [], []
    for pid, url in sorted(urls.items()):
        if only and pid not in only:
            continue
        if not url_ok(url):
            bad_url.append(pid)
            continue
        folder = folders.get(pid)
        if folder is None:
            no_folder.append(pid)
            continue
        info = json.loads((folder / '商品信息.json').read_text(encoding='utf-8'))
        todo.append((pid, url, folder, plan_action(folder, info, url, kinds.get(pid, ''))))
    # 源表没视频、素材里却有 视频.mp4 → 只报告
    stray = [pid for pid, d in folders.items()
             if (d / VIDEO_FILE).is_file() and pid not in urls and (not only or pid in only)]

    count = {a: sum(1 for t in todo if t[3] == a) for a in ('download', 'verify', 'skip')}
    print(f'源表 {len(xlsxs)} 份，有视频的链接 {len(urls)}；本次：下载 {count["download"]}、'
          f'核对 {count["verify"]}、已核对跳过 {count["skip"]}')
    for label, lst in (('源表同一链接视频地址互相矛盾（不取）', list(conflicts)),
                       ('视频地址不是 cloud.video.taobao.com 的 mp4（不取）', bad_url),
                       ('素材里找不到这个宝贝ID的目录', no_folder),
                       ('源表没视频、素材里却有 视频.mp4（发布不带，未删）', stray)):
        if lst:
            print(f'⚠ {label}：{len(lst)} 个 {lst[:8]}')
    if args.plan:
        for pid, _u, folder, act in todo:
            if act != 'skip':
                print(f'  {act:8} {pid} {folder.name[:30]}')
        return 0

    import aiohttp
    sem = asyncio.Semaphore(3)
    fails = 0
    async with aiohttp.ClientSession() as http:
        async def one(pid, url, folder, act):
            nonlocal fails
            if act == 'skip':
                return
            try:
                res = await handle(http, sem, pid, url, folder, act, kinds.get(pid, ''))
            except Exception as e:  # noqa: BLE001
                fails += 1
                res = {'status': 'fail', 'err': str(e)[:200]}
            ledger({'pid': pid, 'dir': folder.name, 'url': url, 'action': act, **res})
            mark = '❌' if res['status'] == 'fail' else ('⚠' if res.get('problems') or res['status'] == 'replaced' else '✅')
            extra = res.get('err') or res.get('note') or '；'.join(res.get('problems') or [])
            print(f'{mark} {res["status"]:10} {pid} {folder.name[:24]} {extra}', flush=True)
        await asyncio.gather(*(one(*t) for t in todo))
    print(f'完成，失败 {fails}；台账 {LEDGER}')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
