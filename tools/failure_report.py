"""跑批问题汇总（2026-11-09）：从本机台账里挑出没成功的品，按错误归类，附截图路径，
可直接发成 GitHub Issue（私有库 chen941503216/taobao-autolist），两台电脑的问题集中到一处给 Claude 看。

用法（在仓库根目录）：
  .venv/bin/python tools/failure_report.py                       # 今天 0 点以来，只打印
  .venv/bin/python tools/failure_report.py --since "2026-11-09 17:00"
  .venv/bin/python tools/failure_report.py --issue               # 打印并发成一条 Issue（要 gh 已登录）
机器名默认取电脑名，可用环境变量 MACHINE=二号机 覆盖。

只读台账，不碰店铺、不改台账。只报每个品「最新一行」仍是失败的（后来重跑成功的不报）。
"""
import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PUBLISH = REPO / 'scripts' / 'publish_ledger.jsonl'
PREUPLOAD = REPO / 'scripts' / 'preupload_ledger.jsonl'
SHOTS = Path(tempfile.gettempdir()) / 'publish-real' / 'shots'
GH_REPO = 'chen941503216/taobao-autolist'
OK = {'done', 'ready', 'reconciled_absent'}


def rows(path: Path):
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def when(r) -> str:
    return str(r.get('started') or r.get('ts') or '')


def latest_bad(path: Path, since: str, kind: str):
    """每个品最新一行；最新一行是失败且发生在 since 之后的才算。"""
    last = OrderedDict()
    for r in rows(path):
        if kind == 'preupload' and r.get('type') != 'product':
            continue
        if not r.get('product'):
            continue
        last[r['product']] = r
    bad = []
    for name, r in last.items():
        st = str(r.get('status') or '')
        if st in OK or st.startswith('published') or st == 'submitting':
            continue
        if when(r) < since:
            continue
        bad.append({'kind': kind, 'product': name, 'status': st, 'when': when(r),
                    'item_id': r.get('item_id'),
                    'error': str(r.get('error') or r.get('note') or '').strip()})
    return bad


def signature(err: str) -> str:
    """归类用：去掉数字、品名片段，取第一行前 60 字。"""
    first = err.splitlines()[0] if err else '（台账没写原因）'
    first = re.sub(r'[A-Za-z]*\d[\w.]*', '#', first)
    first = re.sub(r'【[^】]*】', '【…】', first)
    return first[:60]


def shots_of(product: str):
    d = SHOTS / product[:24]
    if not d.is_dir():
        return d, []
    pngs = sorted(p.name for p in d.glob('*.png'))
    return d, pngs


def build(since: str, machine: str):
    bad = latest_bad(PUBLISH, since, 'publish') + latest_bad(PREUPLOAD, since, 'preupload')
    groups = OrderedDict()
    for b in sorted(bad, key=lambda x: x['when']):
        groups.setdefault((b['kind'], signature(b['error'])), []).append(b)
    lines = [f'**机器**：{machine}　**时间段**：{since} 之后　**问题品**：{len(bad)}', '']
    if not bad:
        lines.append('没有失败的品。')
    for (kind, sig), items in groups.items():
        lines.append(f'### {"发布" if kind == "publish" else "预传"}：{sig}（{len(items)} 品）')
        lines.append('')
        lines.append('```')
        lines.append(items[0]['error'][:600] or '（台账没写原因）')
        lines.append('```')
        for b in items:
            d, pngs = shots_of(b['product'])
            extra = f'　宝贝ID {b["item_id"]}' if b['item_id'] else '　（台账无宝贝ID）'
            lines.append(f'- {b["when"]}　`{b["status"]}`　{b["product"]}{extra}')
            if pngs:
                lines.append(f'  - 截图 `{d}`：{"、".join(pngs[-6:])}')
        lines.append('')
    lines.append('> 由 `tools/failure_report.py` 从本机台账生成。截图只在本机，Claude 需要时请把图发过来。')
    return len(bad), '\n'.join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='跑批问题汇总')
    ap.add_argument('--since', default=datetime.now().strftime('%Y-%m-%d 00:00'))
    ap.add_argument('--issue', action='store_true', help='发成 GitHub Issue')
    a = ap.parse_args(argv)
    machine = os.environ.get('MACHINE') or socket.gethostname().split('.')[0]
    n, body = build(a.since, machine)
    print(body)
    if a.issue:
        if n == 0:
            print('\n没有问题品，不发 Issue。')
            return 0
        title = f'[{machine}] 跑批问题 {datetime.now().strftime("%m-%d %H:%M")}（{n} 品）'
        r = subprocess.run(['gh', 'issue', 'create', '-R', GH_REPO, '--title', title, '--body', body],
                           capture_output=True, text=True)
        print(r.stdout.strip() or r.stderr.strip())
        return r.returncode
    return 0


if __name__ == '__main__':
    sys.exit(main())
