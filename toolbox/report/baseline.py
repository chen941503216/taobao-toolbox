"""留底是独立审计文件，可包含原有尺寸表值，不能写入事件日志。"""
import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from toolbox.compat import setup_legacy_paths
from toolbox.models import MODULE_ORDER
from toolbox.state.store import timestamp


def _credential_key(name):
    return re.search(r"cookie|token|password|passwd|pwd|secret|authorization|api.?key|session|credential|signature", name, re.I)


def _baseline_data(value):
    """保留原图地址和尺码证据；只移除凭证，不把内容哈希当作 token。"""
    if isinstance(value, dict):
        return {str(key): "***" if _credential_key(str(key)) else _baseline_data(entry)
                for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_baseline_data(entry) for entry in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, str):
        # URL 的用户名/密码和敏感查询字段不能落盘，其余地址保持逐字不变。
        if value.lower().startswith(("https://", "http://", "//")):
            try:
                parts = urlsplit(value)
                hostname = parts.hostname
            except ValueError:
                return "[无效URL]"
            clean_query = [(key, "***" if _credential_key(key) or key.lower() in {"key", "sign"}
                            or hostname in {"qyapi.weixin.qq.com", "oapi.dingtalk.com"} else entry)
                           for key, entry in parse_qsl(parts.query, keep_blank_values=True)]
            if parts.username is not None or parts.fragment or clean_query != parse_qsl(parts.query, keep_blank_values=True):
                return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path,
                                   urlencode(clean_query), ""))
            return value
        setup_legacy_paths()
        from security.log_sanitizer import PATTERNS
        # 复用旧凭证规则；不应用 hex32/base64ish32，避免破坏长地址/内容指纹。
        text = re.sub(r"https?://[^\s\"'<>]+", lambda match: _baseline_data(match.group(0)), value, flags=re.I)
        text = PATTERNS["env_session_token"].sub(r"\1\2***", text)
        text = PATTERNS["assignment"].sub(r"\1\2\3***\3", text)
        return PATTERNS["bearer"].sub(r"\1***", text)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def save_baseline(root, run_id, item_id, module, data, attempt=1):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
        raise ValueError("运行编号不能包含路径分隔符")
    if not re.fullmatch(r"[0-9]+", item_id) or module not in MODULE_ORDER:
        raise ValueError("留底的宝贝ID或模块不合法")
    if type(attempt) is not int or attempt < 1:
        raise ValueError("尝试次数必须是正整数")
    from toolbox.report.artifacts import run_directory
    from toolbox.gui.data_layout import checked_path
    directory = run_directory(root, run_id)
    path = checked_path(directory, directory / "baselines" / item_id / ("{}-{}.json".format(module, attempt)))
    path.parent.mkdir(parents=True, exist_ok=True)
    value = {"schema_version": 1, "run_id": run_id, "item_id": item_id,
             "module": module, "attempt": attempt, "captured_at": timestamp(),
             "data": _baseline_data(data)}
    # 同一尝试的留底不覆盖，避免后续动作抹掉删除前证据。
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return path
