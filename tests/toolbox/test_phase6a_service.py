"""真实模式服务装配：全假的会话/真实驱动，不启动浏览器或访问平台。"""
import asyncio
import json
from pathlib import Path

import pytest
from PIL import Image

from toolbox.engine.driver import DriverError
from toolbox.engine.fake import FakeDriver
from toolbox.engine.plan import default_plan
from toolbox.gui.service import ToolboxService
from toolbox.models import MODULE_ORDER
from toolbox.state import StateStore


ITEM = "123456789001"
OTHER = "123456789002"


def plan(mode="dry", module="images_11"):
    value = default_plan()
    value["run_mode"] = mode
    for name in MODULE_ORDER:
        value["modules"][name]["enabled"] = name == module
    return value


def cmd(service, name, **args):
    return service.submit(name, **args).result(timeout=10)


def event(service, kind):
    while True:
        result = service.events.get(timeout=10)
        if result["type"] == kind:
            return result


class Session:
    def __init__(self, settings, status_callback=None, data_root=None):
        self.settings = settings
        self.status_callback = status_callback
        self.data_root = Path(data_root)
        self.closed = 0
        self.login_checks = 0
        self.fail_close = False

    def recheck_login(self):
        self.login_checks += 1

    async def close(self):
        self.closed += 1
        if self.fail_close:
            self.fail_close = False
            raise DriverError("close_failed", "本次关闭失败；会话仍归程序管理")


class RealStub(FakeDriver):
    is_fake = False
    implemented_modules = frozenset(("images_11", "size_chart"))

    def __init__(self, session, output_dir=None, status_callback=None):
        super().__init__()
        self.session = session
        self.output_dir = Path(output_dir)
        self.status_callback = status_callback
        self.shop_name = "甲店"
        self.failure = ""
        self.readonly_checks = []
        self.timeline = []
        self.fail_close = False

    async def open(self, item_id):
        self.timeline.append("open")
        self.status_callback("连接浏览器，等待扫码")
        expected = self.session.settings.expected_shop_name
        if expected and expected != self.shop_name:
            raise DriverError("account_mismatch", "预期店铺：{}；当前店铺：{}".format(expected, self.shop_name))
        if self.failure and self.failure != "no_entry":
            raise DriverError(self.failure, "自检失败：" + self.failure)
        await super().open(item_id)

    async def check_page(self, *, readonly=False):
        self.readonly_checks.append(readonly)
        await super().check_page()

    async def read_current(self, module):
        await super().read_current(module)
        if self.failure == "no_entry":
            raise DriverError("no_entry", "没有入口")
        return {"count": 5, "rows": [["S", "secret-cell"]]}

    async def close(self):
        await super().close()
        if self.fail_close:
            self.fail_close = False
            raise DriverError("close_failed", "自检页未关，不能开跑")


@pytest.fixture
def service_factory(tmp_path):
    instances = []
    registry = tmp_path / "registration.json"
    registry.write_text(json.dumps({"images_11": {"verified": True, "verified_at": "test", "evidence": "offline stub"}}), encoding="utf-8")

    def make(**kwargs):
        waits = []
        async def sleep(seconds):
            waits.append(seconds)
            await asyncio.sleep(0)
        options = {"lock_path": tmp_path / "machine.lock", "sleep": sleep, "random_uniform": lambda a, b: a}
        options.update(kwargs.pop("engine_options", {}))
        value = ToolboxService(tmp_path / "data", session_factory=Session,
                               real_driver_factory=RealStub, registry_path=kwargs.pop("registry_path", registry),
                               engine_options=options, **kwargs)
        instances.append(value)
        value.ready.result(timeout=10)
        value.waits = waits
        return value
    yield make
    for value in instances:
        value.close().result(timeout=10)


def add(service, tmp_path, item=ITEM):
    folder = tmp_path / item
    (folder / "主图1x1").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 40), "red").save(folder / "主图1x1" / "1.jpg")
    return cmd(service, "add", item_id=item, material_dir=str(folder))


