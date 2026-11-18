"""分级熔断、防休眠和通知的完整离线故障注入。"""
import asyncio
import json
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from toolbox.core.lock import SingleInstanceLock, LockOccupied
from toolbox.core.notifier import (
    WebhookNotifier, checked_notification, masked_webhook, notification_text,
    https_transport, _NoRedirect,
)
from toolbox.core.sleep_guard import SleepGuard, ES_CONTINUOUS, ES_SYSTEM_REQUIRED
from toolbox.engine import Engine, FakeDriver, Fault
from toolbox.engine.driver import DriverError
from toolbox.engine.plan import default_plan
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


IDS = [str(1000000000001 + i) for i in range(12)]


@pytest.fixture
def build(tmp_path):
    stores = []
    def make(faults=None, status=None, driver=None, mode="auto", **kwargs):
        store = StateStore(tmp_path / ("db" + str(len(stores))) / "state.sqlite3")
        stores.append(store)
        driver = driver or FakeDriver(faults=faults)
        def precheck(task):
            return {m: Precheck(m, (status or {}).get(task.item_id, "ready"), fingerprint="fp-" + task.item_id + m)
                    for m in MODULE_ORDER}
        async def sleep(seconds):
            await asyncio.sleep(0)
        plan = default_plan()
        plan["run_mode"] = mode
        plan["pacing"].update(gap_seconds=[0, 0], batch_gap_seconds=[0, 0])
        for m in MODULE_ORDER:
            plan["modules"][m]["enabled"] = m == "images_11"
        engine = Engine(driver, store, prechecker=precheck, sleep=sleep,
                        lock_path=tmp_path / "run.lock", **kwargs)
        return engine, driver, store, plan
    yield make
    for store in stores:
        store.close()


def tasks(number=8):
    return [Task(key, "unused") for key in IDS[:number]]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,action", [("invalid", None), ("mandatory_fields", "submit"), ("missing_item", "open"), ("no_entry", "read_current")])
async def test_five_item_faults_never_trip_and_healthy_link_finishes(build, kind, action):
    faults = [Fault(action, kind, item_id=key) for key in IDS[:5]] if action else None
    engine, driver, store, plan = build(faults, status={key: "invalid" for key in IDS[:5]} if not action else None)
    result = await engine.run_batch(tasks(6), plan)
    assert len(result["items"]) == 6 and result["items"][-1]["status"] == "done"
    assert all(not item["systemic_failure"] for item in result["items"])
    if kind == "invalid":
        assert driver.count("open") == 2  # 最后一品的编辑页 + 独立回读页。
    if kind == "mandatory_fields":
        assert all(row["status"] == "attention" for row in result["items"][:5])
        assert all(not row["stop_batch"] for row in result["items"])
        assert len(store.unresolved_submissions()) == 0
        assert driver.count("submit") == 6
    assert driver.working is None


@pytest.mark.asyncio
async def test_driver_material_rejections_never_open_or_trip(build):
    class Driver(FakeDriver):
        async def validate_materials(self, task, materials):
            if task.item_id in IDS[:5]:
                raise DriverError("invalid_material", "仅该品素材不合格")
    engine, driver, store, plan = build(driver=Driver())
    result = await engine.run_batch(tasks(6), plan)
    assert [row["status"] for row in result["items"]] == ["invalid"] * 5 + ["done"]
    assert all(row["action"] == "driver_material_check" and not row["systemic_failure"] for row in result["items"][:5])
    assert driver.count("open") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,action", [("timeout", "open"), ("transient", "open"), ("mismatch", "verify"), ("add_failed", "add"), ("deterministic", "check_page")])
async def test_three_system_faults_trip_before_fourth_link(build, kind, action):
    engine, driver, store, plan = build([Fault(action, kind, times=-1)])
    result = await engine.run_batch(tasks(), plan)
    assert result["status"] == "stopped" and len(result["items"]) == 3
    assert "连续失败" in result["reason"]
    assert all(row["systemic_failure"] for row in result["items"])
    assert driver.count("open", IDS[3]) == 0
    assert driver.count("submit") == 0
    assert driver.working is None


