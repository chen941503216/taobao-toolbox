"""七个模块的纯离线预检，复用上架侧与尺码表侧既有校验。"""
import hashlib
import io
import os
import json
import math
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict

from PIL import Image

from toolbox.compat import setup_legacy_paths
from toolbox.core.validation import DEFAULT_MIN_ITEM_ID_DIGITS, validate_item_id, validate_min_item_id_digits
from toolbox.models import MODULE_ORDER, Precheck
from .naming import FingerprintCache, content_fingerprint, fingerprint_digests, fingerprint_files, image_space_name, video_space_name
from .order_manifest import natural_key as _natural_key, system_file as _system_file, read_module_order
from .scan import read_organizer_state
from toolbox.gui.data_layout import checked_path

setup_legacy_paths()
from task_runner.executors import taobao_list_real as legacy_images
from task_runner.executors import taobao_video as legacy_video
from sizechart.image_crop import corrected_image, validate_processing
from sizechart.parse_chart import Chart
from sizechart.xls_surgery import validate_chart


@dataclass(frozen=True)
class MaterialSettings:
    # 默认值未经真实页面确认。视频宽高比沿用旧函数已内置的 2% 容差。
    max_image_bytes: int = 10 * 1024 * 1024
    ratio_tolerance: float = 0.02
    max_image_name_length: int = 32
    min_item_id_digits: int = DEFAULT_MIN_ITEM_ID_DIGITS

    def __post_init__(self):
        validate_min_item_id_digits(self.min_item_id_digits)
        if isinstance(self.max_image_name_length, bool) or not isinstance(self.max_image_name_length, int) or self.max_image_name_length <= 0:
            raise ValueError("图片空间名长度上限必须是大于零的整数")
        if isinstance(self.max_image_bytes, bool) or not isinstance(self.max_image_bytes, int) or self.max_image_bytes <= 0:
            raise ValueError("图片文件大小上限必须是大于零的整数字节数")
        if isinstance(self.ratio_tolerance, bool) or not isinstance(self.ratio_tolerance, (int, float)) or not math.isfinite(self.ratio_tolerance) or not 0 <= self.ratio_tolerance < 1:
            raise ValueError("宽高比容差必须是 0 至 1 之间的有限数（不含 1）")


_FOLDERS = {"images_11": ("主图1x1", "1:1主图"),
            "images_34": ("主图3x4", "3:4主图"),
            "detail": ("详情图", "详情", "详情页"), "sku_images": ("SKU图",)}
_RATIOS = {"images_11": 1.0, "images_34": 3 / 4, "long_image": 2 / 3}


def _files_fingerprint(files, cache):
    # 无缓存时保留原公共函数的一参数调用，兼容既有调用方与故障注入。
    return fingerprint_files(files) if cache is None else fingerprint_files(files, cache=cache)


def find_root_entries(root, names):
    """按大小写无关匹配目录下一级托管文件或目录，保留符号链接供上层做安全边界校验。"""
    root = Path(root)
    if not root.is_dir():
        return []
    wanted = {name.casefold(): idx for idx, name in enumerate(names)}
    found = [entry for entry in root.iterdir() if entry.name.casefold() in wanted]
    found.sort(key=lambda p: (wanted[p.name.casefold()], p.name))
    return found


def _choose(root, names, directory, module=None):
    candidates = find_root_entries(root, names)
    for entry in candidates:
        checked_path(root, entry, directory=directory)
    if len(candidates) > 1:
        raise ValueError("新旧名称或多个素材同时存在，请只保留一套：{}".format("、".join(names)))
    if not candidates:
        return []
    source = candidates[0]
    if directory:
        if not source.is_dir():
            raise ValueError("{} 应是素材目录".format(source.name))
        manifest = source / ".order.json"
        if manifest.exists() or manifest.is_symlink():
            if module == "sku_images":
                raise ValueError("SKU图 按颜色文件名匹配，不支持 .order.json 排序文件")
            state = read_module_order(source)
            return [source / name for name in state["ordered_files"]]
        files = sorted((path for path in source.iterdir() if not _system_file(path)), key=_natural_key)
        for path in files:
            checked_path(root, path)
        return files
    if not source.is_file():
        raise ValueError("{} 应是素材文件".format(source.name))
    return candidates


