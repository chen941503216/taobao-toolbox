"""会话层只使用假的 Playwright 对象和虚拟时钟；不启动浏览器。"""
import asyncio
import json

import pytest

from toolbox.core.browser import BrowserSession, BrowserSettings, LIST_URL
from toolbox.engine.driver import DriverError


class FakeClock:
    def __init__(self):
        self.seconds = 0

    def __call__(self):
        return self.seconds


class FakePage:
    def __init__(self, clock=None, login_until=None):
        self.clock = clock or FakeClock()
        self.login_until = login_until
        self.url = "about:blank"
        self.calls = []
        self.closed = False
        self.title_text = ""
        self.body = ""
        self.captcha = None

    async def goto(self, url, **kwargs):
        self.calls.append(("goto", url, kwargs))
        self.url = ("https://login.taobao.com/" if self.login_until is not None
                    and self.clock() < self.login_until else url)

    async def wait_for_timeout(self, milliseconds):
        self.calls.append(("wait", milliseconds))
        self.clock.seconds += milliseconds / 1000
        if self.login_until is not None and self.clock() >= self.login_until:
            self.url = LIST_URL

    def is_closed(self):
        return self.closed

    async def title(self):
        return self.title_text

    async def evaluate(self, script):
        return self.body if ".slice(0, 3000)" in script else self.captcha

    async def close(self):
        self.calls.append(("close",))
        self.closed = True


class FakeContext:
    def __init__(self):
        self.pages = [FakePage()]  # 用户原有页
        self.calls = []
        self.callbacks = {}

    def on(self, event, callback):
        self.callbacks[event] = callback

    async def new_page(self):
        self.calls.append(("new_page",))
        page = FakePage()
        self.pages.append(page)
        return page

    async def add_cookies(self, cookies):
        self.calls.append(("add_cookies", cookies))

    async def storage_state(self, **kwargs):
        self.calls.append(("storage_state", kwargs))

    async def close(self):
        self.calls.append(("close",))
        callback = self.callbacks.get("close")
        if callback:
            callback(self)


class FakeBrowser:
    def __init__(self, context):
        self.contexts = [context]

    async def close(self):
        raise AssertionError("CDP 用户浏览器不允许关闭")


class FakePlaywright:
    def __init__(self, context):
        self.context = context
        self.browser = FakeBrowser(context)
        self.chromium = self
        self.calls = []
        self.fail_startup = False

    async def start(self):
        self.calls.append(("start",))
        return self

    async def launch_persistent_context(self, **kwargs):
        self.calls.append(("launch", kwargs))
        if self.fail_startup:
            raise RuntimeError("secret cookie=never-log-this")
        return self.context

    async def connect_over_cdp(self, url):
        self.calls.append(("cdp", url))
        return self.browser

    async def stop(self):
        self.calls.append(("stop",))


def session_for(tmp_path, settings=None, **kwargs):
    context = FakeContext()
    pw = FakePlaywright(context)
    session = BrowserSession(settings, playwright_factory=lambda: pw, data_root=tmp_path, **kwargs)
    return session, context, pw


@pytest.mark.parametrize("platform,expected", [("win32", "msedge"), ("darwin", "chrome")])
def test_browser_lazy_shared_context_and_platform_profile(tmp_path, monkeypatch, platform, expected):
    monkeypatch.setattr("toolbox.core.browser.sys.platform", platform)
    session, context, pw = session_for(tmp_path)
    assert pw.calls == []
    assert not session.profile_dir.exists()

    async def run():
        first = await session.new_page()
        second = await session.new_page()
        assert first is not second
        assert first is not context.pages[0]
        await session.close()

    asyncio.run(run())
    launches = [call for call in pw.calls if call[0] == "launch"]
    assert len(launches) == 1
    assert launches[0][1] == {
        "channel": expected, "user_data_dir": str(tmp_path / "browser_profile"),
        "headless": False, "viewport": {"width": 1440, "height": 900},
        "args": ["--disable-blink-features=AutomationControlled", "--remote-debugging-port=9333"],
    }
    assert context.calls.count(("close",)) == 1
    assert pw.calls.count(("stop",)) == 1


