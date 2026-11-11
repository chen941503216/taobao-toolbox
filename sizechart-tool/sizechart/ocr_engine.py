# -*- coding: utf-8 -*-
"""RapidOCR 封装：图片 → [(text, box, score)]，box 为四点坐标。

模型内置在 rapidocr_onnxruntime 包内，完全离线。
"""
from dataclasses import dataclass
from typing import List, Optional

from rapidocr_onnxruntime import RapidOCR

_engine: Optional[RapidOCR] = None


def get_engine() -> RapidOCR:
    """懒加载单例（首次加载模型约 1-2 秒）。"""
    global _engine
    if _engine is None:
        _engine = RapidOCR()
    return _engine


@dataclass
class OcrItem:
    text: str
    box: List[List[float]]  # 四点 [[x,y]×4]
    score: float

    @property
    def cx(self) -> float:
        xs = [p[0] for p in self.box]
        return sum(xs) / 4.0

    @property
    def cy(self) -> float:
        ys = [p[1] for p in self.box]
        return sum(ys) / 4.0

    @property
    def height(self) -> float:
        ys = [p[1] for p in self.box]
        return max(ys) - min(ys)

    @property
    def width(self) -> float:
        xs = [p[0] for p in self.box]
        return max(xs) - min(xs)


def run_ocr(image_path: str, min_score: float = 0.5) -> List[OcrItem]:
    """对图片执行 OCR，返回按 y 再按 x 排序的识别项。

    min_score: 置信度过滤阈值（表格截图文字清晰，0.5 足够保召回）
    """
    result, _ = get_engine()(image_path)
    items = []
    if result:
        for box, text, score in result:
            if score >= min_score:
                items.append(OcrItem(text=str(text).strip(), box=box, score=float(score)))
    items.sort(key=lambda it: (it.cy, it.cx))
    return items


if __name__ == "__main__":
    import sys

    for it in run_ocr(sys.argv[1]):
        print(f"({it.cx:7.1f},{it.cy:7.1f}) h={it.height:5.1f} w={it.width:6.1f} "
              f"s={it.score:.2f} {it.text!r}")