@pytest.mark.asyncio
async def test_preupload_environment_failures_count_as_systemic(build):
    class Driver(FakeDriver):
        def preparation_uses_page(self, materials):
            return True
        async def prepare_materials(self, task, materials):
            raise DriverError("timeout", "素材中心打不开")
    engine, driver, store, plan = build(driver=Driver())
    plan["retry"]["max_attempts"] = 1
    result = await engine.run_batch(tasks(), plan)
    assert result["status"] == "stopped" and len(result["items"]) == 3
    assert driver.count("open") == 0
    assert all(row["counted"] and row["systemic_failure"] for row in store.list_run_items(result["run_id"]))


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,action", [("captcha", "check_page"), ("slider", "add"), ("login_expired", "open"), ("account_mismatch", "open"), ("mismatch", "readback"), ("timeout", "close")])
async def test_immediate_safety_stop_on_first_item(build, kind, action):
    engine, driver, store, plan = build([Fault(action, kind, item_id=IDS[0])])
    result = await engine.run_batch(tasks(), plan)
    assert len(result["items"]) == 1 and result["status"] == "attention"
    assert result["items"][0]["stop_batch"]
    assert driver.count("open", IDS[1]) == 0
    assert driver.count("submit", IDS[0]) <= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("skip", ["invalid", "no_material", "held", "unchanged", "no_entry"])
async def test_pure_skips_neither_reset_nor_increment_system_streak(build, skip):
    faults = [Fault("open", "timeout", item_id=key, times=-1) for key in (IDS[0], IDS[2], IDS[4])]
    status = {IDS[1]: skip, IDS[3]: skip} if skip in ("invalid", "no_material") else None
    if skip == "no_entry":
        faults += [Fault("read_current", "no_entry", item_id=key) for key in (IDS[1], IDS[3])]
    engine, driver, store, plan = build(faults, status=status)
    for key in (IDS[1], IDS[3]):
        if skip in ("held", "unchanged"):
            store.upsert_task(Task(key, "unused"))
            store.set_module(key, "images_11", "attention" if skip == "held" else "done", fingerprint="fp-" + key + "images_11")
    result = await engine.run_batch(tasks(), plan)
    assert result["status"] == "stopped" and len(result["items"]) == 5
    assert driver.count("open", IDS[5]) == 0
    assert not result["items"][1]["systemic_failure"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "dry"])
async def test_actual_success_resets_streak(build, mode):
    faults = [Fault("open", "timeout", item_id=key, times=-1) for key in (IDS[0], IDS[1], IDS[3], IDS[4])]
    engine, driver, store, plan = build(faults, mode=mode)
    result = await engine.run_batch(tasks(6), plan)
    assert len(result["items"]) == 6 and result["status"] == "failed"
    assert result["items"][2]["status"] == result["items"][5]["status"] == ("done" if mode == "auto" else "dry")


@pytest.mark.asyncio
async def test_explicit_item_mismatch_is_skippable_but_post_delete_add_failure_is_systemic(build):
    class Driver(FakeDriver):
        async def read_current(self, module):
            if self.item_id in IDS[:5]:
                raise DriverError("mismatch", "该品业务数据不匹配", item_failure=True)
            return await super().read_current(module)
    engine, driver, store, plan = build(driver=Driver())
    result = await engine.run_batch(tasks(6), plan)
    assert len(result["items"]) == 6 and result["items"][-1]["status"] == "done"
    assert all(not row["systemic_failure"] for row in result["items"])


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_sleep_guard_non_windows_has_no_effect(platform):
    call = Mock()
    with SleepGuard(call, platform=platform):
        pass
    call.assert_not_called()


def test_sleep_guard_windows_flags_and_exception_restore():
    calls = []
    def call(flags):
        calls.append(flags)
        return 1
    with pytest.raises(RuntimeError):
        with SleepGuard(call, platform="win32"):
            raise RuntimeError("original")
    assert calls == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]


@pytest.mark.parametrize("fault", ["zero", "exception", "logger"])
def test_sleep_api_and_logger_failures_do_not_raise(fault):
    def call(flags):
        if fault == "exception":
            raise OSError("Cookie=secret /Users/private")
        return 0
    logs = []
    def logger(text):
        logs.append(text)
        if fault == "logger":
            raise OSError("log broken")
    with SleepGuard(call, platform="win32", logger=logger):
        pass
    assert len(logs) == 2 and "secret" not in str(logs) and "/Users" not in str(logs)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "captcha", "report", "cancel"])
