"""内容指纹和素材空间命名；不修改源文件。"""
import base64
import hashlib
import json
import re
from pathlib import Path

from toolbox.models import MODULE_ORDER


def content_fingerprint(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint_files(files):
    """调用者提供顺序；将文件名和文件内容哈希编码后再做 SHA256。

    排除绝对路径，迁移素材目录不会触发重做；保留文件名以识别 SKU 颜色改名。
    """
    ordered = [[Path(path).name, content_fingerprint(path)] for path in files]
    encoded = json.dumps(ordered, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _item_id(item_id):
    if not isinstance(item_id, str) or not re.fullmatch(r"[0-9]+", item_id):
        raise ValueError("宝贝ID 必须是纯数字文本")
    return item_id


def image_space_name(item_id, module, index, path):
    _item_id(item_id)
    if module not in MODULE_ORDER or module in ("video", "size_chart"):
        raise ValueError("图片种类不正确")
    if isinstance(index, bool) or not isinstance(index, int) or index < 1:
        raise ValueError("图片序号必须是大于零的整数")
    return "{}_{}_{:03d}_{}{}".format(
        item_id, module, index, content_fingerprint(path), Path(path).suffix.lower())


def video_space_name(item_id, path):
    """v + 19 位小写 Base32(SHA256([ID, video, 1, 内容SHA256])) + .mp4。

    主干恒为 20 字符，有效指纹 95 位；ID 和内容变化均影响名字。
    和所有有限长度哈希一样，唯一性为概率保证，而非无碰撞的数学承诺。
    """
    _item_id(item_id)
    encoded = json.dumps([item_id, "video", 1, content_fingerprint(path)], separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).digest()
    return "v" + base64.b32encode(digest).decode("ascii").lower()[:19] + ".mp4"
