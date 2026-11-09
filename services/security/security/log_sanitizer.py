"""日志脱敏器（implementation-plan §9；硬性约束 6：日志经 security.log_sanitizer 脱敏）。

供桥/runner 复用：任何写日志/落库的文本先过 ``sanitize``。遮蔽方向是宁多勿漏——
无法判定的长串按敏感处理（***），普通业务文案（含中文、短标识、常规 URL）不误伤。
环境变量名（YUNDIAN_DESKTOP_SESSION_TOKEN）取合同包 ENV_NAMES，不另行硬编码。
PATTERNS 为有序映射（dict），消费方可按需追加扩展。
"""
import re
from typing import Match, Union

from yundian_contracts import ENV_NAMES

MASK = '***'

_SENSITIVE_KEYS = r'(?:token|cookie|password|passwd|pwd|secret|authorization|api[_-]?key|session[_-]?token)'


def _keep_or_mask_b64run(match: Match) -> Union[str, None]:
    """≥32 字符 base64/hex 混排串：同时含数字、大写、小写才遮蔽（避免误伤长单词/路径段）。"""
    run = match.group(0)
    if any(c.isdigit() for c in run) and any(c.isupper() for c in run) and any(c.islower() for c in run):
        return MASK
    return run


PATTERNS: dict = {
    # 1) 会话令牌环境变量的赋值（名字来自合同包；组：1=名 2=分隔 3=值）
    'env_session_token': re.compile(
        r"(?<![\w])(%s)(\s*[\"']?\s*[:=]+\s*)([^\s\"',;}]+)" % ENV_NAMES['DESKTOP_SESSION_TOKEN']
    ),
    # 2) 敏感键赋值：token=xxx / "token": "xxx" / password='xxx' / api_key:xxx
    #    值位置排除 Bearer（留给模式 3 处理，避免把头名当值遮一半）
    'assignment': re.compile(
        r"(?i)\b(%s)\b(\s*[\"']?\s*[:=]+\s*)([\"']?)((?![Bb]earer\b)[^\s\"',;}]+)\3" % _SENSITIVE_KEYS
    ),
    # 3) Bearer 凭证（Authorization: Bearer xxx）
    'bearer': re.compile(r'(?i)\b(bearer\s+)([A-Za-z0-9\-._~+/]+=*)'),
    # 4) ≥32 位十六进制串（sha256/拼接 uuid/api secret；纯 [a-f] 长词也会命中——安全方向，宁多勿漏）
    'hex32': re.compile(r'\b[0-9A-Fa-f]{32,}\b'),
    # 5) ≥32 字符 base64 形态长串（回调里再查类别混排，见 _keep_or_mask_b64run）
    'base64ish32': re.compile(r'(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{32,}(?![A-Za-z0-9+/=_-])'),
}


def sanitize(msg: str) -> str:
    """遮蔽消息中的敏感值：键名保留、值替换为 ***；非文本输入先 str() 化。"""
    text = msg if isinstance(msg, str) else str(msg)
    text = PATTERNS['env_session_token'].sub(r'\1\2' + MASK, text)
    text = PATTERNS['assignment'].sub(r'\1\2\3' + MASK + r'\3', text)
    text = PATTERNS['bearer'].sub(r'\1' + MASK, text)
    text = PATTERNS['hex32'].sub(MASK, text)
    text = PATTERNS['base64ish32'].sub(_keep_or_mask_b64run, text)
    return text
