# -*- coding: utf-8 -*-
"""矩阵 → 结构化尺码表：字段归一、数值清洗、尺码归一、可疑单元格标记。

可疑标记（suspects）不修改数据，只供 GUI 预览标红，由人确认。
"""
import re
from dataclasses import dataclass, field
from typing import List, Set, Tuple

# ── 字段词表：键=规范名，值=同义/近形变体 ─────────────────────────
FIELD_VOCAB = {
    "尺寸": ["尺码", "号型", "码数", "尺寸"],
    "身高": ["身高", "身局", "身向"],
    "体重": ["体重", "休重", "体量"],
    "胸围": ["胸围", "胸圉", "淘围"],
    "腰围": ["腰围", "腰圉", "膘围"],
    "臀围": ["臀围", "臀圉", "脊围"],
    "摆围": ["摆围", "擺围", "摆圉"],
    "裙围": ["裙围", "裙圉"],
    "裙长": ["裙长", "裙卡", "裙农"],
    "衣长": ["衣长", "衣卡", "衣农"],
    "肩宽": ["肩宽", "肩宠"],
    "袖长": ["袖长", "柚长", "袖卡"],
    "裤长": ["裤长", "裤卡"],
    "领围": ["领围", "领圉"],
    "大腿围": ["大腿围"],
    "裤脚围": ["裤脚围", "裤口围", "裤脚", "裤口"],
    "下摆围": ["下摆围", "下摆"],
    "均码": ["均码"],
}
_FLAT_VARIANTS = {v: k for k, vs in FIELD_VOCAB.items() for v in vs}
_NUMERIC_FIELDS = set(FIELD_VOCAB) - {"尺寸", "均码"}

SIZE_ALIASES = {
    "XXL": "2XL", "XXXL": "3XL", "XXXXL": "4XL", "XXXXXL": "5XL",
    "FREE": "均码", "F": "均码",
    "S/M": "S-M", "M/L": "M-L", "L/XL": "L-XL",
}

_DASHES = "－–—~～至"
_UNIT_TAIL = re.compile(r"(cm|CM|cM|Cm|kg|KG|Kg|kG|斤|厘米|公?斤)$")
_FULLWIDTH = str.maketrans("０１２３４５６７８９．", "0123456789.")


def edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > 2:
        return 3
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        for j in range(1, lb + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
        prev = cur
    return prev[lb]


def normalize_header(raw: str) -> Tuple[str, bool]:
    """列头归一：去单位/空白 → 词表精确 → 唯一最近(距离≤1)吸附。
    返回 (归一结果, 是否可疑)。"""
    h = re.sub(r"[\s\*（(\[【/\\].*?$", "", raw.strip())
    h = re.sub(r"(cm|CM|kg|KG|厘米|毫米|单位)[:：]?", "", h)
    if not h:
        return raw, True
    if h in _FLAT_VARIANTS:
        return _FLAT_VARIANTS[h], False
    # 唯一最近邻吸附（距离 1）
    best, best_d, dup = None, 99, False
    for v in _FLAT_VARIANTS:
        d = edit_distance(h, v)
        if d < best_d:
            best, best_d, dup = v, d, False
        elif d == best_d and v != best:
            dup = True
    if best is not None and best_d <= 1 and not dup and len(h) <= 5:
        return _FLAT_VARIANTS[best], best_d == 1
    # 不在词表：保留原文，按模板规则校验（≤4汉字，无数字/特殊字符）
    if re.search(r"[0-9a-zA-Z!-/:-@\[-`{-~]", h) or len(h) > 4:
        return h, True
    return h, False


def normalize_size(raw: str) -> str:
    s = raw.strip().upper().replace(" ", "")
    return SIZE_ALIASES.get(s, s)


_NUM_TOKEN = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_RANGE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)-([0-9]+(?:\.[0-9]+)?)$")


