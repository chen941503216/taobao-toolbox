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


def parse_expected_modules(raw):
    """解析并去重期望模块集合；任一条目缺失有效指纹、重复冲突或无法识别时返回 all_valid=False。"""
    if isinstance(raw, dict):
        items_by_mod = {}
        all_valid = bool(raw)
        for module, fp in raw.items():
            if module not in MODULE_ORDER:
                all_valid = False
                continue
            valid_fp = isinstance(fp, str) and bool(fp.strip())
            if not valid_fp:
                all_valid = False
            items_by_mod[module] = fp if valid_fp else ""
        modules = [{"module": m, "fingerprint": items_by_mod[m]} for m in MODULE_ORDER if m in items_by_mod]
        return modules, bool(modules) and all_valid
    if isinstance(raw, (list, tuple, set)):
        items_by_mod = {}
        all_valid = bool(raw)
        for entry in raw:
            if isinstance(entry, dict) and entry.get("module") in MODULE_ORDER:
                module = entry["module"]
                fp = entry.get("fingerprint")
                valid_fp = isinstance(fp, str) and bool(fp.strip())
            elif isinstance(entry, str) and entry in MODULE_ORDER:
                module, fp, valid_fp = entry, "", False
            else:
                all_valid = False
                continue
            if module in items_by_mod:
                all_valid = False
                if not valid_fp or items_by_mod[module] != fp:
                    items_by_mod[module] = ""
            else:
                if not valid_fp:
                    all_valid = False
                items_by_mod[module] = fp if valid_fp else ""
        modules = [{"module": m, "fingerprint": items_by_mod[m]} for m in MODULE_ORDER if m in items_by_mod]
        return modules, bool(modules) and all_valid
    return [], False
