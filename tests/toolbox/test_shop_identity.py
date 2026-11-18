"""店铺身份回归只使用假页面与临时状态库，不启动浏览器或访问网络。"""
import asyncio
from types import SimpleNamespace

import pytest

from toolbox.core.browser import BrowserSettings
from toolbox.drivers.real import RealDriver
from toolbox.engine.driver import DriverError
from toolbox.engine.plan import preset_plan
from toolbox.engine.runner import Engine
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


ITEM = "1234567890123"
NEXT_ITEM = "9876543210987"
SHOP_SELECTOR = '[class*="UserArea_shopName"]'


class ShopLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    async def count(self):
        if self.selector == SHOP_SELECTOR:
            return int(self.page.shop_present)
        if self.selector == ".next-overlay-wrapper.opened":
            return 0
        raise AssertionError("未预期的选择器：" + self.selector)

    async def wait_for(self, *, state, timeout):
        assert self.selector == SHOP_SELECTOR
        assert state == "visible"
        self.page.calls.append(("shop_wait", {"state": state, "timeout": timeout}))
        # 推进虚拟时钟，绝不等待真实时间或启动浏览器。
        if not self.page.shop_present or self.page.shop_appears_after_ms > timeout:
            self.page.elapsed_ms += timeout
            raise TimeoutError("模拟店铺名在等待期限内未出现")
        self.page.elapsed_ms += self.page.shop_appears_after_ms

    async def inner_text(self, **kwargs):
        assert self.selector == SHOP_SELECTOR
        self.page.calls.append(("shop_text", kwargs))
        if self.page.shop_error:
            raise TimeoutError("模拟读取失败")
        return self.page.shop_text

    async def click(self, **kwargs):
        self.page.modifications.append(("click", self.selector))

    async def set_input_files(self, path):
        self.page.modifications.append(("set_input_files", path))


class ShopPage:
    def __init__(self, text="预期店铺", present=True, error=False, appears_after_ms=0):
        self.shop_text = text
        self.shop_present = present
        self.shop_error = error
        self.shop_appears_after_ms = appears_after_ms
        self.elapsed_ms = 0
        self.url = "about:blank"
        self.frames = []
        self.calls = []
        self.modifications = []
        self.closed = False
        self.keyboard = SimpleNamespace(press=self.press)

    def locator(self, selector):
        self.calls.append(("locator", selector))
        return ShopLocator(self, selector)

    async def title(self):
        return "淘宝网 - 商品发布"

    async def evaluate(self, script, arg=None):
        self.calls.append(("evaluate", script))
        if any(token in script for token in (".click(", ".remove(", ".setAttribute(", ".value =")):
            self.modifications.append(("evaluate", script))
        return "" if "document.body.innerText" in script else None

    async def press(self, key):
        self.modifications.append(("press", key))

    async def goto(self, url, **kwargs):
        self.calls.append(("goto", url))
        self.url = url

    async def wait_for_load_state(self, state):
        self.calls.append(("load", state))

    async def wait_for_timeout(self, milliseconds):
        self.calls.append(("wait", milliseconds))

    async def close(self):
        self.calls.append(("close",))
        self.closed = True


class ShopSession:
    def __init__(self, pages, expected=None):
        self.pages = list(pages)
        self.settings = BrowserSettings(expected_shop_name=expected)
        self.opened = []

    async def new_page(self):
        page = self.pages[len(self.opened)]
        self.opened.append(page)
        return page

    async def ensure_login(self, page):
        assert page in self.opened


def test_matching_shop_is_reported_once_and_allows_page_check(tmp_path):
    page = ShopPage("  预期店铺\n")
    messages = []
    driver = RealDriver(ShopSession([page], " 预期店铺 "), output_dir=tmp_path,
                        status_callback=messages.append)
    assert driver.shop_name == ""

    async def run():
        await driver.open(ITEM)
        await driver.check_page()

    asyncio.run(run())
    assert driver.shop_name == "预期店铺"
    assert messages == ["当前登录店铺：预期店铺"]
    assert page.calls.count(("locator", SHOP_SELECTOR)) == 1
    assert page.calls.count(("shop_wait", {"state": "visible", "timeout": 15000})) == 1
    assert page.calls.count(("shop_text", {"timeout": 2000})) == 1
    assert page.calls.index(("load", "domcontentloaded")) < page.calls.index(("locator", SHOP_SELECTOR))
    assert not page.modifications
    assert not page.closed