def normalize_value(raw: str) -> str:
    """数值清洗：全角→半角、破折号统一、去尾单位、数字内 O→0/l→1。"""
    v = raw.strip().translate(_FULLWIDTH)
    for d in _DASHES:
        v = v.replace(d, "-")
    v = _UNIT_TAIL.sub("", v).strip()
    if _NUM_TOKEN.match(v) or _RANGE.match(v):
        return v
    # 数字形 token 内的常见混淆字符修正
    fixed = re.sub(r"[OoＯ]", "0", v)
    fixed = re.sub(r"(?<=[0-9])[lI](?=[0-9.-])|(?<=[-])[lI]", "1", fixed)
    fixed = fixed.replace("，", ".").replace("、", ".")
    return fixed


def parse_number(v: str):
    """'64'→64.0；'150-165'→(150.0,165.0)；否则 None。"""
    m = _RANGE.match(v)
    if m:
        return (float(m.group(1)), float(m.group(2)))
    if _NUM_TOKEN.match(v):
        return float(v)
    return None


@dataclass
class Chart:
    headers: List[str]                  # 归一列头，[0] 固定为「尺寸」
    rows: List[List[str]]               # 每行 = [尺码, 值...]，与 headers 对齐
    suspects: Set[Tuple[int, int]] = field(default_factory=set)  # (行,列)；行=-1 表示列头行

    @property
    def value_headers(self) -> List[str]:
        return self.headers[1:]


def _check_trends(chart: Chart) -> None:
    """先逐格检查已知数值字段，再对足够长的数值列检查趋势。"""
    n = len(chart.rows)
    for j in range(1, len(chart.headers)):
        parsed = [parse_number(r[j]) for r in chart.rows]
        ok_idx = [i for i, p in enumerate(parsed) if p is not None]
        enough_numbers = len(ok_idx) >= max(3, n // 2)
        if chart.headers[j] not in _NUMERIC_FIELDS and not enough_numbers:
            continue  # 自定义纯文本列保持原文，不按数字标红
        # 列内混有解析失败的单元格 → 标记这些
        for i, p in enumerate(parsed):
            if p is None and chart.rows[i][j]:
                chart.suspects.add((i, j))
        if not enough_numbers:
            continue
        seq = [(i, parsed[i]) for i in ok_idx]

        def hi(p):
            return p[1] if isinstance(p, tuple) else p

        violations = set()
        for (i1, a), (i2, b) in zip(seq, seq[1:]):
            if hi(a) > hi(b) + 1e-9:  # 高值端点下降（允许相邻档区间相同，如 170-175/170-175）
                violations.add(i2)
        if 0 < len(violations) <= max(1, len(seq) // 3):
            chart.suspects.update((i, j) for i in violations)


def parse_grid(grid: List[List[str]]) -> Chart:
    if len(grid) < 2 or len(grid[0]) < 2:
        raise ValueError("表格至少需要列头行 + 一行数据")
    header_susp = []
    headers = []
    for h in grid[0]:
        nh, susp = normalize_header(h)
        headers.append(nh)
        if susp:
            header_susp.append(len(headers) - 1)
    if headers[0] not in ("尺寸",):
        headers[0] = "尺寸"  # 首列固定语义
    rows = []
    for r in grid[1:]:
        if not any(v.strip() for v in r):
            continue
        size = normalize_size(r[0]) if r[0] else ""
        vals = [normalize_value(v) if v else "" for v in r[1:]]
        rows.append([size] + vals)
    # 补齐列宽
    width = len(headers)
    for r in rows:
        while len(r) < width:
            r.append("")
        del r[width:]

    chart = Chart(headers=headers, rows=rows)
    _check_trends(chart)
    # 尺码标签漏识别（如单字符 L）：有数值但标签为空的行 → 标红待补
    for i, r in enumerate(rows):
        if not r[0] and any(v for v in r[1:]):
            chart.suspects.add((i, 0))
    # 可疑列头并入 suspects（行=-1 表示列头行）
    for j in header_susp:
        chart.suspects.add((-1, j))
    return chart


def parse_image(image_path: str) -> Chart:
    from .table_reconstruct import reconstruct
    return parse_grid(reconstruct(image_path))


if __name__ == "__main__":
    import sys

    c = parse_image(sys.argv[1])
    print(" | ".join(c.headers))
    for i, r in enumerate(c.rows):
        marks = " ".join(f"[{i},{j}]" for (ri, j) in c.suspects if ri == i)
        print(" | ".join(r), ("⚠ " + marks) if marks else "")
    print("suspects:", sorted(c.suspects))