def _check_image(path, settings):
    before = FingerprintCache._signature(path)
    with path.open("rb") as stream:
        def opened_signature():
            stat = os.fstat(stream.fileno())
            return (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_dev, stat.st_ino)
        if opened_signature() != before:
            raise ValueError(f"{path.name} 在图片校验期间发生变化，请重新预检")
        raw = stream.read(settings.max_image_bytes + 1)
        if opened_signature() != before:
            raise ValueError(f"{path.name} 在图片校验期间发生变化，请重新预检")
    if len(raw) > settings.max_image_bytes:
        raise ValueError(f"{path.name} 超过图片大小上限 {settings.max_image_bytes} 字节")
    kind = legacy_images.sniff_image(raw[:12])
    if kind not in ("jpeg", "png"):
        raise ValueError(f"{path.name} 的真实格式为 {kind or '未知'}，只接受 JPG/PNG")
    if path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
        raise ValueError(f"{path.name} 扩展名不是 .jpg/.jpeg/.png")
    with Image.open(io.BytesIO(raw)) as image:
        width, height = image.size
        image.verify()
    with Image.open(io.BytesIO(raw)) as image:
        image.load()
    if FingerprintCache._signature(path) != before:
        raise ValueError(f"{path.name} 在图片校验期间发生变化，请重新预检")
    return width, height, height / width > legacy_images.DETAIL_MAX_RATIO, hashlib.sha256(raw).hexdigest()


def _image_check_info(path, settings, cache):
    if cache is None:
        return _check_image(path, settings)
    return cache.check_image(path, settings.max_image_bytes, lambda: _check_image(path, settings))


def _images(task, module, settings, cache=None):
    result = Precheck(module, "no_material", reasons=["无素材，跳过"])
    root = task.material_dir
    files = []
    try:
        files = _choose(root, ("长图.jpg", "长图.png", "长图.jpeg", "竖图.jpg"), False) if module == "long_image" else _choose(root, _FOLDERS[module], True, module)
        if not files:
            if module in ("images_11", "images_34", "detail") and any(
                    (root / name / ".order.json").exists() for name in _FOLDERS[module]):
                result.reasons = ["全部图片已在 .order.json 中禁用，跳过"]
                result.fingerprint = None
            return result
        accepted, notes, ordered, accepted_digests = [], [], [], []
        colors = set()
        for path in files:
            width, height, too_tall, digest = _image_check_info(path, settings, cache)
            ordered.append((path.name, digest))
            if module in _RATIOS and abs(width / height - _RATIOS[module]) / _RATIOS[module] > settings.ratio_tolerance:
                raise ValueError("{} 宽高比不合格（{}×{}，目标 {}，容差 {:.1%}）".format(path.name, width, height, {"images_11": "1:1", "images_34": "3:4", "long_image": "2:3"}[module], settings.ratio_tolerance))
            if module == "detail" and too_tall:
                notes.append("{} 高/宽 > 2，跳过超长图并备注".format(path.name))
                continue
            if module == "sku_images":
                color = path.stem
                if color.casefold() in colors:
                    raise ValueError("SKU 颜色文件名重复：{}".format(color))
                colors.add(color.casefold())
            accepted.append(path)
            accepted_digests.append(digest)
        result.fingerprint = fingerprint_digests(ordered)
        # 先验证文件，让混入的普通非图片明确报告文件名，不能被张数错误盖住。
        if module in ("images_11", "images_34") and not 1 <= len(files) <= 5:
            raise ValueError("主图必须有 1 至 5 张，当前 {} 张".format(len(files)))
        result.files = accepted
        result.reasons = notes
        if not accepted:
            result.reasons.append("全部详情图均为超长图，无可用素材，跳过且不删除原图")
            return result
        result.status = "ready"
        result.payload = {"names": [image_space_name(task.item_id, module, i, path,
                                  max_stem_length=settings.max_image_name_length, digest=accepted_digests[i - 1])
                                  for i, path in enumerate(accepted, 1)],
                          "file_sha256s": accepted_digests}
        if module == "sku_images":
            result.payload["colors"] = [path.stem for path in accepted]
        return result
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        result.status, result.reasons, result.files = "invalid", [str(exc)], []
        return result


def _video(task, cache=None):
    result = Precheck("video", "no_material", reasons=["无素材，跳过"])
    path = task.material_dir / "视频.mp4"
    if not path.exists():
        return result
    try:
        result.fingerprint = _files_fingerprint([path], cache)
        meta = legacy_video.parse_mp4(path)
        problems = legacy_video.video_problems(meta)
        if problems:
            raise ValueError("；".join(problems))
        result.status, result.reasons, result.files = "ready", [], [path]
        result.payload = {"metadata": meta, "name": video_space_name(task.item_id, path, cache=cache)}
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


