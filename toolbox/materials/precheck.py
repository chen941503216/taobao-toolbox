"""七个模块的纯离线预检，复用上架侧与尺码表侧既有校验。"""
import json
import math
import re
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict

from PIL import Image

from toolbox.compat import setup_legacy_paths
from toolbox.models import MODULE_ORDER, Precheck
from .naming import content_fingerprint, fingerprint_files, image_space_name, video_space_name

setup_legacy_paths()
from task_runner.executors import taobao_list_real as legacy_images
from task_runner.executors import taobao_video as legacy_video
from sizechart.parse_chart import Chart
from sizechart.xls_surgery import validate_chart


@dataclass(frozen=True)
class MaterialSettings:
    # 默认值未经真实页面确认。视频宽高比沿用旧函数已内置的 2% 容差。
    max_image_bytes: int = 10 * 1024 * 1024
    ratio_tolerance: float = 0.02

    def __post_init__(self):
        if isinstance(self.max_image_bytes, bool) or not isinstance(self.max_image_bytes, int) or self.max_image_bytes <= 0:
            raise ValueError("图片文件大小上限必须是大于零的整数字节数")
        if isinstance(self.ratio_tolerance, bool) or not isinstance(self.ratio_tolerance, (int, float)) or not math.isfinite(self.ratio_tolerance) or not 0 <= self.ratio_tolerance < 1:
            raise ValueError("宽高比容差必须是 0 至 1 之间的有限数（不含 1）")


_FOLDERS = {"images_11": ("主图1x1", "1:1主图"),
            "images_34": ("主图3x4", "3:4主图"),
            "detail": ("详情图",), "sku_images": ("SKU图",)}
_RATIOS = {"images_11": 1.0, "images_34": 3 / 4, "long_image": 2 / 3}


def _choose(root, names, directory):
    candidates = [root / name for name in names if (root / name).exists()]
    if len(candidates) > 1:
        raise ValueError("新旧名称或多个素材同时存在，请只保留一套：{}".format("、".join(names)))
    if not candidates:
        return []
    source = candidates[0]
    if directory:
        if not source.is_dir():
            raise ValueError("{} 应是素材目录".format(source.name))
        return sorted((path for path in source.iterdir() if not path.name.startswith(".")), key=lambda path: path.name)
    if not source.is_file():
        raise ValueError("{} 应是素材文件".format(source.name))
    return candidates


def _check_image(path, settings):
    if not path.is_file():
        raise ValueError("{} 不是可读的图片文件".format(path.name))
    with path.open("rb") as stream:
        kind = legacy_images.sniff_image(stream.read(12))
    disguised = legacy_images.disguised_image(path)
    if disguised or kind not in ("jpeg", "png"):
        raise ValueError("{} 的真实格式为 {}，只接受 JPG/PNG".format(path.name, disguised or kind or "未知"))
    if path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
        raise ValueError("{} 扩展名不是 .jpg/.jpeg/.png".format(path.name))
    if path.stat().st_size > settings.max_image_bytes:
        raise ValueError("{} 超过图片大小上限 {} 字节".format(path.name, settings.max_image_bytes))
    size = legacy_images.image_size(path)
    if not size or min(size) <= 0:
        raise ValueError("{} 读不出有效图片尺寸".format(path.name))
    # 旧函数只查头。用已有 Pillow 依赖确认完整像素可读，避免截断图通过预检。
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        image.load()
    return size


def _images(task, module, settings):
    result = Precheck(module, "no_material", reasons=["无素材，跳过"])
    root = task.material_dir
    files = []
    try:
        files = _choose(root, ("长图.jpg", "竖图.jpg"), False) if module == "long_image" else _choose(root, _FOLDERS[module], True)
        if not files:
            return result
        result.fingerprint = fingerprint_files(files)
        if module in ("images_11", "images_34") and not 1 <= len(files) <= 5:
            raise ValueError("主图必须有 1 至 5 张，当前 {} 张".format(len(files)))
        accepted, notes = [], []
        colors = set()
        for path in files:
            width, height = _check_image(path, settings)
            if module in _RATIOS and abs(width / height - _RATIOS[module]) / _RATIOS[module] > settings.ratio_tolerance:
                raise ValueError("{} 宽高比不合格（{}×{}，目标 {}，容差 {:.1%}）".format(path.name, width, height, {"images_11": "1:1", "images_34": "3:4", "long_image": "2:3"}[module], settings.ratio_tolerance))
            if module == "detail" and legacy_images.detail_too_tall(path):
                notes.append("{} 高/宽 > 2，跳过超长图并备注".format(path.name))
                continue
            if module == "sku_images":
                color = path.stem
                if color.casefold() in colors:
                    raise ValueError("SKU 颜色文件名重复：{}".format(color))
                colors.add(color.casefold())
            accepted.append(path)
        result.files = accepted
        result.reasons = notes
        if not accepted:
            result.reasons.append("全部详情图均为超长图，无可用素材，跳过且不删除原图")
            return result
        result.status = "ready"
        result.payload = {"names": [image_space_name(task.item_id, module, i, path) for i, path in enumerate(accepted, 1)]}
        if module == "sku_images":
            result.payload["colors"] = [path.stem for path in accepted]
        return result
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        result.status, result.reasons, result.files = "invalid", [str(exc)], []
        return result


