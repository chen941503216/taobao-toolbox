# -*- coding: utf-8 -*-
"""兼容旧导出接口；所有入口共用官方模板 XML 手术与校验规则。"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from .parse_chart import Chart
from .xls_surgery import TEMPLATE_PATH, write_surgery

TEMPLATE_DIR = TEMPLATE_PATH.parent


@dataclass
class WriteResult:
    path: Path
    dropped_fields: List[str] = field(default_factory=list)
    unmatched_sizes: List[str] = field(default_factory=list)


def write_chart(chart: Chart, product_name: str, out_dir: Optional[Path] = None,
                template_path: Optional[Path] = None) -> WriteResult:
    """生成 <商品名>.xls；不支持的尺码或非法数据在写文件前报错。"""
    path, dropped, unmatched = write_surgery(
        chart, product_name, out_dir,
        Path(template_path) if template_path else TEMPLATE_PATH)
    return WriteResult(path, dropped, unmatched)


if __name__ == "__main__":
    import sys
    from .parse_chart import parse_image

    result = write_chart(parse_image(sys.argv[1]), sys.argv[2])
    print("saved:", result.path)