def begin(service, value=None):
    value = value or plan()
    receipt = cmd(service, "precheck", plan=value)
    return service.submit("start", plan=value, precheck_token=receipt["token"], confirm_auto=True)


def real(service):
    return cmd(service, "mode_switch", driver="real", confirmed=True)


def test_modes_isolate_tasks_status_runs_reports_and_restart(service_factory, tmp_path):
    service = service_factory()
    add(service, tmp_path)
    fake_result = begin(service, plan("auto")).result(timeout=10)
    fake_db = service.db_path
    with StateStore(fake_db, readonly=True) as store:
        assert store.get_module(ITEM, "images_11")["status"] == "done"
    with pytest.raises(ValueError, match="确认"):
        cmd(service, "mode_switch", driver="real")
    real(service)
    assert service.db_path != fake_db
    with StateStore(service.db_path, readonly=True) as store:
        assert store.list_tasks() == [] and store.list_runs() == []
    add(service, tmp_path)
    receipt = cmd(service, "precheck", plan=plan())
    assert receipt["summary"]["runnable"] == 1
    with StateStore(service.db_path, readonly=True) as store:
        assert store.get_module(ITEM, "images_11")["status"] == "pending"
    assert Path(fake_result["report_path"]).parents[2] == fake_db.parent
    assert service.db_path.parent == tmp_path / "data" / "real" / "shops" / "default"
    assert service._engine.run_dir == service.db_path.parent / "runs"
    assert service._engine.driver.output_dir == service.db_path.parent / "uploads"
    session = service._session
    service.close().result(timeout=10)
    assert session.closed == 1
    reopened = service_factory()
    assert reopened.driver_mode == "real"
    assert reopened._session.login_checks == 0
    assert cmd(reopened, "settings_get")["driver"] == "real"
    cmd(reopened, "mode_switch", driver="fake")
    with StateStore(reopened.db_path, readonly=True) as store:
        assert store.get_module(ITEM, "images_11")["status"] == "done"


def test_readonly_selfcheck_requires_confirmation_and_three_second_buffer(service_factory, tmp_path):
    service = service_factory()
    real(service)
    add(service, tmp_path)
    driver = service._engine.driver
    running = begin(service, plan("auto"))
    found = event(service, "selfcheck_confirmation")
    assert not running.done() and service.is_running
    assert driver.count("delete") == driver.count("add") == driver.count("submit") == 0
    assert driver.readonly_checks == [True, True]
    assert driver.count("close") == 1
    assert found["evidence"]["shop_name"] == "甲店"
    assert found["evidence"]["total"] == 1
    assert "secret-cell" not in str(found)
    assert service._session.settings.expected_shop_name is None
    assert not service.waits
    with pytest.raises(RuntimeError, match="正在运行"):
        cmd(service, "mode_switch", driver="fake")
    cmd(service, "selfcheck_confirm", request_id=found["request_id"], confirmed=True)
    result = running.result(timeout=10)
    assert sum(service.waits) == 3
    assert result["driver"] == "real" and result["shop_name"] == "甲店"
    assert Path(result["report_path"]).parents[2] == service.db_path.parent
    assert service._session.settings.expected_shop_name == "甲店"
    assert driver.count("submit") == 1
    assert service._session.closed == 0
    with StateStore(service.db_path, readonly=True) as store:
        run = store.list_runs()[-1]
        assert run["shop_name"] == "甲店" and run["driver"] == "real"
        waits = [e for e in store.list_events(result["run_id"]) if e["type"] == "wait_start"]
        assert [(e["action"], e["total_seconds"]) for e in waits] == [("startup_buffer", 3)]
        assert "secret-cell" not in str(store.list_events())


@pytest.mark.parametrize("action", ["cancel", "stop", "close"])
def test_selfcheck_cancel_stop_exit_never_modify(service_factory, tmp_path, action):
    service = service_factory()
    real(service)
    add(service, tmp_path)
    driver, session = service._engine.driver, service._session
    running = begin(service)
    found = event(service, "selfcheck_confirmation")
    if action == "cancel":
        cmd(service, "selfcheck_confirm", request_id=found["request_id"], confirmed=False)
    elif action == "stop":
        cmd(service, "stop")
    else:
        service.close().result(timeout=10)
    assert running.result(timeout=10)["status"] == "stopped"
    assert driver.count("delete") == driver.count("add") == driver.count("submit") == 0
    if action == "close":
        assert session.closed == 1