async def test_sleep_guard_lifetime_is_inside_machine_lock_and_releases(build, monkeypatch, fault):
    timeline = []
    engine = None
    def api(flags):
        with pytest.raises(LockOccupied):
            with SingleInstanceLock(engine.lock_path):
                pass
        timeline.append(flags)
        return 1
    engine, driver, store, plan = build(
        [Fault("open", "captcha")] if fault == "captcha" else None,
        sleep_guard_factory=lambda: SleepGuard(api, platform="win32"))
    if fault == "report":
        def fail(*args):
            raise OSError("export failed")
        monkeypatch.setattr("toolbox.engine.runner.export_report", fail)
    elif fault == "cancel":
        async def cancel(*args):
            raise asyncio.CancelledError()
        driver.open = cancel
    if fault in ("report", "cancel"):
        with pytest.raises((OSError, asyncio.CancelledError)):
            await engine.run_batch(tasks(1), plan)
    else:
        await engine.run_batch(tasks(1), plan)
    assert timeline == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]
    with SingleInstanceLock(engine.lock_path):
        pass


@pytest.mark.parametrize("provider,url", [
    ("wecom", "http://qyapi.weixin.qq.com/x?key=secret"),
    ("wecom", "https://qyapi.weixin.qq.com.evil.test/x"),
    ("wecom", "https://user:secret@qyapi.weixin.qq.com/x"),
    ("wecom", "https://127.0.0.1/x"), ("wecom", "https://[::1]/x"),
    ("wecom", "https://oapi.dingtalk.com/robot/send?access_token=abc"),
    ("wecom", "https://qyapi.weixin.qq.com:444/x"),
    ("wecom", "https://qyapi.weixin.qq.com/x#https://evil.test"),
    ("wecom", "https://qyapi.weixin.qq.com\\@evil.test/x"),
    ("wecom", "https://qyapi.weixin.qq.com/x\n"),
    ("wecom", "file:///etc/passwd"), ("other", "https://oapi.dingtalk.com/x"),
])
def test_webhook_ssrf_allowlist(provider, url):
    with pytest.raises(ValueError):
        WebhookNotifier({"enabled": True, "provider": provider, "url": url})


@pytest.mark.parametrize("provider,url", [
    ("wecom", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=short"),
    ("dingtalk", "https://oapi.dingtalk.com/robot/send?access_token=short&sign=secret"),
])
def test_text_payload_and_short_timeout_with_injected_transport(provider, url):
    sent = []
    notifier = WebhookNotifier({"enabled": True, "provider": provider, "url": url},
                               transport=lambda *args: sent.append(args))
    assert notifier.send("finished", {"shop_name": "淘宝甲", "mode": "dry", "total": 6,
                         "done": 2, "dry": 1, "skipped_invalid": 2, "failed": 1, "attention": 0,
                         "elapsed_seconds": 20, "reason": "completed", "rows": [["S", "987.65"]]}) is None
    target, payload, timeout = sent[0]
    assert target == url and timeout == 5
    assert payload["msgtype"] == "text" and set(payload["text"]) == {"content"}
    for value in ("淘宝甲", "演练", "总处理 6", "成功 2", "演练通过 1", "跳过/不合格 2", "耗时 20"):
        assert value in payload["text"]["content"]
    assert "987.65" not in str(payload)
    assert "short" not in masked_webhook(url) and "secret" not in masked_webhook(url)


def test_notification_never_includes_raw_reasons_credentials_paths_or_chart_cells():
    text = notification_text("stopped", {"shop_name": "甲 Cookie=abc; session=def", "reason": "Cookie=secret /Users/private 987.65",
                            "rows": [["987.65"]], "url": "https://host/?key=abc"})
    assert "abc" not in text and "def" not in text and "secret" not in text and "987.65" not in text
    assert "/Users" not in notification_text("finished", {"shop_name": "/Users/private"})
    assert "topsecret" not in notification_text("finished", {"shop_name": "https://qyapi.weixin.qq.com/x?key=topsecret"})
    assert "短密码" not in masked_webhook("https://qyapi.weixin.qq.com/x?key=短密码&access_token=短密码")


def test_default_notifier_does_not_touch_network_and_redirects_are_rejected():
    transport = Mock()
    assert WebhookNotifier(transport=transport).send("finished", {}) is None
    transport.assert_not_called()
    with pytest.raises(ValueError, match="重定向"):
        _NoRedirect().redirect_request(None, None, 302, "", {}, "http://127.0.0.1/")


def test_real_transport_builds_json_with_no_proxy_and_no_redirect(monkeypatch):
    import toolbox.core.notifier as module
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self, maximum):
            assert maximum == 65536
            return b'{"errcode":0}'
    opener = Mock()
    opener.open.return_value = Response()
    builder = Mock(return_value=opener)
    monkeypatch.setattr(module, "build_opener", builder)
    https_transport("https://qyapi.weixin.qq.com/x?key=secret", {"msgtype": "text"}, 5)
    args = builder.call_args.args
    assert args[0].proxies == {} and isinstance(args[1], _NoRedirect)
    request = opener.open.call_args.args[0]
    assert request.method == "POST" and json.loads(request.data) == {"msgtype": "text"}
    assert opener.open.call_args.kwargs == {"timeout": 5}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,expected", [(None, ["finished"]), ("captcha", ["stopped", "finished"]), ("timeout", ["stopped", "finished"]), ("mismatch", ["stopped", "finished"])])