def test_browser_cdp_only_closes_its_new_pages_and_does_not_copy_cookies(tmp_path):
    settings = BrowserSettings(connection="cdp", cdp_url="http://127.0.0.1:19222")
    session, context, pw = session_for(tmp_path, settings)
    session.profile_dir.mkdir()
    session.state_file.write_text(json.dumps({"cookies": [{"name": "secret", "value": "value"}]}), encoding="utf-8")

    async def run():
        page = await session.new_page()
        await session.ensure_login(page)
        await session.close()
        await session.close()
        assert page.closed

    asyncio.run(run())
    assert not context.pages[0].closed
    assert ("close",) not in context.calls
    assert not any(call[0] in ("add_cookies", "storage_state") for call in context.calls)
    assert pw.calls == [("start",), ("cdp", settings.cdp_url), ("stop",)]


def test_browser_restore_and_save_cookie_are_never_sent_to_status(tmp_path):
    messages = []
    session, context, _ = session_for(tmp_path, status_callback=messages.append)
    cookies = [{"name": "secret", "value": "credential-do-not-log"}]
    session.profile_dir.mkdir()
    session.state_file.write_text(json.dumps({"cookies": cookies}), encoding="utf-8")

    async def run():
        page = await session.new_page()
        await session.ensure_login(page)
        second = await session.new_page()
        await session.ensure_login(second)
        assert second.calls == []  # 后续链接失效交给 guard_page，不重新等待扫码
        await session.close()

    asyncio.run(run())
    assert ("add_cookies", cookies) in context.calls
    assert ("storage_state", {"path": str(session.state_file)}) in context.calls
    assert messages == []


def test_browser_transient_sso_redirect_keeps_original_1500ms_poll(tmp_path):
    messages = []
    clock = FakeClock()
    session, _, _ = session_for(tmp_path, status_callback=messages.append, clock=clock)
    page = FakePage(clock, login_until=3)
    asyncio.run(session.ensure_login(page))
    assert [call for call in page.calls if call[0] == "wait"] == [("wait", 1500), ("wait", 1500)]
    assert page.calls[0] == ("goto", LIST_URL, {"wait_until": "domcontentloaded", "timeout": 60000})
    assert messages == []


def test_browser_manual_login_notification_preserves_waits_and_returns_to_list(tmp_path):
    messages = []
    clock = FakeClock()
    session, _, _ = session_for(tmp_path, status_callback=messages.append, clock=clock)
    page = FakePage(clock, login_until=19)
    asyncio.run(session.ensure_login(page))
    waits = [call for call in page.calls if call[0] == "wait"]
    assert waits == [("wait", 1500)] * 10 + [("wait", 2000)] * 2
    assert messages == ["需要人工：登录态失效，请在弹出的浏览器中扫码登录淘宝（最多等 3 分钟）", "登录成功"]
    assert sum(call[0] == "goto" for call in page.calls) == 2


def test_browser_login_timeout_is_driver_login_expired_after_full_180_seconds(tmp_path):
    messages = []
    clock = FakeClock()
    session, _, _ = session_for(tmp_path, status_callback=messages.append, clock=clock)
    page = FakePage(clock, login_until=999)
    with pytest.raises(DriverError) as error:
        asyncio.run(session.ensure_login(page))
    assert error.value.kind == "login_expired"
    assert clock() == 15 + 180
    assert sum(call == ("wait", 2000) for call in page.calls) == 90
    assert len(messages) == 1 and "需要人工" in messages[0]
    assert not session._login_checked


def test_browser_launch_failure_never_attaches_an_unrelated_browser(tmp_path):
    session, _, pw = session_for(tmp_path)
    pw.fail_startup = True
    with pytest.raises(DriverError) as error:
        asyncio.run(session.new_page())
    assert error.value.kind == "browser_unavailable"
    assert "secret" not in str(error.value)
    assert not any(call[0] == "cdp" for call in pw.calls)
    assert pw.calls[-1] == ("stop",)


def test_browser_empty_cdp_context_is_explicit_login_error(tmp_path):
    session, _, pw = session_for(tmp_path, BrowserSettings(connection="cdp", cdp_url="http://127.0.0.1:19222"))
    pw.browser.contexts = []
    with pytest.raises(DriverError) as error:
        asyncio.run(session.new_page())
    assert error.value.kind == "login_expired"
    assert pw.calls[-1] == ("stop",)


