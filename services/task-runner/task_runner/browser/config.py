"""浏览器会话配置（A+B，implementation-plan §15）。

profile 目录按店铺隔离并强制 0700；start_url 一律经 security.outbound_guard 校验
（仅 http/https、拒绝 localhost/环回/私有/保留地址），且不做 DNS 解析。
"""

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

from security.outbound_guard import assert_url_allowed
from yundian_contracts import (
    BROWSER_CHANNEL,
    BROWSER_DEFAULT_TIMEOUT_MS,
    BROWSER_LOGIN_WAIT_S,
    BROWSER_SLOW_MO_MS,
    ENV_NAMES,
    TAOBAO_SELLER_ON_SALE_URL,
)

_SHOP_ID_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')


@dataclass(frozen=True)
class BrowserConfig:
    profile_dir: Path
    start_url: str
    channel: str = BROWSER_CHANNEL
    headless: bool = False
    slow_mo_ms: int = BROWSER_SLOW_MO_MS
    default_timeout_ms: int = BROWSER_DEFAULT_TIMEOUT_MS
    login_wait_s: int = BROWSER_LOGIN_WAIT_S
    wait_url_contains: Optional[str] = None
    capture_after_s: Optional[int] = None


def default_data_dir(env: Mapping[str, str]) -> Path:
    override = env.get(ENV_NAMES['DESKTOP_DATA_DIR'])
    if override:
        return Path(override).expanduser()
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'YundianAI'
    if sys.platform.startswith('win'):
        base = env.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
        return Path(base) / 'YundianAI'
    return Path.home() / '.local' / 'share' / 'YundianAI'


def _require_absolute(path: Path, label: str) -> Path:
    expanded = path.expanduser()
    if not expanded.is_absolute():
        raise ValueError('{} 必须是绝对路径: {}'.format(label, expanded))
    return expanded


def _normalize_shop_id(shop_id: Optional[str]) -> str:
    if shop_id is None:
        return 'default'
    if not _SHOP_ID_RE.fullmatch(shop_id) or shop_id in ('.', '..'):
        raise ValueError('shop_id 只允许字母/数字/._- 且长度 1-64: {!r}'.format(shop_id))
    return shop_id


def resolve_profile_dir(shop_id: Optional[str], env: Mapping[str, str]) -> Path:
    normalized = _normalize_shop_id(shop_id)
    override = env.get(ENV_NAMES['BROWSER_PROFILE_DIR'])
    if override:
        base = _require_absolute(Path(override), ENV_NAMES['BROWSER_PROFILE_DIR'])
    else:
        base = default_data_dir(env) / 'browser-profiles' / 'taobao'
    return base / normalized


def build_config(
    *,
    shop_id: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    start_url: Optional[str] = None,
    headless: bool = False,
    wait_url_contains: Optional[str] = None,
    capture_after_s: Optional[int] = None,
    login_wait_s: Optional[int] = None,
) -> BrowserConfig:
    environ = os.environ if env is None else env
    url = start_url or TAOBAO_SELLER_ON_SALE_URL
    assert_url_allowed(url)
    if capture_after_s is not None and capture_after_s < 0:
        raise ValueError('capture_after_s 不能为负数')
    if login_wait_s is not None and login_wait_s <= 0:
        raise ValueError('login_wait_s 必须为正整数')
    return BrowserConfig(
        profile_dir=resolve_profile_dir(shop_id, environ),
        start_url=url,
        headless=headless,
        login_wait_s=login_wait_s if login_wait_s is not None else BROWSER_LOGIN_WAIT_S,
        wait_url_contains=wait_url_contains,
        capture_after_s=capture_after_s,
    )


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path