@pytest.mark.parametrize("failure", ["captcha", "slider", "login_expired", "account_mismatch", "no_entry"])
def test_selfcheck_failure_does_not_run(service_factory, tmp_path, failure):
    service = service_factory()
    real(service)
    add(service, tmp_path)
    add(service, tmp_path, OTHER)
    driver = service._engine.driver
    driver.failure = failure
    with pytest.raises(DriverError):
        begin(service).result(timeout=10)
    assert driver.count("delete") == driver.count("add") == driver.count("submit") == 0
    assert driver.count("open", OTHER) == 0
    with StateStore(service.db_path, readonly=True) as store:
        assert store.list_runs() == []
    assert not service.is_running


def test_account_changed_after_selfcheck_stops_batch(service_factory, tmp_path):
    service = service_factory()
    real(service)
    add(service, tmp_path)
    add(service, tmp_path, OTHER)
    driver = service._engine.driver
    running = begin(service, plan("auto"))
    found = event(service, "selfcheck_confirmation")
    driver.shop_name = "乙店"
    cmd(service, "selfcheck_confirm", request_id=found["request_id"], confirmed=True)
    result = running.result(timeout=10)
    assert result["status"] == "attention"
    assert "甲店" in result["reason"] and "乙店" in result["reason"]
    assert driver.count("delete") == driver.count("submit") == 0
    assert driver.count("open", OTHER) == 0


def test_material_changes_during_selfcheck_require_precheck_again(service_factory, tmp_path):
    service = service_factory()
    real(service)
    add(service, tmp_path)
    driver = service._engine.driver
    running = begin(service)
    found = event(service, "selfcheck_confirmation")
    Image.new("RGB", (40, 40), "blue").save(tmp_path / ITEM / "主图1x1" / "1.jpg")
    cmd(service, "selfcheck_confirm", request_id=found["request_id"], confirmed=True)
    with pytest.raises(ValueError, match="变化"):
        running.result(timeout=10)
    assert driver.count("delete") == driver.count("submit") == 0


def test_browser_validation_switch_closes_and_failed_exit_retains_owner(service_factory, tmp_path):
    service = service_factory()
    with pytest.raises(ValueError, match="调试地址"):
        cmd(service, "settings_save", settings={"browser": {"connection": "cdp"}})
    real(service)
    first = service._session
    cmd(service, "settings_save", settings={"browser": {"connection": "cdp", "cdp_url": "http://127.0.0.1:19222"}})
    assert first.closed == 1
    assert service._session is not first
    second = service._session
    assert second.settings.connection == "cdp"
    second.fail_close = True
    with pytest.raises(DriverError, match="关闭失败"):
        service.close().result(timeout=10)
    assert not service.is_closed and service._session is second
    with pytest.raises(RuntimeError, match="尚未安全关闭"):
        cmd(service, "add", item_id=ITEM, material_dir=str(tmp_path))
    service.close().result(timeout=10)
    assert service.is_closed and second.closed == 2


def test_registry_reloaded_and_real_scenario_blocked(service_factory, tmp_path):
    registry = tmp_path / "empty.json"
    registry.write_text("{}", encoding="utf-8")
    service = service_factory(registry_path=registry)
    real(service)
    add(service, tmp_path)
    assert cmd(service, "capabilities")["modules"]["images_11"] == "authorized"
    cmd(service, "precheck", plan=plan("confirm"))
    cmd(service, "precheck", plan=plan("auto"))
    receipt = cmd(service, "precheck", plan=plan())
    with pytest.raises(ValueError, match="模拟场景"):
        cmd(service, "start", plan=plan(), precheck_token=receipt["token"], scenario="success")
    registry.write_text(json.dumps({"images_11": {"verified": True, "verified_at": "test", "evidence": "temporary"}}), encoding="utf-8")
    assert cmd(service, "capabilities")["modules"]["images_11"] == "verified"
    cmd(service, "precheck", plan=plan("confirm"))