@pytest.mark.parametrize("values", [
    {"connection": "other"}, {"connection": "cdp"},
    {"connection": "cdp", "cdp_url": "file:///tmp/profile"},
    {"connection": "cdp", "cdp_url": "http://user:password@localhost:19222"},
    {"connection": "cdp", "cdp_url": "http://localhost:19222", "channel": "chrome"},
    {"cdp_url": "http://localhost:19222"}, {"channel": "unknown"},
])
def test_browser_invalid_settings_fail_without_starting_anything(values):
    with pytest.raises(ValueError):
        BrowserSettings(**values)


@pytest.mark.parametrize("evidence,kind", [
    ({"captcha": "#nc_wrapper"}, "captcha"),
    ({"title_text": "安全验证"}, "slider"),
    ({"body": "宝贝发布异常，当前登录账号发生变化"}, "login_expired"),
])
def test_browser_initial_list_intervention_does_not_navigate_or_cache(tmp_path, evidence, kind):
    messages = []
    session, context, _ = session_for(tmp_path, status_callback=messages.append)
    page = FakePage()
    for field, value in evidence.items():
        setattr(page, field, value)
    with pytest.raises(DriverError) as error:
        asyncio.run(session.ensure_login(page))
    assert error.value.kind == kind
    assert sum(call[0] == "goto" for call in page.calls) == 1
    assert not any(call[0] == "wait" for call in page.calls)
    assert not any(call[0] == "storage_state" for call in context.calls)
    assert not session._login_checked
    assert "登录成功" not in messages


def test_browser_risk_during_initial_login_wait_stops_without_waiting_full_timeout(tmp_path):
    clock = FakeClock()
    session, _, _ = session_for(tmp_path, clock=clock)

    class RiskWhileWaiting(FakePage):
        async def wait_for_timeout(self, milliseconds):
            await super().wait_for_timeout(milliseconds)
            self.title_text = "滑块安全验证"

    page = RiskWhileWaiting(clock, login_until=999)
    with pytest.raises(DriverError) as error:
        asyncio.run(session.ensure_login(page))
    assert error.value.kind == "slider"
    assert clock() == 1.5
    assert not session._login_checked
    assert sum(call[0] == "goto" for call in page.calls) == 1


def test_browser_scan_success_followed_by_list_login_redirect_is_not_cached(tmp_path):
    messages = []
    clock = FakeClock()
    session, context, _ = session_for(tmp_path, status_callback=messages.append, clock=clock)

    class ReloginOnList(FakePage):
        async def goto(self, url, **kwargs):
            await super().goto(url, **kwargs)
            if sum(call[0] == "goto" for call in self.calls) == 2:
                self.url = "https://login.taobao.com/"

    page = ReloginOnList(clock, login_until=19)
    with pytest.raises(DriverError) as error:
        asyncio.run(session.ensure_login(page))
    assert error.value.kind == "login_expired"
    assert sum(call[0] == "goto" for call in page.calls) == 2
    assert not session._login_checked
    assert not any(call[0] == "storage_state" for call in context.calls)
    assert "登录成功" not in messages


def test_browser_failed_owned_page_close_keeps_ownership_until_retry(tmp_path):
    session, context, pw = session_for(tmp_path, BrowserSettings(connection="cdp", cdp_url="http://127.0.0.1:19222"))

    async def run():
        page = await session.new_page()
        original_close = page.close

        async def fail_close():
            raise RuntimeError("page close failed")

        page.close = fail_close
        with pytest.raises(DriverError) as error:
            await session.close()
        assert error.value.kind == "close_failed"
        assert session._pages == [page]
        assert session._context is context
        assert ("stop",) not in pw.calls
        assert not context.pages[0].closed
        page.close = original_close
        await session.close()
        assert page.closed
        assert session._pages == []

    asyncio.run(run())
    assert ("close",) not in context.calls
    assert pw.calls[-1] == ("stop",)


def test_browser_context_close_failure_keeps_handle_for_retry_without_logging_details(tmp_path):
    session, context, pw = session_for(tmp_path)

    async def run():
        await session.new_page()
        original_close = context.close

        async def fail_close():
            raise RuntimeError("cookie=secret")

        context.close = fail_close
        with pytest.raises(DriverError) as error:
            await session.close()
        assert error.value.kind == "close_failed"
        assert "secret" not in str(error.value)
        assert session._context is context
        assert ("stop",) not in pw.calls
        context.close = original_close
        await session.close()

    asyncio.run(run())
    assert context.calls[-1] == ("close",)
    assert pw.calls[-1] == ("stop",)