def _size_chart(task, settings, cache=None):
    result = Precheck("size_chart", "no_material", reasons=["无素材，跳过"])
    review = task.material_dir / "尺码表.json"
    try:
        images = _choose(task.material_dir, ("尺码表.png", "尺码表.jpg"), False)
        files = images + ([review] if review.exists() else [])
        if not files:
            return result
        result.fingerprint = _files_fingerprint(files, cache)
        if not review.is_file():
            raise ValueError("只有尺码截图，没有审核结果，请先人工审核")
        if not images:
            raise ValueError("缺少审核时使用的尺码截图，请恢复截图并重新审核")
        _image_check_info(images[0], settings, cache)
        data = json.loads(review.read_text(encoding="utf-8"))
        _review_data(data)
        if "processing" in data:
            validate_processing(data["processing"], corrected_image(images[0]).size)
        if data.get("screenshot_sha256") != content_fingerprint(images[0], cache):
            raise ValueError("尺码截图在审核后已变化或指纹缺失，请重新审核")
        result.status, result.reasons, result.files = "ready", [], files
        result.payload = {"headers": data["headers"], "rows": data["rows"],
                          "reviewed_at": data["reviewed_at"], "screenshot_sha256": data["screenshot_sha256"]}
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        result.status, result.reasons = "invalid", ["尺码表不合格：{}".format(exc)]
    return result


def save_reviewed_chart(screenshot, headers, rows, reviewed_at=None, *, processing=None):
    """仅在调用方收到人工审核通过后调用。原样写数据，绝不生成占位值。"""
    screenshot = Path(screenshot)
    if screenshot.name.casefold() not in ("尺码表.png", "尺码表.jpg"):
        raise ValueError("审核截图必须命名为 尺码表.png 或 尺码表.jpg")
    data = {"schema_version": 1, "approved": True,
            "reviewed_at": reviewed_at or datetime.now(timezone.utc).isoformat(),
            "screenshot_sha256": content_fingerprint(screenshot),
            "headers": headers, "rows": rows}
    if processing is not None:
        data["processing"] = validate_processing(processing, corrected_image(screenshot).size)
    _review_data(data)
    path = screenshot.parent / "尺码表.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if content_fingerprint(screenshot) != data["screenshot_sha256"]:
        temporary.unlink()
        raise ValueError("保存期间尺码截图发生变化，请重新审核")
    temporary.replace(path)
    return path


def precheck_module(task, module, settings=None, hash_cache=None):
    """仅检查一个模块；可共享显式缓存，不扫描或读取其他模块素材。"""
    if module not in MODULE_ORDER:
        raise ValueError("未知模块：{}".format(module))
    settings = settings or MaterialSettings()
    if isinstance(settings, dict):
        settings = MaterialSettings(**settings)
    try:
        validate_item_id(task.item_id, settings.min_item_id_digits)
    except ValueError as exc:
        return Precheck(module, "invalid", reasons=[str(exc)])
    if not task.material_dir.is_dir():
        return Precheck(module, "invalid", reasons=["素材目录不存在或不是目录：{}".format(task.material_dir)])
    try:
        binding = read_organizer_state(task.material_dir, min_item_id_digits=settings.min_item_id_digits).get('item_id')
        if binding and binding != task.item_id:
            raise ValueError('素材目录已绑定宝贝 ID {}，请从整理台重新同步任务'.format(binding))
    except (OSError, ValueError) as exc:
        return Precheck(module, "invalid", reasons=[str(exc)])
    if module == "video":
        return _video(task, hash_cache)
    if module == "size_chart":
        return _size_chart(task, settings, hash_cache)
    return _images(task, module, settings, hash_cache)


def precheck_task(task, settings=None, hash_cache=None) -> Dict[str, Precheck]:
    return {module: precheck_module(task, module, settings, hash_cache) for module in MODULE_ORDER}


class MaterialPrechecker:
    """默认引擎预检器：整品检查、单模块复查共用同一个哈希缓存。"""
    def __init__(self, settings=None):
        self.settings = settings or MaterialSettings()
        if isinstance(self.settings, dict):
            self.settings = MaterialSettings(**self.settings)
        self.hash_cache = FingerprintCache()

    def __call__(self, task):
        return precheck_task(task, self.settings, self.hash_cache)

    def check_module(self, task, module):
        return precheck_module(task, module, self.settings, self.hash_cache)
