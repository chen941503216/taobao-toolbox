"""异步浏览器会话；只在显式 new_page() 时启动或连接浏览器。

页面步骤历史源自已退役的 sizechart-tool/uploader/browser.py。此模块不在导入/构造时
启动 Playwright，不把 Cookie 或浏览器异常中的连接凭证写入日志。
"""
import asyncio
import inspect
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from toolbox.core.paths import data_dir
from toolbox.engine.driver import DriverError


# 历史来源（H2 已退役）：sizechart-tool/uploader/browser.py 的常量；等待时长保持原值。
LIST_URL = "https://myseller.taobao.com/home.htm/SellManage/on_sale?current=1&pageSize=20"
LOGIN_WAIT_S = 180
CDP_PORT = 9333


@dataclass(frozen=True)
class BrowserSettings:
    connection: str = "launch"
    cdp_url: Optional[str] = None
    channel: Optional[str] = None
    expected_shop_name: Optional[str] = None

    def __post_init__(self):
        if self.expected_shop_name is not None and not isinstance(self.expected_shop_name, str):
            raise ValueError("预期店铺名必须是文字或留空")
        if self.connection not in ("launch", "cdp"):
            raise ValueError("浏览器连接方式必须为 launch 或 cdp")
        if self.channel is not None and self.channel not in ("chrome", "msedge"):
            raise ValueError("浏览器 channel 只能为 chrome 或 msedge")
        if self.connection == "cdp":
            if not isinstance(self.cdp_url, str) or not self.cdp_url.strip():
                raise ValueError("接入已有浏览器需要调试地址 cdp_url")
            parsed = urlsplit(self.cdp_url)
            if (parsed.scheme not in ("http", "https", "ws", "wss")
                    or not parsed.hostname or parsed.username or parsed.password):
                raise ValueError("调试地址必须是无用户名、密码的 HTTP 或 WebSocket 地址")
            if self.channel is not None:
                raise ValueError("cdp 连接不接受浏览器 channel")
        elif self.cdp_url is not None:
            raise ValueError("launch 连接不接受 cdp_url")

    @property
    def launch_channel(self):
        if self.channel is not None:
            return self.channel
        return "msedge" if sys.platform == "win32" else "chrome"


