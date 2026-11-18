"""真实驱动放行检查全用内存驱动，绝不启动 Playwright。"""
import json

import pytest

from toolbox.engine import Engine, FakeDriver
from toolbox.engine import real_gate
from toolbox.engine.plan import preset_plan
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


class WiredDriver(FakeDriver):
    is_fake = False
    implemented_modules = frozenset(("size_chart",))


def plan_for(mode):
    plan = preset_plan("只传尺码表")
    plan["run_mode"] = mode
    return plan


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "verified.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(real_gate, "REGISTRY_PATH", path)
    return path


def build(tmp_path, store, driver):
    def precheck(task):
        return {m: Precheck(m, "ready", fingerprint="new-" + m) for m in MODULE_ORDER}
    return Engine(driver, store, prechecker=precheck, confirm_callback=lambda evidence: "submit",
                  lock_path=tmp_path / "run.lock", run_dir=tmp_path / "runs")


@pytest.mark.parametrize("mode", ["confirm", "auto"])
@pytest.mark.asyncio
async def test_unverified_wired_module_rejected_before_page_or_state(tmp_path, registry, mode):
    driver = WiredDriver()
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = build(tmp_path, store, driver)
        with pytest.raises(ValueError, match="size_chart"):
            await engine.run_batch([Task("123456789", tmp_path)], plan_for(mode))
        assert driver.calls == []
        assert store.list_tasks() == []
        assert store.list_runs() == []


@pytest.mark.asyncio
async def test_wired_dry_runs_without_submit_or_registration(tmp_path, registry):
    driver = WiredDriver()
    with StateStore(tmp_path / "state.sqlite3") as store:
        result = await build(tmp_path, store, driver).run_batch([Task("123456789", tmp_path)], plan_for("dry"))
        assert result["items"][0]["status"] == "dry"
        assert driver.count("open") == 1
        assert driver.count("delete", module="size_chart") == 1
        assert driver.count("verify", module="size_chart") >= 1
        assert driver.count("submit") == 0
        assert store.get_run(result["run_id"])["driver"] == "real"
    assert registry.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("mode", ["confirm", "auto"])
@pytest.mark.asyncio
async def test_reviewer_registration_allows_wired_module(tmp_path, registry, mode):
    registry.write_text(json.dumps({"size_chart": {"verified": True, "verified_at": "test-only",
                                                   "evidence": "临时测试登记，不写仓库"}}), encoding="utf-8")
    driver = WiredDriver()
    with StateStore(tmp_path / "state.sqlite3") as store:
        result = await build(tmp_path, store, driver).run_batch([Task("123456789", tmp_path)], plan_for(mode))
        assert result["items"][0]["status"] == "done"
        assert driver.count("submit") == 1
        assert driver.count("readback", module="size_chart") == 1


@pytest.mark.parametrize("content", ["[]", "null", "broken", '{"unknown": {}}',
                                     '{"size_chart": true}', '{"size_chart": {"verified": false}}',
                                     '{"size_chart": {"verified": true}}'])
def test_bad_registration_fails_closed(registry, content):
    registry.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="验证登记"):
        real_gate.guard_driver_plan(WiredDriver(), plan_for("confirm"))


def test_missing_registration_fails_closed_but_fake_unaffected(registry):
    registry.unlink()
    with pytest.raises(ValueError, match="登记不可读取"):
        real_gate.guard_driver_plan(WiredDriver(), plan_for("auto"))
    real_gate.guard_driver_plan(FakeDriver(), plan_for("auto"))


@pytest.mark.parametrize("mode", ["dry", "confirm", "auto"])
def test_registration_never_implements_an_unwired_module(registry, mode):
    registry.write_text(json.dumps({"video": {"verified": True, "verified_at": "test-only",
                                              "evidence": "测试"}}), encoding="utf-8")
    plan = preset_plan("只换视频")
    plan["run_mode"] = mode
    driver = WiredDriver()
    with pytest.raises(ValueError, match="尚未实现.*video"):
        real_gate.guard_driver_plan(driver, plan)
    assert driver.calls == []


def test_repository_registration_has_valid_review_schema():
    path = real_gate.Path(__file__).resolve().parents[2] / "toolbox/drivers/verified_modules.json"
    # 初始为空是本次交付核查，不阻止审核人之后合法登记真实验证证据。
    assert real_gate.verified_modules(path).issubset(MODULE_ORDER)


@pytest.mark.parametrize("decision,status,submits", [("skip", "skipped", 0), ("submit", "done", 1)])
@pytest.mark.asyncio
async def test_manual_image_submission_still_requires_confirmation_and_readback(tmp_path, registry, decision, status, submits):
    driver = WiredDriver()
    driver.implemented_modules = frozenset(("images_34",))
    plan = plan_for("confirm")
    for name in MODULE_ORDER:
        plan["modules"][name]["enabled"] = name == "images_34"
    confirmations = []
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = build(tmp_path, store, driver)
        def confirm(evidence):
            assert driver.count("submit") == 0
            confirmations.append(evidence)
            return decision
        engine.confirm_callback = confirm
        result = await engine.run_batch([Task("123456789", tmp_path)], plan)
        assert result["items"][0]["status"] == status
        assert len(confirmations) == 1
        assert driver.count("submit") == submits
        assert driver.count("readback", module="images_34") == submits
    assert registry.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("module", ["images_34", "images_11", "long_image", "detail", "sku_images", "video"])
@pytest.mark.asyncio
async def test_authorized_auto_submits_once_and_reads_back_without_registration(tmp_path, registry, module):
    driver = WiredDriver()
    driver.implemented_modules = frozenset((module,))
    plan = plan_for("auto")
    for name in MODULE_ORDER:
        plan["modules"][name]["enabled"] = name == module
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = build(tmp_path, store, driver)
        def forbidden_confirmation(evidence):
            raise AssertionError("auto must not wait for per-item confirmation")
        engine.confirm_callback = forbidden_confirmation
        result = await engine.run_batch([Task("123456789", tmp_path)], plan)
        assert result["items"][0]["status"] == "done"
        assert driver.count("submit") == 1
        assert driver.count("readback", module=module) == 1
    assert registry.read_text(encoding="utf-8") == "{}"