async def test_engine_notification_lifecycle_and_summary(build, kind, expected):
    sent = []
    notifier = Mock()
    notifier.send.side_effect = lambda *args: sent.append(args)
    faults = None if kind is None else [Fault("readback" if kind == "mismatch" else "open", kind, times=-1)]
    engine, driver, store, plan = build(faults, notifier=notifier)
    result = await engine.run_batch(tasks(6), plan, shop_name="淘宝甲")
    assert [args[0] for args in sent] == expected
    summary = sent[-1][1]
    assert summary["shop_name"] == "淘宝甲" and summary["mode"] == "auto"
    assert summary["total"] == len(result["items"])
    assert summary["reason"] == ("completed" if kind is None else "systemic" if kind == "timeout" else "intervention")
    assert summary["done"] == (6 if kind is None else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["return", "raise"])
async def test_notification_errors_cannot_interrupt_state_report_or_readback(build, failure):
    notifier = Mock()
    if failure == "raise":
        notifier.send.side_effect = OSError("Cookie=secret https://host/?key=secret /Users/private")
    else:
        notifier.send.return_value = "key=secret /Users/private"
    engine, driver, store, plan = build(notifier=notifier)
    result = await engine.run_batch(tasks(1), plan)
    assert result["status"] == "completed" and result["items"][0]["status"] == "done"
    assert driver.count("submit") == driver.count("readback") == 1
    assert store.get_run(result["run_id"])["status"] == "completed"
    errors = [e for e in store.list_events(result["run_id"]) if e["type"] == "notification_error"]
    assert len(errors) == 1 and "secret" not in str(errors) and "/Users" not in str(errors)


def test_transport_exception_has_no_raw_exception_or_webhook_leak():
    def fail(*args):
        raise OSError("Cookie=private https://host?key=short /Users/private")
    error = WebhookNotifier({"enabled": True, "provider": "wecom", "url": "https://qyapi.weixin.qq.com/x?key=short"}, transport=fail).send("finished", {})
    assert error and "private" not in error and "short" not in error


@pytest.mark.asyncio
async def test_no_entry_after_delete_is_systemic_and_never_submits(build):
    engine, driver, store, plan = build([Fault("add", "no_entry", times=-1)])
    result = await engine.run_batch(tasks(), plan)
    assert result["status"] == "stopped" and len(result["items"]) == 3
    assert driver.count("submit") == 0 and all(row["systemic_failure"] for row in result["items"])


@pytest.mark.asyncio
async def test_final_notification_still_runs_when_export_raises(build, monkeypatch):
    notifier = Mock()
    notifier.send.return_value = None
    engine, driver, store, plan = build(notifier=notifier)
    def fail(*args):
        raise OSError("export failed")
    monkeypatch.setattr("toolbox.engine.runner.export_report", fail)
    with pytest.raises(OSError, match="export failed"):
        await engine.run_batch(tasks(1), plan)
    notifier.send.assert_called_once()
    assert notifier.send.call_args.args[0] == "finished"
    assert notifier.send.call_args.args[1]["reason"] == "failed"
    assert driver.count("readback") == driver.count("submit") == 1
