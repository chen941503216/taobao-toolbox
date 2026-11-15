"""服务集成：重用假会话/内存真实驱动，网络和浏览器均不启动。"""
import asyncio
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from toolbox.engine.driver import DriverError
from toolbox.gui.app import ToolboxApp
from toolbox.gui.mode_policy import mode_identity, selfcheck_text
from toolbox.gui.shop_profiles import ShopProfiles
from toolbox.gui.service import ToolboxService
from toolbox.state import StateStore
from .test_phase6a_service import (
    service_factory, cmd, event, plan, real, add, begin, ITEM, OTHER,
)
from .test_phase6a_gui import Var, switch_controller


def test_service_space_isolates_every_runtime_asset_and_restores_selection(service_factory, tmp_path):
    service = service_factory()
    assert cmd(service, "settings_get")["active_shop_id"] == "default"
    with pytest.raises(ValueError, match="真实模式"):
        cmd(service, "shop_create", display_name="乙空间", shop_id="b")
    real(service)
    first_session, first_engine, first_path = service._session, service._engine, service.data_path
    add(service, tmp_path)
    receipt = cmd(service, "precheck", plan=plan())
    cmd(service, "shop_create", display_name="乙空间", shop_id="b")
    result = cmd(service, "shop_switch", shop_id="b")
    assert first_session.closed == 1
    assert service._engine is not first_engine and service._session is not first_session
    assert service._precheck is None
    assert service.data_path == tmp_path / "data" / "real" / "shops" / "b"
    assert service._session.data_root == service.data_path
    assert service._engine.run_dir == service.data_path / "runs"
    assert service._engine.driver.output_dir == service.data_path / "uploads"
    with StateStore(service.db_path, readonly=True) as store:
        assert store.list_tasks() == store.list_runs() == []
    add(service, tmp_path, OTHER)
    with pytest.raises(ValueError, match="预检"):
        cmd(service, "start", plan=plan(), precheck_token=receipt["token"])
    cmd(service, "shop_rename", shop_id="b", display_name="乙改名")
    assert cmd(service, "shops_list")["shop"]["display_name"] == "乙改名"
    assert cmd(service, "settings_get")["active_shop_id"] == "b"
    service.close().result(timeout=10)
    reopened = service_factory()
    assert reopened.active_shop_id == "b" and reopened.driver_mode == "real"
    cmd(reopened, "shop_switch", shop_id="default")
    assert reopened.data_path == first_path
    with StateStore(reopened.db_path, readonly=True) as store:
        assert [row.item_id for row in store.list_tasks()] == [ITEM]


@pytest.mark.parametrize("command,args", [
    ("shop_switch", {"shop_id": "b"}), ("shop_create", {"display_name": "丙"}),
    ("shop_rename", {"shop_id": "default", "display_name": "别名"}),
])
def test_running_and_selfcheck_confirmation_lock_out_all_shop_mutation(service_factory, tmp_path, command, args):
    service = service_factory()
    real(service)
    cmd(service, "shop_create", display_name="乙", shop_id="b")
    add(service, tmp_path)
    run = begin(service)
    found = event(service, "selfcheck_confirmation")
    before = (service.root_path / "real" / "shops.json").read_bytes()
    with pytest.raises(RuntimeError, match="正在运行"):
        cmd(service, command, **args)
    assert (service.root_path / "real" / "shops.json").read_bytes() == before
    cmd(service, "selfcheck_confirm", request_id=found["request_id"], confirmed=False)
    assert run.result(timeout=10)["status"] == "stopped"


@pytest.mark.parametrize("fault", ["close", "settings", "assembly"])
def test_shop_switch_failure_preserves_old_owner_store_and_settings(service_factory, tmp_path, monkeypatch, fault):
    service = service_factory()
    real(service)
    add(service, tmp_path)
    cmd(service, "shop_create", display_name="乙", shop_id="b")
    old_session, old_engine, old_path = service._session, service._engine, service.db_path
    settings = cmd(service, "settings_get")
    if fault == "close":
        old_session.fail_close = True
    elif fault == "settings":
        def fail(*args):
            raise OSError("disk full")
        monkeypatch.setattr(service, "_write_json", fail)
    else:
        def broken(*args, **kwargs):
            raise ValueError("构造失败")
        service._real_driver_factory = broken
    with pytest.raises((DriverError, ValueError, OSError)):
        cmd(service, "shop_switch", shop_id="b")
    assert service._session is old_session and service._engine is old_engine
    assert service.db_path == old_path and service.active_shop_id == "default"
    assert cmd(service, "settings_get") == settings
    assert not service._mode_changing
    with StateStore(old_path, readonly=True) as store:
        assert len(store.list_tasks()) == 1