def test_selfcheck_uses_first_runnable_not_first_task(service_factory, tmp_path):
    service = service_factory()
    real(service)
    (tmp_path / "missing").mkdir()
    cmd(service, "add", item_id=ITEM, material_dir=str(tmp_path / "missing"))
    add(service, tmp_path, OTHER)
    running = begin(service)
    found = event(service, "selfcheck_confirmation")
    assert found["evidence"]["item_id"] == OTHER
    assert found["evidence"]["total"] == 1
    cmd(service, "selfcheck_confirm", request_id=found["request_id"], confirmed=False)
    running.result(timeout=10)


def test_invalid_browser_settings_leave_existing_session_usable(service_factory, tmp_path):
    service = service_factory()
    real(service)
    session, engine, settings = service._session, service._engine, cmd(service, "settings_get")
    with pytest.raises(ValueError, match="窗口大小"):
        cmd(service, "settings_save", settings={"browser": {"connection": "cdp", "cdp_url": "http://localhost:9333"}, "geometry": "bad"})
    assert service._session is session and service._engine is engine
    assert session.closed == 0 and cmd(service, "settings_get") == settings


def test_failed_mode_assembly_keeps_previous_mode_and_settings(service_factory):
    service = service_factory()
    engine = service._engine
    before = cmd(service, "settings_get")
    def broken(*args, **kwargs):
        raise ValueError("模板资源缺失")
    service._real_driver_factory = broken
    with pytest.raises(ValueError, match="模板资源缺失"):
        real(service)
    assert service.driver_mode == "fake" and service._engine is engine and service._session is None
    assert cmd(service, "settings_get") == before


def test_settings_write_failure_retains_consistent_session(service_factory, monkeypatch):
    service = service_factory()
    real(service)
    session, engine = service._session, service._engine
    before = cmd(service, "settings_get")
    def fail(*args):
        raise OSError("模拟磁盘不可写")
    monkeypatch.setattr(service, "_write_json", fail)
    with pytest.raises(OSError):
        cmd(service, "settings_save", settings={"browser": {"connection": "cdp", "cdp_url": "http://localhost:9333"}})
    assert service._session is session and service._engine is engine
    assert engine.driver.session is session and cmd(service, "settings_get") == before


@pytest.mark.parametrize("failure", ["", "captcha"])
def test_selfcheck_close_failure_never_hides_original_attention(service_factory, tmp_path, failure):
    service = service_factory()
    real(service)
    add(service, tmp_path)
    driver = service._engine.driver
    driver.failure, driver.fail_close = failure, True
    with pytest.raises(DriverError) as caught:
        begin(service).result(timeout=10)
    assert caught.value.kind == (failure or "close_failed")
    assert "自检页" in str(caught.value)
    assert driver.count("delete") == driver.count("submit") == 0
    found = event(service, "attention")
    assert found["action"] == "selfcheck"


def test_unreadable_shop_fails_and_clears_previous_confirmation(service_factory, tmp_path):
    service = service_factory()
    real(service)
    add(service, tmp_path)
    service._confirmed_shop = "上次店铺"
    service._engine.driver.shop_name = ""
    with pytest.raises(DriverError, match="未读取到店铺"):
        begin(service).result(timeout=10)
    assert service._confirmed_shop == ""
    assert event(service, "shop_confirmed")["shop_name"] == ""


def test_precheck_token_cannot_cross_mode_switch(service_factory, tmp_path):
    service = service_factory()
    add(service, tmp_path)
    receipt = cmd(service, "precheck", plan=plan())
    real(service)
    add(service, tmp_path)
    with pytest.raises(ValueError, match="预检"):
        cmd(service, "start", plan=plan(), precheck_token=receipt["token"])
    assert service._engine.driver.count("open") == 0


