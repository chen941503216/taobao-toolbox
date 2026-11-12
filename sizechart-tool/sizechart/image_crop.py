"""Pure image coordinates and schema-1 processing validation (no GUI imports)."""
from PIL import Image, ImageOps


def validate_crop_box(box, image_size):
    if box is None:
        return None
    if not isinstance(box, (list, tuple)) or len(box) != 4 or any(type(v) is not int for v in box):
        raise ValueError("裁切坐标必须为四个整数")
    left, top, right, bottom = box
    width, height = image_size
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        raise ValueError("裁切区域超出原图范围")
    if right - left < 8 or bottom - top < 8:
        raise ValueError("裁切区域太小，请完整框选尺码表")
    return list(box)


def validate_processing(processing, image_size):
    if not isinstance(processing, dict) or set(processing) != {"version", "crop_box", "weight_jin_to_kg"}:
        raise ValueError("尺码表 processing 字段不合格")
    if type(processing["version"]) is not int or processing["version"] != 1:
        raise ValueError("尺码表 processing version 必须为 1")
    if type(processing["weight_jin_to_kg"]) is not bool:
        raise ValueError("体重换算选项必须为布尔值")
    return {"version": 1, "crop_box": validate_crop_box(processing["crop_box"], image_size),
            "weight_jin_to_kg": processing["weight_jin_to_kg"]}


def corrected_image(image_path):
    with Image.open(image_path) as image:
        return ImageOps.exif_transpose(image).convert("RGB")

