"""报告文件的本地边界与完整写入；不访问网络或浏览器。"""
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

from toolbox.gui.data_layout import checked_path


def run_directory(root, run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", run_id):
        raise ValueError("运行编号不合法")
    return checked_path(root, Path(root) / run_id, directory=True)


def proof_directory(run_dir, item_id):
    if not isinstance(item_id, str) or not re.fullmatch(r"[0-9]+", item_id):
        raise ValueError("宝贝ID不合法")
    path = checked_path(run_dir, Path(run_dir) / "proofs" / item_id, directory=True)
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def atomic_target(path):
    """在同目录完成写入再替换，异常保留旧文件并移除临时文件。"""
    path = Path(path).expanduser().absolute()
    checked_path(path.parent, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="." + path.name + "-", dir=str(path.parent))
    os.close(fd)
    temporary = Path(name)
    try:
        yield temporary
        # Windows 的 fsync/_commit 要求可写句柄；临时文件由本函数创建。
        with temporary.open("r+b") as stream:
            os.fsync(stream.fileno())
        checked_path(path.parent, path)
        os.replace(str(temporary), str(path))
    finally:
        temporary.unlink(missing_ok=True)


def atomic_text(path, text):
    with atomic_target(path) as temporary:
        temporary.write_text(text, encoding="utf-8")
    return Path(path)


def image_bytes(path, *, thumbnail=False):
    """解码后重新编码，移除 EXIF/PNG 文本等附带内容，不复制原始字节。"""
    from io import BytesIO
    from PIL import Image
    with Image.open(path) as original:
        original.load()
        image = original.convert("RGB")
        if thumbnail:
            image.thumbnail((400, 500))
        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()
