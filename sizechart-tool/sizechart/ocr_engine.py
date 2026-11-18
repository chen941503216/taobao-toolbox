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

    只支持文字正向的尺码截图（含横表）；调用方先统一处理 EXIF/裁切。
    min_score: 置信度过滤阈值（表格截图文字清晰，0.5 足够保召回）
    """
    # 尺码截图是正向排版；方向分类器会把短数字 90 翻转后误读为 06。
    result, _ = get_engine()(image_path, use_cls=False, text_score=min_score)
    items = []
    if result:
        for box, text, score in result:
            if score >= min_score:
                items.append(OcrItem(text=str(text).strip(), box=box, score=float(score)))
    items.sort(key=lambda it: (it.cy, it.cx))
    return items


def recognize_regions(image_path: str, boxes: list[tuple], min_score: float = 0.8) -> list[str]:
    """只对检测漏掉的表头/尺码格直接识别原图，不按邻行推测内容。"""
    import cv2
    import numpy as np
    from PIL import Image

    with Image.open(image_path) as image:
        pixels = np.array(image.convert('RGB'))[:, :, ::-1].copy()
    height, width = pixels.shape[:2]
    results = []
    for left, top, right, bottom in boxes:
        crop = pixels[max(0, int(top)):min(height, int(bottom)),
                      max(0, int(left)):min(width, int(right))]
        text = ''
        if crop.shape[0] >= 3 and crop.shape[1] >= 3:
            # 去掉大块背景，避免单字符在整格缩放时变得过小。
            border = np.concatenate((crop[0], crop[-1], crop[:, 0], crop[:, -1]))
            background = np.median(border, axis=0)
            foreground = np.max(np.abs(crop.astype(float) - background), axis=2) > 40
            ys, xs = np.where(foreground)
            if len(xs):
                crop = crop[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
                scale = max(1.0, 32 / crop.shape[0])
                crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
                crop = cv2.copyMakeBorder(crop, 6, 6, 6, 6, cv2.BORDER_CONSTANT,
                                          value=tuple(float(v) for v in background))
                recognized, _ = get_engine()(crop, use_det=False, use_cls=False)
                if recognized and len(recognized) == 1:
                    candidate, confidence = recognized[0][:2]
                    if confidence >= min_score:
                        text = str(candidate).strip()
        results.append(text)
    return results


if __name__ == "__main__":
    import sys

    for it in run_ocr(sys.argv[1]):
        print(f"({it.cx:7.1f},{it.cy:7.1f}) h={it.height:5.1f} w={it.width:6.1f} "
              f"s={it.score:.2f} {it.text!r}")
