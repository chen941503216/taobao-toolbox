# -*- coding: utf-8 -*-
"""OCR 结果 → 表格矩阵。

思路：
1. y 中心聚类成行（容差 = 0.6 × 中位文字高度）
2. 全部文字 x 中心做一维间隙聚类 → 列锚点
3. 每行文字按最近列锚点归位 → 二维矩阵
4. 丢标题/说明行（单项行），自动识别横排/竖排（尺码在列还是在行）
"""
from typing import List

from .ocr_engine import OcrItem, run_ocr, recognize_regions
from .parse_chart import normalize_size

# 尺码标签（含常见变体，归一在 parse_chart 做）
SIZE_RE = None  # 延迟导入 re

FIELD_KEYWORDS = ("身高", "体重", "围", "长", "宽", "高", "码", "寸", "size", "Size", "SIZE")


def _cluster_rows(items: List[OcrItem]) -> List[List[OcrItem]]:
    """按 y 中心聚类成行。"""
    if not items:
        return []
    heights = sorted(it.height for it in items)
    med_h = heights[len(heights) // 2] or 20.0
    tol = med_h * 0.6

    rows: List[List[OcrItem]] = []
    for it in sorted(items, key=lambda x: x.cy):
        if rows and abs(it.cy - sum(r.cy for r in rows[-1]) / len(rows[-1])) <= tol:
            rows[-1].append(it)
        else:
            rows.append([it])
    for r in rows:
        r.sort(key=lambda x: x.cx)
    return rows


def _column_anchors(items: List[OcrItem]) -> List[float]:
    """全部 x 中心一维间隙聚类 → 列锚点（升序）。"""
    xs = sorted(it.cx for it in items)
    if not xs:
        return []
    gaps = [b - a for a, b in zip(xs, xs[1:])]
    med_gap = sorted(gaps)[len(gaps) // 2] if gaps else 0.0
    # 列间距远大于同类文字抖动：以 2.5 倍中位间隙为分裂阈值，且不低于 25px
    threshold = max(med_gap * 2.5, 25.0)

    anchors = [xs[0]]
    for x in xs[1:]:
        if x - anchors[-1] > threshold:
            anchors.append(x)
        else:
            anchors[-1] = (anchors[-1] + x) / 2.0  # 原地平均，收紧锚点
    return anchors


def _looks_like_size(text: str) -> bool:
    import re
    global SIZE_RE
    if SIZE_RE is None:
        SIZE_RE = re.compile(r"^(均码|[SML]|\dX{0,3}L|X{1,4}[SL]|S-M|M-L|L-XL)$", re.I)
    t = normalize_size(text)
    return bool(SIZE_RE.match(t)) and len(t) <= 4


def _looks_like_field(text: str) -> bool:
    t = text.strip()
    return any(k in t for k in FIELD_KEYWORDS) and len(t) <= 8


def reconstruct(image_path: str, min_score: float = 0.5) -> List[List[str]]:
    """主入口：图片路径 → [['尺码','身高',...], ['XS','150-155',...], ...]

    返回规则：
    - 首行为列头，后续每行一个尺码（统一为「尺码竖列」方向）
    - 无法识别出表格时抛 ValueError
    """
    items = run_ocr(image_path, min_score)
    if len(items) < 6:
        raise ValueError(f"OCR 识别到 {len(items)} 个文字块，不像一张尺码表")

    rows = _cluster_rows(items)
    # 表格行 = 多项行；单项行（标题/说明）丢弃
    table_rows = [r for r in rows if len(r) >= 2]
    if len(table_rows) < 2:
        raise ValueError("未找到足够的数据行，请确认截图是完整表格")

    anchors = _column_anchors([it for r in table_rows for it in r])
    med_spacing = (anchors[-1] - anchors[0]) / max(len(anchors) - 1, 1) if len(anchors) > 1 else 0
    half_gap = med_spacing / 2.0

    grid: List[List[str]] = []
    row_centers = []
    for r in table_rows:
        cells = [""] * len(anchors)
        for it in r:
            best, best_d = -1, float("inf")
            for i, a in enumerate(anchors):
                d = abs(it.cx - a)
                if d < best_d:
                    best, best_d = i, d
            if best >= 0 and best_d <= max(half_gap, 30.0):
                cells[best] = (cells[best] + " " + it.text).strip()
        if any(cells):
            grid.append(cells)
            row_centers.append(sum(it.cy for it in r) / len(r))

    # 去掉全空列
    keep = [j for j in range(len(anchors)) if any(row[j] for row in grid)]
    grid = [[row[j] for j in keep] for row in grid]
    anchors = [anchors[j] for j in keep]

    # 全图检测容易漏掉短表头/单字符。用已定位的行列框直接读原图补漏。
    missing = [(r, c) for r, row in enumerate(grid) for c, value in enumerate(row)
               if not value and (r == 0 or c == 0) and (r, c) != (0, 0)]
    if missing and len(anchors) >= 2 and len(row_centers) >= 2:
        import re

        def edges(centers):
            return ([centers[0] - (centers[1] - centers[0]) / 2]
                    + [(a + b) / 2 for a, b in zip(centers, centers[1:])]
                    + [centers[-1] + (centers[-1] - centers[-2]) / 2])

        xs, ys = edges(anchors), edges(row_centers)
        boxes = [(xs[c], ys[r], xs[c + 1], ys[r + 1]) for r, c in missing]
        col_sizes = sum(_looks_like_size(row[0]) for row in grid[1:])
        row_sizes = sum(_looks_like_size(v) for v in grid[0][1:])
        # 补漏前可能只剩一个尺码；先按已有尺码方向选校验规则，补齐后再确认转置。
        horizontal = row_sizes > col_sizes
        for (r, c), text in zip(missing, recognize_regions(image_path, boxes)):
            is_size = (r == 0) if horizontal else (c == 0)
            if (_looks_like_size(text) if is_size else re.fullmatch(r'[\u4e00-\u9fff]{1,4}', text)):
                grid[r][c] = text

    # 方向检测：首列是尺码 → 竖表（目标形态）；首行是尺码 → 横表需转置
    first_col_sizes = sum(1 for row in grid[1:] if row and _looks_like_size(row[0]))
    first_row_sizes = sum(1 for v in grid[0][1:] if _looks_like_size(v))
    if first_row_sizes > first_col_sizes and first_row_sizes >= 2:
        grid = [list(t) for t in zip(*grid)]  # 转置：尺码变列
        # 转置后保证每行尾对齐：重新按首列排序无必要，保持原序

    # 列头行兜底：若首行不像列头（无字段词、且和数据行同构），找含字段词的行做列头
    header_row = grid[0]
    if not any(_looks_like_field(v) for v in header_row):
        for i, row in enumerate(grid[1:], start=1):
            if sum(1 for v in row if _looks_like_field(v)) >= 2:
                grid = [row] + grid[:i] + grid[i + 1:]
                break

    return grid


if __name__ == "__main__":
    import sys

    for row in reconstruct(sys.argv[1]):
        print(" | ".join(row))