def test_delayed_shop_name_is_read_after_appearing_without_real_wait(tmp_path):
    page = ShopPage(" 预期店铺 ", appears_after_ms=3000)
    driver = RealDriver(ShopSession([page], "预期店铺"), output_dir=tmp_path)

    asyncio.run(driver.open(ITEM))

    assert page.elapsed_ms == 3000
    assert driver.shop_name == "预期店铺"
    wait = ("shop_wait", {"state": "visible", "timeout": 15000})
    read = ("shop_text", {"timeout": 2000})
    assert page.calls.index(wait) < page.calls.index(read)
    assert not page.closed
    assert not page.modifications


def test_missing_shop_name_times_out_at_fifteen_seconds_without_real_wait(tmp_path):
    page = ShopPage(present=False)
    driver = RealDriver(ShopSession([]), output_dir=tmp_path)
    driver.page = page

    assert asyncio.run(driver.read_shop_name()) == ""

    assert page.elapsed_ms == 15000
    assert page.calls.count(("shop_wait", {"state": "visible", "timeout": 15000})) == 1
    assert not any(call[0] == "shop_text" for call in page.calls)
    assert not page.modifications


@pytest.mark.parametrize("page", [None, "missing", "error", "blank"])
def test_read_shop_name_returns_empty_when_unreadable(tmp_path, page):
    fake_page = None if page is None else ShopPage(
        text=" \n" if page == "blank" else "预期店铺",
        present=page != "missing", error=page == "error")
    driver = RealDriver(ShopSession([]), output_dir=tmp_path)
    driver.page = fake_page
    assert asyncio.run(driver.read_shop_name()) == ""


@pytest.mark.parametrize("expected", [None, "", " \n"])
@pytest.mark.parametrize("actual", ["另一店铺", ""])
def test_no_expected_shop_only_records_without_blocking(tmp_path, expected, actual):
    page = ShopPage(actual, present=bool(actual))
    messages = []
    driver = RealDriver(ShopSession([page], expected), output_dir=tmp_path,
                        status_callback=messages.append)
    asyncio.run(driver.open(ITEM))
    assert driver.shop_name == actual
    assert messages == ["当前登录店铺：" + (actual or "未读取到")]
    assert not page.closed
    assert not page.modifications
    if not actual:
        assert page.elapsed_ms == 30000
        assert ("wait", 1000) in page.calls


@pytest.mark.parametrize("case", ["wrong", "missing", "error", "blank"])
def test_wrong_or_unreadable_shop_stops_batch_before_any_page_modification(tmp_path, monkeypatch, case):
    first = ShopPage("另一店铺" if case == "wrong" else "",
                     present=case != "missing", error=case == "error")
    second = ShopPage()
    session = ShopSession([first, second], "预期店铺")
    messages = []
    driver = RealDriver(session, output_dir=tmp_path / "templates", status_callback=messages.append)
    after_open_calls = []

    def forbidden(name):
        async def call(*args, **kwargs):
            after_open_calls.append(name)
            raise AssertionError("店铺不符后不应继续：" + name)
        return call

    for name in ("check_page", "read_current", "delete", "add", "verify", "submit", "confirm_saved", "readback"):
        monkeypatch.setattr(driver, name, forbidden(name))

    def precheck(task):
        return {module: Precheck(module, "ready", fingerprint="chart", payload={
                    "headers": ["尺寸", "衣长"], "rows": [["S", "60"]]})
                if module == "size_chart" else Precheck(module, "no_material")
                for module in MODULE_ORDER}

    plan = preset_plan("只传尺码表")
    plan["run_mode"] = "dry"
    events = []
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = Engine(driver, store, prechecker=precheck, event_callback=events.append,
                        lock_path=tmp_path / "engine.lock", run_dir=tmp_path / "runs")
        tasks = [Task(ITEM, tmp_path / "first"), Task(NEXT_ITEM, tmp_path / "second")]
        result = asyncio.run(engine.run_batch(tasks, plan))
        assert result["status"] == "attention"
        assert len(result["items"]) == 1
        assert result["items"][0]["attempts"] == 1
        assert result["items"][0]["stop_batch"] is True
        records = store.list_run_items(result["run_id"])
        assert len(records) == 1 and records[0]["error_type"] == "account_mismatch"
        assert not store.unresolved_submissions()
        assert store.get_module(NEXT_ITEM, "size_chart")["status"] == "pending"
    assert any(event["type"] == "attention" and event.get("error_type") == "account_mismatch"
               for event in events)
    assert session.opened == [first]
    assert not after_open_calls
    assert first.closed and not second.closed
    assert not first.modifications and not second.calls and not second.modifications
    assert driver.shop_name == ("另一店铺" if case == "wrong" else "")
    assert messages == ["当前登录店铺：" + (driver.shop_name or "未读取到")]
    if case == "missing":
        assert first.elapsed_ms == 30000