def _video(task):
    result = Precheck("video", "no_material", reasons=["无素材，跳过"])
    path = task.material_dir / "视频.mp4"
    if not path.exists():
        return result
    try:
        result.fingerprint = fingerprint_files([path])
        meta = legacy_video.parse_mp4(path)
        problems = legacy_video.video_problems(meta)
        if problems:
            raise ValueError("；".join(problems))
        result.status, result.reasons, result.files = "ready", [], [path]
        result.payload = {"metadata": meta, "name": video_space_name(task.item_id, path)}
    except (OSError, ValueError, struct.error, IndexError) as exc:
        result.status, result.reasons = "invalid", ["视频不合格：{}".format(exc)]
    return result


def _review_data(data):
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data.get("schema_version") != 1:
        raise ValueError("尺码表审核文件版本必须为 schema_version=1")
    if data.get("approved") is not True:
        raise ValueError("尺码表尚未审核通过，请先人工审核")
    stamp = data.get("reviewed_at")
    if not isinstance(stamp, str):
        raise ValueError("尺码表缺少有效审核时间 reviewed_at")
    try:
        datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("尺码表审核时间必须使用 ISO 8601 格式")
    headers, rows = data.get("headers"), data.get("rows")
    if not isinstance(headers, list) or not isinstance(rows, list) or any(not isinstance(row, list) for row in rows):
        raise ValueError("尺码表必须包含 headers 列头列表和 rows 二维列表")
    validate_chart(Chart(headers, rows))


def _size_chart(task, settings):
    result = Precheck("size_chart", "no_material", reasons=["无素材，跳过"])
    review = task.material_dir / "尺码表.json"
    try:
        images = _choose(task.material_dir, ("尺码表.png", "尺码表.jpg"), False)
        files = images + ([review] if review.exists() else [])
        if not files:
            return result
        result.fingerprint = fingerprint_files(files)
        if not review.is_file():
            raise ValueError("只有尺码截图，没有审核结果，请先人工审核")
        if not images:
            raise ValueError("缺少审核时使用的尺码截图，请恢复截图并重新审核")
        _check_image(images[0], settings)
        data = json.loads(review.read_text(encoding="utf-8"))
        _review_data(data)
        if data.get("screenshot_sha256") != content_fingerprint(images[0]):
            raise ValueError("尺码截图在审核后已变化或指纹缺失，请重新审核")
        result.status, result.reasons, result.files = "ready", [], files
        result.payload = {"headers": data["headers"], "rows": data["rows"],
                          "reviewed_at": data["reviewed_at"], "screenshot_sha256": data["screenshot_sha256"]}
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        result.status, result.reasons = "invalid", ["尺码表不合格：{}".format(exc)]
    return result


def save_reviewed_chart(screenshot, headers, rows, reviewed_at=None):
    """仅在调用方收到人工审核通过后调用。原样写数据，绝不生成占位值。"""
    screenshot = Path(screenshot)
    if screenshot.name not in ("尺码表.png", "尺码表.jpg"):
        raise ValueError("审核截图必须命名为 尺码表.png 或 尺码表.jpg")
    data = {"schema_version": 1, "approved": True,
            "reviewed_at": reviewed_at or datetime.now(timezone.utc).isoformat(),
            "screenshot_sha256": content_fingerprint(screenshot),
            "headers": headers, "rows": rows}
    _review_data(data)
    path = screenshot.parent / "尺码表.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    return path


def precheck_task(task, settings=None) -> Dict[str, Precheck]:
    settings = settings or MaterialSettings()
    if isinstance(settings, dict):
        settings = MaterialSettings(**settings)
    if not isinstance(task.item_id, str) or not re.fullmatch(r"[0-9]+", task.item_id):
        return {module: Precheck(module, "invalid", reasons=["宝贝ID 必须是纯数字文本"]) for module in MODULE_ORDER}
    if not task.material_dir.is_dir():
        return {module: Precheck(module, "invalid", reasons=["素材目录不存在或不是目录：{}".format(task.material_dir)]) for module in MODULE_ORDER}
    results = {}
    for module in MODULE_ORDER:
        if module == "video":
            results[module] = _video(task)
        elif module == "size_chart":
            results[module] = _size_chart(task, settings)
        else:
            results[module] = _images(task, module, settings)
    return results
