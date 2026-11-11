"""界面、素材、状态和执行引擎共享的纯数据类型。"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

MODULE_ORDER = ("images_34", "images_11", "long_image", "video", "detail", "sku_images", "size_chart")
MODULE_LABELS = dict(zip(MODULE_ORDER, ("3:4 主图", "1:1 主图", "宝贝长图", "主图视频", "详情页图片", "SKU 图片", "商品尺寸表")))
STATUS_LABELS = {"pending": "待办", "no_material": "无素材", "invalid": "不合格", "done": "完成", "failed": "失败", "skipped": "已跳过", "attention": "待人工"}


@dataclass(frozen=True)
class Task:
    item_id: str
    material_dir: Path
    note: str = ""

    def __post_init__(self):
        object.__setattr__(self, "material_dir", Path(self.material_dir))


@dataclass
class Precheck:
    module: str
    status: str  # ready / no_material / invalid
    reasons: List[str] = field(default_factory=list)
    files: List[Path] = field(default_factory=list)
    fingerprint: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ScanResult:
    tasks: List[Task] = field(default_factory=list)
    unrecognized: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