def test_reopening_reads_shop_again_and_does_not_keep_previous_name(tmp_path):
    first, second = ShopPage(), ShopPage(present=False)
    messages = []
    driver = RealDriver(ShopSession([first, second], "预期店铺"), output_dir=tmp_path,
                        status_callback=messages.append)

    async def run():
        await driver.open(ITEM)
        assert driver.shop_name == "预期店铺"
        await driver.close()
        with pytest.raises(DriverError) as error:
            await driver.open(NEXT_ITEM)
        assert error.value.kind == "account_mismatch"

    asyncio.run(run())
    assert driver.shop_name == ""
    assert messages == ["当前登录店铺：预期店铺", "当前登录店铺：未读取到"]
    assert first.closed and second.closed
    assert not first.modifications and not second.modifications


@pytest.mark.parametrize("expected", [1, False, [], {}])
def test_expected_shop_name_rejects_non_text_settings(expected):
    with pytest.raises(ValueError):
        BrowserSettings(expected_shop_name=expected)


def test_visible_shop_shell_waits_until_nonblank_text(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    page = ShopPage()
    locator = ShopLocator(page, SHOP_SELECTOR)
    locator.inner_text = AsyncMock(side_effect=[' ', '\n', ' 预期店铺 '])
    page.locator = lambda selector: locator
    driver = RealDriver(ShopSession([]), output_dir=tmp_path)
    driver.page = page
    assert asyncio.run(driver.read_shop_name()) == '预期店铺'
    assert locator.inner_text.await_count == 3
    assert [call for call in page.calls if call[0] == 'wait'] == [('wait', 200), ('wait', 200)]


def test_shop_text_polling_respects_total_timeout_budget(tmp_path, monkeypatch):
    from toolbox.drivers import real
    page = ShopPage(' ')
    elapsed = [0]
    async def wait(ms):
        elapsed[0] += ms
    page.wait_for_timeout = wait
    driver = RealDriver(ShopSession([]), output_dir=tmp_path)
    driver.page = page
    monkeypatch.setattr(real, 'time', SimpleNamespace(monotonic=lambda: elapsed[0] / 1000))
    assert asyncio.run(driver.read_shop_name(timeout_ms=600)) == ''
    assert 599 <= elapsed[0] <= 600
    assert all(call[1]['timeout'] <= 600 for call in page.calls if call[0] == 'shop_text')


def test_open_retries_empty_shop_once_after_wait_and_guard(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    page = ShopPage()
    driver = RealDriver(ShopSession([page], '预期店铺'), output_dir=tmp_path)
    guard = AsyncMock()
    reads = []
    async def read():
        reads.append(guard.await_count)
        return '' if len(reads) == 1 else '预期店铺'
    monkeypatch.setattr(driver, '_guard', guard)
    monkeypatch.setattr(driver, 'read_shop_name', read)
    asyncio.run(driver.open(ITEM))
    assert len(reads) == 2 and reads[1] == reads[0] + 1
    assert ('wait', 1000) in page.calls
    assert driver.shop_name == '预期店铺'


def test_media_guard_rechecks_shop_with_two_second_timeout(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    page = ShopPage()
    page.url = 'https://item.upload.taobao.com/sell/v2/publish.htm?itemId=' + ITEM
    driver = RealDriver(ShopSession([], '预期店铺'), output_dir=tmp_path)
    driver.page, driver.item_id = page, ITEM
    monkeypatch.setattr(driver, '_guard', AsyncMock())
    reader = AsyncMock(return_value='预期店铺')
    monkeypatch.setattr(driver, 'read_shop_name', reader)
    asyncio.run(driver._guard_media_page())
    reader.assert_awaited_once_with(timeout_ms=2000)
    reader.return_value = '另一店铺'
    with pytest.raises(DriverError) as caught:
        asyncio.run(driver._guard_media_page())
    assert caught.value.kind == 'account_mismatch'
