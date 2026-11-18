"""CLI 接入测试用完整假会话，既不运行手动脚本也不创建浏览器。"""
import asyncio
import pytest
from PIL import Image

from toolbox.cli import main
from toolbox.engine.fake import FakeDriver
from toolbox.engine.plan import preset_plan, save_plan
from toolbox.materials.precheck import save_reviewed_chart
from toolbox.state import StateStore


def size_plan(tmp_path):
    path = tmp_path / "size-plan.json"
    save_plan(path, preset_plan("只传尺码表"))
    return path


@pytest.mark.parametrize("mode", ["confirm", "auto"])
def test_real_cli_unverified_refused_before_session_or_database(tmp_path, monkeypatch, capsys, mode):
    from toolbox.core import browser
    def forbidden(*args, **kwargs):
        raise AssertionError("禁止创建浏览器会话")
    monkeypatch.setattr(browser, "BrowserSession", forbidden)
    # 这条测试要验证的是「未登记就拒绝」，不能依赖仓库里那份登记文件此刻的内容
    # （尺寸表已于 2026-11-12 登记为已验证），所以指向一份空登记。
    from toolbox.engine import real_gate
    empty = tmp_path / "empty_registry.json"
    empty.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(real_gate, "REGISTRY_PATH", empty)
    path = size_plan(tmp_path)
    db = tmp_path / "real/shops/default/state.sqlite3"
    args = ["--db", str(db), "run", "--driver", "real", "--expected-shop-name", "预期店铺", "--plan", str(path), "--mode", mode]
    if mode == "auto":
        args.append("--confirm-auto")
    assert main(args) == 2
    assert "size_chart" in capsys.readouterr().err
    assert not db.exists()


@pytest.mark.parametrize("close_error", [False, True])
def test_real_cli_dry_lifecycle_and_browser_parameters(tmp_path, monkeypatch, capsys, close_error):
    from toolbox.core import browser
    from toolbox.drivers import real
    from toolbox.engine.driver import DriverError
    sessions = []
    drivers = []

    class Session:
        def __init__(self, settings, status_callback=None):
            self.settings = settings
            self.closed = False
            sessions.append(self)
            # 实际回调是文字；不能当成引擎事件 dict 读取。
            status_callback("需要人工：测试提示，不含Cookie")

        async def close(self):
            self.closed = True
            self.loop = asyncio.get_running_loop()
            if close_error:
                raise DriverError("close_failed", "关闭本会话的编辑页失败")

    class Driver(FakeDriver):
        is_fake = False
        implemented_modules = frozenset(("size_chart",))

        def __init__(self, session, output_dir=None, status_callback=None, template_path=None):
            super().__init__()
            self.template_path = template_path
            drivers.append(self)

        async def open(self, item_id):
            self.loop = asyncio.get_running_loop()
            await super().open(item_id)

    monkeypatch.setattr(browser, "BrowserSession", Session)
    monkeypatch.setattr(real, "RealDriver", Driver)
    folder = tmp_path / "123456789"
    folder.mkdir()
    image = folder / "尺码表.png"
    Image.new("RGB", (80, 80), "white").save(image)
    save_reviewed_chart(image, ["尺寸", "衣长"], [["S", "60"]])
    db = tmp_path / "real/shops/default/state.sqlite3"
    common = ["--db", str(db)]
    assert main(common + ["add", "123456789", str(folder)]) == 0
    assert main(common + ["run", "--driver", "real", "--mode", "dry",
                          "--plan", str(size_plan(tmp_path)), "--browser-connection", "cdp",
                          "--cdp-url", "http://127.0.0.1:19222",
                          "--size-chart-template", str(tmp_path / "template.xls"),
                          "--expected-shop-name", "预期店铺"]) == (2 if close_error else 0)
    assert sessions[0].settings.connection == "cdp"
    assert sessions[0].settings.cdp_url == "http://127.0.0.1:19222"
    assert sessions[0].settings.expected_shop_name == "预期店铺"
    assert drivers[0].template_path == tmp_path / "template.xls"
    assert sessions[0].closed
    assert sessions[0].loop is drivers[0].loop
    assert drivers[0].count("submit") == 0
    assert drivers[0].count("open") == 1
    output = capsys.readouterr()
    assert "需要人工" in output.out
    if close_error:
        assert "关闭本会话的编辑页失败" in output.err
        assert "运行编号：" in output.err and "报告：" in output.err
    with StateStore(db, readonly=True) as store:
        assert store.list_runs()[0]["driver"] == "real"


def test_real_cli_rejects_scenarios_and_bad_browser_settings_without_database(tmp_path):
    db = tmp_path / "real/shops/default/state.sqlite3"
    common = ["--db", str(db), "run", "--driver", "real", "--mode", "dry", "--expected-shop-name", "预期店铺",
              "--plan", str(size_plan(tmp_path))]
    assert main(common + ["--scenario", "unused.json"]) == 2
    assert main(common + ["--browser-connection", "cdp"]) == 2
    assert main(common + ["--cdp-url", "http://127.0.0.1:19222"]) == 2
    assert not db.exists()


def test_real_cli_missing_template_fails_before_database_or_page(tmp_path, monkeypatch, capsys):
    from toolbox.core import browser

    async def forbidden(*args, **kwargs):
        raise AssertionError('模板缺失时禁止打开页面')

    monkeypatch.setattr(browser.BrowserSession, 'new_page', forbidden)
    db = tmp_path / 'real/shops/default/state.sqlite3'
    assert main(['--db', str(db), 'run', '--driver', 'real', '--mode', 'dry', '--expected-shop-name', '预期店铺',
                 '--plan', str(size_plan(tmp_path)), '--size-chart-template',
                 str(tmp_path / 'missing.xls')]) == 2
    assert '尺寸表模板文件不存在' in capsys.readouterr().err
    assert not db.exists()