def test_switch_in_progress_rejects_other_shop_operations(service_factory):
    service = service_factory()
    real(service)
    cmd(service, "shop_create", display_name="乙", shop_id="b")
    entered = asyncio.Event()
    release = asyncio.Event()
    old = service._session.close
    async def close():
        entered.set()
        await release.wait()
        await old()
    service._session.close = close
    switching = service.submit("shop_switch", shop_id="b")
    async def wait_entered():
        await entered.wait()
    asyncio.run_coroutine_threadsafe(wait_entered(), service._loop).result(timeout=10)
    try:
        with pytest.raises(RuntimeError, match="正在运行"):
            cmd(service, "shop_create", display_name="丙")
        with pytest.raises(RuntimeError, match="切换"):
            cmd(service, "settings_save", settings={"geometry": "1000x800"})
    finally:
        service._loop.call_soon_threadsafe(release.set)
    switching.result(timeout=10)


@pytest.mark.parametrize("accepted", [True, False])
def test_first_binding_only_after_explicit_selfcheck_confirmation(service_factory, tmp_path, accepted):
    service = service_factory()
    real(service)
    add(service, tmp_path)
    run = begin(service)
    found = event(service, "selfcheck_confirmation")
    profiles = ShopProfiles(service.root_path)
    assert profiles.get("default")["bound_shop_name"] == ""
    cmd(service, "selfcheck_confirm", request_id=found["request_id"], confirmed=accepted)
    run.result(timeout=10)
    assert profiles.get("default")["bound_shop_name"] == ("甲店" if accepted else "")
    assert service._session.settings.expected_shop_name == ("甲店" if accepted else None)
    service.close().result(timeout=10)
    reopened = service_factory()
    assert reopened._session.settings.expected_shop_name == ("甲店" if accepted else None)


def bind_first(service, tmp_path):
    real(service)
    add(service, tmp_path)
    run = begin(service)
    found = event(service, "selfcheck_confirmation")
    cmd(service, "selfcheck_confirm", request_id=found["request_id"], confirmed=True)
    run.result(timeout=10)


def test_bound_shop_mismatch_blocks_before_confirmation_or_modification(service_factory, tmp_path):
    service = service_factory()
    bind_first(service, tmp_path)
    driver = service._engine.driver
    driver.shop_name = "乙店"
    before = driver.count("delete")
    with pytest.raises(DriverError, match="甲店.*乙店") as caught:
        begin(service).result(timeout=10)
    assert caught.value.kind == "account_mismatch" and driver.count("delete") == before
    assert service._selfcheck_confirmation is None
    assert ShopProfiles(service.root_path).get("default")["bound_shop_name"] == "甲店"


def test_new_space_cannot_bind_same_taobao_shop_twice(service_factory, tmp_path):
    service = service_factory()
    bind_first(service, tmp_path)
    cmd(service, "shop_create", display_name="另一空间", shop_id="b")
    cmd(service, "shop_switch", shop_id="b")
    add(service, tmp_path)
    with pytest.raises(DriverError, match="已绑定其他空间") as caught:
        begin(service).result(timeout=10)
    assert caught.value.kind == "account_mismatch"
    assert service._engine.driver.count("delete") == 0
    assert ShopProfiles(service.root_path).get("b")["bound_shop_name"] == ""


def test_active_shop_cannot_be_changed_by_settings_or_missing_id(service_factory):
    service = service_factory()
    real(service)
    with pytest.raises(ValueError, match="店铺切换"):
        cmd(service, "settings_save", settings={"active_shop_id": "x"})
    with pytest.raises(ValueError, match="不存在"):
        cmd(service, "shop_switch", shop_id="x")
    assert service.active_shop_id == "default"


