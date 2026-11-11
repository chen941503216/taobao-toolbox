# -*- coding: utf-8 -*-
"""Playwright 持久化浏览器会话（淘宝千牛）— 常驻模式。

- 驱动系统自带 Edge（channel="msedge"，免下载浏览器）；不可用时回退 chromium
- browser_profile/ 持久化用户数据 → 首次扫码登录一次，之后免登
- 带固定 CDP 调试端口：浏览器可跨进程常驻。GUI/CLI 的上传任务通过
  connect_over_cdp 附着到同一个浏览器，任务结束不关浏览器
- ensure_session(): 校验登录态；失效时等待人工扫码（最长 3 分钟）
"""
import threading
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

from .states import LoginExpiredError

PROFILE_DIR = Path(__file__).resolve().parent.parent / "browser_profile"
STATE_FILE = PROFILE_DIR / "taobao_state.json"   # 会话 Cookie 存档（淘宝对新增设备只发会话级 Cookie）
LIST_URL = "https://myseller.taobao.com/home.htm/SellManage/on_sale?current=1&pageSize=20"
LOGIN_WAIT_S = 180  # 等人工扫码的最长秒数
CDP_PORT = 9333     # 常驻浏览器调试端口

_lock = threading.Lock()
_playwright = None
_context = None


def _restore_cookies() -> None:
    """新启动的浏览器恢复已存档的 Cookie（免再次扫码）。"""
    if _context is None or not STATE_FILE.exists():
        return
    try:
        import json
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if data.get("cookies"):
            _context.add_cookies(data["cookies"])
    except Exception:
        pass


def save_state() -> None:
    """登录成功后存档会话 Cookie，供浏览器重启后恢复。"""
    if _context is None:
        return
    try:
        _context.storage_state(path=str(STATE_FILE))
    except Exception:
        pass


def _launch_options() -> dict:
    return {
        "user_data_dir": str(PROFILE_DIR),
        "headless": False,          # 淘宝有滑块，无头更易被拦；也让用户能扫码
        "viewport": {"width": 1440, "height": 900},
        "args": [
            "--disable-blink-features=AutomationControlled",
            f"--remote-debugging-port={CDP_PORT}",
        ],
    }


def _is_list_page(page):
    url = urlsplit(page.url or '')
    return url.hostname == 'myseller.taobao.com' and url.path.rstrip('/') == '/home.htm/SellManage/on_sale'


def _on_context_closed(context):
    global _context
    if _context is context:
        _context = None


def get_page():
    """获取商品列表页；没有则新建，绝不复用可能待保存的编辑页。

    profile 被占用（浏览器已在运行）时，通过 CDP 附着到既有浏览器。
    """
    global _playwright, _context
    with _lock:
        if _context is None:
            from playwright.sync_api import sync_playwright

            if _playwright is not None:
                try:
                    _playwright.stop()
                except Exception:
                    pass
            _playwright = sync_playwright().start()
            fresh = False
            try:
                _context = _playwright.chromium.launch_persistent_context(
                    channel="msedge", **_launch_options())
                fresh = True
            except Exception:
                # profile 被常驻浏览器占用 → 附着；失败再回退全新 chromium
                try:
                    browser = _playwright.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{CDP_PORT}")
                    _context = browser.contexts[0] if browser.contexts else browser.new_context()
                except Exception:
                    _context = _playwright.chromium.launch_persistent_context(**_launch_options())
                    fresh = True
            _context.on('close', _on_context_closed)
            if fresh:
                _restore_cookies()
        for page in _context.pages:
            if not page.is_closed() and _is_list_page(page):
                return page
        return _context.new_page()


def ensure_session(status_cb: Optional[Callable[[str], None]] = None):
    """返回已登录的 page；登录态失效时打开登录页等待人工扫码。"""
    page = get_page()
    page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60_000)

    # SSO 重定向链可能短暂路过 login 域名：先给 15 秒自然沉降
    deadline = time.time() + 15
    while "login" in page.url and time.time() < deadline:
        page.wait_for_timeout(1500)
    if "login" not in page.url:
        save_state()
        return page

    if status_cb:
        status_cb("登录态失效，请在弹出的浏览器中扫码登录淘宝（最多等 3 分钟）")
    deadline = time.time() + LOGIN_WAIT_S
    while time.time() < deadline:
        page.wait_for_timeout(2000)
        if "login" not in page.url:
            if status_cb:
                status_cb("登录成功")
            save_state()
            # 回到列表页
            page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60_000)
            return page
    raise LoginExpiredError("等待扫码超时（3 分钟），请重试并在弹出浏览器中完成登录")


def close_stray_tabs() -> None:
    """只清理空白标签。编辑页可能尚未保存，不能按域名批量关闭。"""
    if _context is None:
        return
    for p in list(_context.pages):
        if p.url != 'about:blank':
            continue
        try:
            p.close()
        except Exception:
            pass


def shutdown() -> None:
    """显式关闭常驻浏览器（一般不调用；上传完保持浏览器打开）。"""
    global _playwright, _context
    with _lock:
        if _context is not None:
            try:
                _context.close()
            except Exception:
                pass
            _context = None
        if _playwright is not None:
            try:
                _playwright.stop()
            except Exception:
                pass
            _playwright = None