def test_real_confirm_chart_cells_never_cross_event_channel(service_factory, tmp_path):
    from toolbox.materials.precheck import save_reviewed_chart
    registry = tmp_path / "size-registry.json"
    registry.write_text(json.dumps({"size_chart": {"verified": True, "verified_at": "test", "evidence": "test"}}), encoding="utf-8")
    service = service_factory(registry_path=registry)
    real(service)
    folder = tmp_path / "chart"
    folder.mkdir()
    screenshot = folder / "尺码表.png"
    Image.new("RGB", (40, 40), "white").save(screenshot)
    save_reviewed_chart(screenshot, ["尺寸", "胸围"], [["S", "87.65"]])
    cmd(service, "add", item_id=ITEM, material_dir=str(folder))
    running = begin(service, plan("confirm", "size_chart"))
    found = event(service, "selfcheck_confirmation")
    cmd(service, "selfcheck_confirm", request_id=found["request_id"], confirmed=True)
    confirm = event(service, "confirmation")
    assert confirm["evidence"]["material_dir"] == str(folder)
    assert confirm["evidence"]["shop_name"] == "甲店"
    assert "87.65" not in str(confirm) and "secret-cell" not in str(confirm)
    assert confirm["evidence"]["modules"][0]["current_summary"]["count"] == 1
    cmd(service, "confirm", request_id=confirm["request_id"], decision="skip")
    assert running.result(timeout=10)["items"][0]["status"] == "skipped"


@pytest.mark.parametrize('case', ['only_main', 'skip_note', 'zero_entries', 'already_done'])
def test_selfcheck_reads_only_executable_modules(service_factory, tmp_path, case):
    registry = tmp_path / 'selfcheck-registry.json'
    registry.write_text(json.dumps({m: {'verified': True, 'verified_at': 'test', 'evidence': 'offline'}
                                   for m in ('images_11', 'size_chart')}))
    service = service_factory(registry_path=registry)
    real(service)
    add(service, tmp_path)
    add(service, tmp_path, OTHER)
    value = plan()
    value['no_entry'] = 'skip_note'
    value['modules']['size_chart']['enabled'] = True
    driver = service._engine.driver
    seen, validated = [], []
    original_read = driver.read_current
    original_prechecker = service._engine.prechecker
    if case in ('skip_note', 'zero_entries', 'already_done'):
        from toolbox.models import Precheck
        chart_check = Precheck('size_chart', 'ready', fingerprint='chart', files=[])
        def precheck(task):
            checks = original_prechecker(task)
            checks['size_chart'] = chart_check
            return checks
        service._engine.prechecker = precheck
        if case == 'already_done':
            with StateStore(service.db_path) as store:
                store.set_module(ITEM, 'size_chart', 'done', fingerprint='chart')
    async def read(module):
        seen.append(module)
        if case == 'zero_entries' or module == 'size_chart':
            raise DriverError('no_entry', '测试缺入口')
        return await original_read(module)
    async def validate(task, modules):
        validated.append(list(modules))
    driver.read_current, driver.validate_materials = read, validate
    running = begin(service, value)
    if case == 'zero_entries':
        with pytest.raises(DriverError) as caught:
            running.result(timeout=10)
        assert caught.value.kind == 'no_entry'
    else:
        found = event(service, 'selfcheck_confirmation')
        evidence = {m['module']: m for m in found['evidence']['modules']}
        assert evidence['images_11']['entry'] is True
        if case == 'skip_note':
            assert evidence['size_chart']['entry'] is False and '按方案跳过' in evidence['size_chart']['summary']
        else:
            assert 'size_chart' not in evidence
        cmd(service, 'selfcheck_confirm', request_id=found['request_id'], confirmed=False)
        assert running.result(timeout=10)['status'] == 'stopped'
    expected = ['images_11', 'size_chart'] if case in ('skip_note', 'zero_entries') else ['images_11']
    assert set(seen) == set(expected) and len(seen) == len(expected)
    assert len(validated) == 1 and set(validated[0]) == set(expected)
    assert driver.count('open', OTHER) == 0
    with StateStore(service.db_path, readonly=True) as store:
        assert not store.list_runs()