def test_notification_settings_are_masked_and_roundtrip_keeps_secret(service_factory):
    service = service_factory()
    url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=short-secret"
    result = cmd(service, "settings_save", settings={"notification": {"enabled": True, "provider": "wecom", "url": url}})
    assert "short-secret" not in str(result)
    cmd(service, "settings_save", settings=result)
    raw = json.loads((service.root_path / "settings.json").read_text(encoding="utf-8"))
    assert raw["notification"]["url"] == url
    assert "short-secret" not in str(cmd(service, "settings_get"))
    with pytest.raises(ValueError):
        cmd(service, "settings_save", settings={"notification": {"enabled": True, "url": "http://127.0.0.1/"}})


def test_profile_badges_and_selfcheck_show_space_and_binding():
    profile = {"shop_id": "b", "display_name": "工作空间乙", "bound_shop_name": "淘宝乙"}
    for field in ("title", "banner", "tasks"):
        assert "工作空间乙" in mode_identity("real", profile=profile)[field]
        assert "淘宝乙" in mode_identity("real", profile=profile)[field]
    profile["bound_shop_name"] = ""
    assert "首次自检后绑定店铺" in mode_identity("real", profile=profile)["banner"]
    assert "工作空间乙" in selfcheck_text({"shop": profile})
    assert "工作空间乙" not in str(mode_identity("fake", profile=profile))


def test_gui_shop_controls_and_switch_dispatch_without_tk():
    app = switch_controller()
    app.driver_mode = "real"
    app.closing = False
    app.shop_combo, app.shop_add_button, app.shop_rename_button = Mock(), Mock(), Mock()
    app.shop_var, app.shop_binding = Var(), Var()
    profiles = [{"shop_id": "default", "display_name": "甲", "bound_shop_name": "淘宝甲"},
                {"shop_id": "b", "display_name": "乙", "bound_shop_name": ""}]
    app._shops_loaded({"shop": profiles[0], "shops": profiles})
    assert app.shop_var.get() == "甲" and "淘宝甲" in app.shop_binding.get()
    app.shop_combo.configure.assert_called_with(state="readonly")
    app.running = True
    app._shop_controls()
    app.shop_combo.configure.assert_called_with(state="disabled")
    app.running = False
    app.shop_var.set("乙")
    app.switch_shop()
    assert app.mode_switching
    assert app._send.call_args.args[0] == "shop_switch"
    assert app._send.call_args.kwargs == {"shop_id": "b"}
    app.mode_switching = False
    app.driver_mode = "fake"
    app._shop_controls()
    app.shop_add_button.configure.assert_called_with(state="disabled")


def test_gui_rename_updates_badge_and_notification_save_dispatch():
    app = switch_controller()
    app.driver_mode = "real"
    app._update_mode_view = Mock()
    app._shops_changed_view({"shop": {"shop_id": "b", "display_name": "新名", "bound_shop_name": "淘宝乙"}})
    assert app.shop["display_name"] == "新名"
    app._update_mode_view.assert_called_once()
    app.notification_enabled = Var(True)
    app.notification_provider = Var("wecom")
    app.notification_url = Var("https://qyapi.weixin.qq.com/x?key=private")
    app.save_notification_settings()
    assert app._send.call_args.args[0] == "settings_save"
    assert app._send.call_args.kwargs["settings"]["notification"]["enabled"] is True


def test_selfcheck_attention_notifies_without_starting_batch(service_factory, tmp_path):
    class Notifier:
        def __init__(self):
            self.calls = []
        def send(self, kind, summary):
            self.calls.append((kind, summary))
    notifier = Notifier()
    service = service_factory(engine_options={"notifier": notifier})
    real(service)
    add(service, tmp_path)
    service._engine.driver.failure = "captcha"
    with pytest.raises(DriverError):
        begin(service).result(timeout=10)
    assert len(notifier.calls) == 1 and notifier.calls[0][0] == "stopped"
    assert notifier.calls[0][1]["total"] == 0
    assert service._engine.driver.count("submit") == 0


def test_closed_browser_internal_links_do_not_affect_registry_metadata_queries(tmp_path, make_symlink):
    # Chromium 的运行锁/套接字可为链接；查询注册表不递归读取浏览器凭据目录。
    profiles = ShopProfiles(tmp_path)
    profiles.ensure_default()
    profile = profiles.directory("default") / "browser_profile"
    profile.mkdir()
    make_symlink(profile / "SingletonSocket", tmp_path / "browser-owned-socket")
    assert profiles.get("default")["display_name"] == "默认店铺"