class BrowserSession:
    """供所有模块共用的会话，在同一个异步工作线程中使用。

    status_callback 收到不含页面内容的中文状态文字（可为异步回调）。
    playwright_factory、clock 和 data_root 仅是可注入的运行依赖；测试注入
    全假对象和临时目录。CDP 模式仅关本实例新建的页，不关用户浏览器。
    """

    def __init__(self, settings=None, status_callback=None, *, playwright_factory=None,
                 clock=time.monotonic, data_root=None):
        self.settings = settings if settings is not None else BrowserSettings()
        self.status_callback = status_callback
        self._factory = playwright_factory
        self._clock = clock
        self.profile_dir = Path(data_root) / "browser_profile" if data_root is not None else data_dir() / "browser_profile"
        self.state_file = self.profile_dir / "taobao_state.json"
        self._playwright = None
        self._context = None
        self._browser = None
        self._pages = []
        self._login_checked = False
        self._lock = asyncio.Lock()

    async def _notify(self, message):
        if self.status_callback is not None:
            result = self.status_callback(message)
            if inspect.isawaitable(result):
                await result

    def _launch_options(self):
        # 历史来源（H2 已退役）：sizechart-tool/uploader/browser.py::_launch_options；仅档案路径
        # 移到本工具 data_dir，系统 channel 由 BrowserSettings 按平台选择。
        return {
            "user_data_dir": str(self.profile_dir),
            "headless": False,
            "viewport": {"width": 1440, "height": 900},
            "args": ["--disable-blink-features=AutomationControlled",
                     "--remote-debugging-port={}".format(CDP_PORT)],
        }

    def _on_context_closed(self, context):
        # 历史来源（H2 已退役）：sizechart-tool/uploader/browser.py::_on_context_closed。
        if self._context is context:
            self._context = None
            self._login_checked = False

    def _validate_state_file(self):
        if self.state_file.is_symlink():
            raise DriverError("browser_unavailable", "登录状态存档不能为符号链接，请先人工核查")
        if self.state_file.exists():
            if not self.state_file.is_file() or self.state_file.stat().st_nlink > 1:
                raise DriverError("browser_unavailable", "登录状态存档不能为硬链接或非常规文件，请先人工核查")

    async def _restore_cookies(self):
        # 历史来源（H2 已退役）：sizechart-tool/uploader/browser.py::_restore_cookies；仅自己启动
        # 的独立档案恢复 Cookie，不向接入的用户浏览器注入别的档案。
        if self._context is None:
            return
        self._validate_state_file()
        if not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            if data.get("cookies"):
                await self._context.add_cookies(data["cookies"])
        except Exception:
            # 与来源相同：失效的存档交由登录流程处理，绝不输出 Cookie。
            pass

    async def save_state(self):
        # 历史来源（H2 已退役）：sizechart-tool/uploader/browser.py::save_state；CDP 不拷贝用户
        # 已有浏览器的 Cookie 到本工具独立档案。
        if self._context is None or self.settings.connection != "launch":
            return
        self._validate_state_file()
        try:
            await self._context.storage_state(path=str(self.state_file))
        except Exception:
            pass

    async def _start(self):
        if self._context is not None:
            return
        # 历史来源（H2 已退役）：sizechart-tool/uploader/browser.py::get_page，改用 async_api。
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None
        factory = self._factory
        if factory is None:
            from playwright.async_api import async_playwright
            factory = async_playwright
        try:
            self._playwright = await factory().start()
            if self.settings.connection == "cdp":
                # 历史来源（H2 已退役）：sizechart-tool/uploader/browser.py::get_page 的 CDP 分支。
                self._browser = await self._playwright.chromium.connect_over_cdp(self.settings.cdp_url)
                if not self._browser.contexts:
                    # 不偷偷建立无登录态的新 context，连接配置错误明确拒绝。
                    raise DriverError("login_expired", "接入的浏览器没有可用登录上下文，请先人工打开并登录")
                self._context = self._browser.contexts[0]
            else:
                self.profile_dir.mkdir(parents=True, exist_ok=True)
                self._context = await self._playwright.chromium.launch_persistent_context(
                    channel=self.settings.launch_channel, **self._launch_options())
                await self._restore_cookies()
            self._context.on("close", self._on_context_closed)
        except BaseException as exc:
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None
            self._context = None
            self._browser = None
            if isinstance(exc, DriverError) or not isinstance(exc, Exception):
                raise
            # 不将底层异常（可能含连接地址/凭证）原样写入事件。
            raise DriverError("browser_unavailable", "浏览器启动或连接失败，请检查系统浏览器、独立档案和调试地址") from None

    async def new_page(self):
        async with self._lock:
            await self._start()
            # 历史来源（H2 已退役）：sizechart-tool/uploader/browser.py::get_page 的 new_page；
            # 本工具按宝贝 ID 每次新页，不复用用户已有或可能待保存的页面。
            page = await self._context.new_page()
            self._pages.append(page)
            return page

    async def ensure_login(self, page):
        """仅在进入编辑页前调用；编辑过程中失效由 guard_page 立即停批。"""
        if self._login_checked:
            return page
        # 历史来源（H2 已退役）：sizechart-tool/uploader/browser.py::ensure_session。
        await page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60_000)
        await self._guard_login_page(page, allow_login=True)
        deadline = self._clock() + 15
        while "login" in page.url and self._clock() < deadline:
            await page.wait_for_timeout(1500)
            await self._guard_login_page(page, allow_login=True)
        if "login" not in page.url:
            await self._guard_login_page(page)
            await self.save_state()
            self._login_checked = True
            return page
        await self._notify("需要人工：登录态失效，请在弹出的浏览器中扫码登录淘宝（最多等 3 分钟）")
        deadline = self._clock() + LOGIN_WAIT_S
        while self._clock() < deadline:
            await page.wait_for_timeout(2000)
            await self._guard_login_page(page, allow_login=True)
            if "login" not in page.url:
                await page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60_000)
                # 回到列表仍可能再跳登录/风控，不能仅凭扫码页离开就缓存成功。
                await self._guard_login_page(page)
                await self.save_state()
                self._login_checked = True
                await self._notify("登录成功")
                return page
        raise DriverError("login_expired", "等待扫码超时（3 分钟），请重试并在弹出浏览器中完成登录")

    def recheck_login(self):
        """新批次自检重新验证登录；只重置缓存，不访问页面或改变登录状态。"""
        self._login_checked = False

    async def _guard_login_page(self, page, allow_login=False):
        # 来源：toolbox.drivers.page_ops.guard_page，
        # 直接调用既有检查；只在首次扫码等待中容许它明确识别出的普通登录页。
        # 风控、验证码、账号变化绝不通过导航离开；没有新增页面选择器。
        from toolbox.drivers.page_ops import AttentionRequired, guard_page
        try:
            await guard_page(page)
        except AttentionRequired as exc:
            if (allow_login and exc.kind == "login_expired"
                    and exc.detail == "页面跳转到登录页：请在浏览器窗口完成登录后继续"):
                return
            kind = "slider" if exc.kind == "risk_control" else exc.kind
            raise DriverError(kind, exc.detail) from None

    async def close(self):
        """丢弃本会话新建页；自己启动的浏览器关闭，CDP 浏览器只断开。"""
        async with self._lock:
            # 历史来源（H2 已退役）：sizechart-tool/uploader/browser.py::close_stray_tabs 的 page.close
            # 和 shutdown 的 context.close / playwright.stop；范围收紧为自己建的页。
            remaining = []
            for page in self._pages:
                try:
                    if not page.is_closed():
                        await page.close()
                except Exception:
                    remaining.append(page)
            self._pages = remaining
            if remaining:
                # 仍有自己的未保存页时保留连接和所有权，允许调用方再关闭；
                # 不能丢掉引用后声称已清理，也不关闭 CDP 用户的整个浏览器。
                raise DriverError("close_failed", "关闭本会话的编辑页失败，请人工确认未保存页面已关闭")
            try:
                if self._context is not None and self.settings.connection == "launch":
                    await self._context.close()
            except Exception:
                raise DriverError("close_failed", "关闭独立浏览器失败，请人工确认浏览器已关闭") from None
            self._context = None
            self._login_checked = False
            self._browser = None
            if self._playwright is not None:
                try:
                    await self._playwright.stop()
                except Exception:
                    raise DriverError("close_failed", "断开浏览器连接失败，请人工检查浏览器状态") from None
                self._playwright = None
