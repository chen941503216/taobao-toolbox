"""内容指纹和素材空间命名；不修改源文件。"""
import base64
import hashlib
import json
import os
import threading
from pathlib import Path

from toolbox.core.validation import validate_item_id


def _reliable_ctime():
    # Windows Python 3.11 中 st_ctime_ns 是创建时间，原地等长同 mtime 覆写须用内容摘要兜底。
    return os.name != "nt"


class FingerprintCache:
    """一次引擎会话内复用未变化文件的内容哈希；不在磁盘持久化。"""
    def __init__(self):
        self._lock = threading.RLock()
        self._entries = {}
        self._image_checks = {}

    def check_image(self, path, max_image_bytes, validate):
        """只缓存完整校验成功且读取期间未变化的图片，策略变化也重新校验。"""
        path = Path(path).resolve()
        before = self._signature(path)
        key = (str(path), before, max_image_bytes)
        reliable_ctime = _reliable_ctime()
        with self._lock:
            cached = self._image_checks.get(key)
        if cached is not None:
            if reliable_ctime:
                return cached
            if content_fingerprint(path) == cached[3] and self._signature(path) == before:
                return cached
        value = validate()
        if self._signature(path) != before or (not reliable_ctime and content_fingerprint(path) != value[3]):
            raise ValueError("{} 在图片校验期间发生变化，请重新预检".format(path.name))
        with self._lock:
            if len(self._image_checks) >= 4096:
                self._image_checks.pop(next(iter(self._image_checks)))
            self._image_checks[key] = value
            self.seed_fingerprint(path, value[3], before)
        return value

    @staticmethod
    def _signature(path):
        stat = path.stat()
        return (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_dev, stat.st_ino)

    def fingerprint(self, path):
        path = Path(path).resolve()
        before = self._signature(path)
        if _reliable_ctime():
            with self._lock:
                cached = self._entries.get(path)
                if cached is not None and cached[0] == before:
                    return cached[1]
        digest = content_fingerprint(path)
        if self._signature(path) != before:
            with self._lock:
                self._entries.pop(path, None)
            raise ValueError("{} 在计算指纹期间发生变化，请重新预检".format(path.name))
        with self._lock:
            if len(self._entries) >= 4096:
                self._entries.pop(next(iter(self._entries)))
            self._entries[path] = (before, digest)
        return digest

    def seed_fingerprint(self, path, digest, sig=None):
        resolved = Path(path).resolve()
        current_sig = sig if sig is not None else self._signature(resolved)
        with self._lock:
            if len(self._entries) >= 4096:
                self._entries.pop(next(iter(self._entries)))
            self._entries[resolved] = (current_sig, digest)

    def copy_file_state(self, old_resolved, old_sig, new_path):
        new_resolved = Path(new_path).resolve()
        new_sig = self._signature(new_resolved)
        if (new_sig[0], new_sig[1]) != (old_sig[0], old_sig[1]):
            return
        old_key = str(old_resolved)
        new_key = str(new_resolved)
        with self._lock:
            cached = self._entries.get(old_resolved)
            if cached is not None and cached[0] == old_sig:
                if len(self._entries) >= 4096:
                    self._entries.pop(next(iter(self._entries)))
                self._entries[new_resolved] = (new_sig, cached[1])
            for (path_str, cached_sig, max_bytes), result in list(self._image_checks.items()):
                if path_str == old_key and cached_sig == old_sig:
                    if len(self._image_checks) >= 4096:
                        self._image_checks.pop(next(iter(self._image_checks)))
                    self._image_checks[(new_key, new_sig, max_bytes)] = result


def content_fingerprint(path, cache=None):
    if cache is not None:
        return cache.fingerprint(path)
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint_files(files, cache=None):
    """调用者提供顺序；路径搬家不变，文件名和内容变化会改变指纹。"""
    ordered = [[Path(path).name, content_fingerprint(path, cache)] for path in files]
    return fingerprint_digests(ordered)


def fingerprint_digests(ordered):
    encoded = json.dumps(ordered, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _item_id(item_id):
    # 最少位数由任务入口的设置决定；命名只再次检查语法，不另造规则。
    return validate_item_id(item_id, min_item_id_digits=1)


_IMAGE_CODES = {"images_34": "m34", "images_11": "m11", "long_image": "lg",
                "detail": "dt", "sku_images": "sku"}


def image_space_name(item_id, module, index, path, *, max_stem_length=32, cache=None, digest=None):
    """ID_种类短码_两位序号_8位内容指纹。默认上限未经真实页面确认。"""
    _item_id(item_id)
    if module not in _IMAGE_CODES:
        raise ValueError("图片种类不正确")
    if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= 99:
        raise ValueError("图片两位序号必须是 1 至 99 的整数")
    if isinstance(max_stem_length, bool) or not isinstance(max_stem_length, int) or max_stem_length <= 0:
        raise ValueError("图片空间名长度上限必须是大于零的整数")
    stem = "{}_{}_{:02d}_{}".format(item_id, _IMAGE_CODES[module], index,
                                   (digest or content_fingerprint(path, cache))[:8])
    if len(stem) > max_stem_length:
        raise ValueError("{} 图片空间名主干 {} 字符，超过设置上限 {}；不能截断宝贝ID或指纹".format(
            Path(path).name, len(stem), max_stem_length))
    return stem + Path(path).suffix.lower()


def video_space_name(item_id, path, *, cache=None):
    """短 ID 保留可读前缀；超过 14 位沿用 v + 19 位 Base32 哈希。

    主干恒为 20 字符；有限长度指纹只能提供概率意义上的唯一性。
    """
    _item_id(item_id)
    content = content_fingerprint(path, cache)
    encoded = json.dumps([item_id, "video", 1, content], separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).digest()
    fingerprint = base64.b32encode(digest).decode("ascii").lower()
    if len(item_id) <= 14:
        return item_id + "_" + fingerprint[:19 - len(item_id)] + ".mp4"
    return "v" + fingerprint[:19] + ".mp4"
