"""唯一的旧包导入路径适配入口；导入不会启动浏览器。"""
import sys
import re
from pathlib import Path


# 图片身份是公开证据；仅放行已见 O1CN 文件名形态，不放行任意 URL、哈希或长串。
_PUBLIC_IMAGE_KEY = re.compile(
    r"(?<![A-Za-z0-9_!./+=-])O1CN[A-Za-z0-9]+_!![0-9]+"
    r"(?:-[A-Za-z0-9_-]+)?\.(?:jpe?g|png|webp)(?![A-Za-z0-9_!./+=-])",
    re.IGNORECASE,
)


def setup_legacy_paths():
    root = Path(__file__).resolve().parents[1]
    path = str(root / "sizechart-tool")
    if path not in sys.path:
        sys.path.insert(0, path)


def sanitize(message):
    from toolbox.core.sanitizer import PATTERNS, sanitize_raw
    text = str(message)
    # 必须先处理整段凭证上下文：token/cookie/password 的值即使像图片键也不能放行。
    text = PATTERNS['env_session_token'].sub(r'\1\2***', text)
    text = PATTERNS['assignment'].sub(r'\1\2\3***\3', text)
    text = PATTERNS['bearer'].sub(r'\1***', text)
    parts, start = [], 0
    for match in _PUBLIC_IMAGE_KEY.finditer(text):
        parts.extend((sanitize_raw(text[start:match.start()]), match.group(0)))
        start = match.end()
    parts.append(sanitize_raw(text[start:]))
    return ''.join(parts)
