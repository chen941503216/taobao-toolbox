"""登录/风控/卖家页判定与等待（A+B）。

判定只依据 URL host 与页面标题，不读取 Cookie/本地存储；无法确认时返回 unknown，
不假装已登录。验证码/风控只进入等待，绝不自动处理或绕过。
"""

import time
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

PageState = str  # 'login' | 'risk_control' | 'seller' | 'unknown'

_LOGIN_HOSTS = frozenset({
    'login.taobao.com',
    'login.tmall.com',
    'passport.taobao.com',
    'passport.tmall.com',
})
_SELLER_HOSTS = frozenset({
    'qn.taobao.com',
    'item.upload.taobao.com',
    'sell.taobao.com',
    'myseller.taobao.com',
})
_RISK_MARKERS = (
    'punish',
    'captcha',
    'sec.taobao.com',
    '安全验证',
    '请输入验证码',
    '滑块',
    '风险提示',
)

StateReader = Callable[[], Tuple[str, str, bool]]


def classify_page(url: str, title: str = '') -> PageState:
    text = '{} {}'.format(url, title).lower()
    if any(marker.lower() in text for marker in _RISK_MARKERS):
        return 'risk_control'
    host = ''
    try:
        from urllib.parse import urlsplit

        host = (urlsplit(url).hostname or '').lower()
    except ValueError:
        host = ''
    if host in _LOGIN_HOSTS:
        return 'login'
    if host in _SELLER_HOSTS:
        return 'seller'
    return 'unknown'


@dataclass(frozen=True)
class WaitResult:
    state: str
    url: str
    title: str
    reason: str
    closed: bool
    elapsed_s: float


def wait_for_capture_target(
    read_state: StateReader,
    *,
    wait_url_contains: Optional[str] = None,
    timeout_s: float = 600,
    poll_s: float = 2.0,
    capture_after_s: Optional[int] = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    on_state_change: Optional[Callable[[str, str, str], None]] = None,
) -> WaitResult:
    start = clock()
    last_state = None
    while True:
        url, title, closed = read_state()
        state = classify_page(url, title)
        if on_state_change is not None and state != last_state:
            on_state_change(state, url, title)
        last_state = state
        elapsed = clock() - start
        if closed:
            return WaitResult(state, url, title, 'closed', True, elapsed)
        if wait_url_contains:
            if wait_url_contains in url:
                return WaitResult(state, url, title, 'url_match', False, elapsed)
        elif state == 'seller':
            return WaitResult(state, url, title, 'seller_ready', False, elapsed)
        if capture_after_s is not None and elapsed >= capture_after_s:
            return WaitResult(state, url, title, 'capture_after', False, elapsed)
        if elapsed >= timeout_s:
            return WaitResult(state, url, title, 'timeout', False, elapsed)
        sleep(poll_s)
