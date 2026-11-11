import asyncio
from datetime import datetime, timedelta

import pytest

from toolbox.engine import Engine, FakeDriver, Fault
from toolbox.engine.plan import default_plan
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


class Time:
    def __init__(self):
        self.current = datetime(2026, 11, 11, 9)
        self.waits = []

    def now(self):
        return self.current

    async def sleep(self, seconds):
        self.waits.append(seconds)
        self.current += timedelta(seconds=seconds)


@pytest.fixture
def store(tmp_path):
    with StateStore(tmp_path / "state.sqlite3") as value:
        yield value


@pytest.fixture
def build(tmp_path, store):
    def factory(faults=None, modules=None, mode="auto", checks=None, callback=None, events=None, driver=None):
        plan = default_plan()
        plan["run_mode"] = mode
        for name in MODULE_ORDER:
            plan["modules"][name]["enabled"] = modules is None or name in modules
        time = Time()
        driver = driver or FakeDriver(faults=faults)
        prechecker = checks or (lambda task: {m: Precheck(m, "ready", fingerprint="new-" + task.item_id + "-" + m) for m in MODULE_ORDER})
        engine = Engine(driver, store, prechecker=prechecker, sleep=time.sleep, clock=time.now,
                        random_uniform=lambda a, b: a, confirm_callback=callback,
                        event_callback=events, lock_path=tmp_path / "run.lock", run_dir=tmp_path / "runs")
        return engine, driver, plan, time
    return factory


def tasks(*ids):
    return [Task(item_id, "unused") for item_id in (ids or ("1000000000001",))]


@pytest.mark.asyncio
async def test_rule1_all_modules_in_fixed_order_submit_once(build, store):
    engine, driver, plan, _ = build()
    result = await engine.run_batch(tasks(), plan)
    assert result["status"] == "completed"
    assert driver.count("submit") == 1
    assert [c["module"] for c in driver.calls if c["action"] == "delete"] == list(MODULE_ORDER)
    assert all(store.get_module("1000000000001", m)["status"] == "done" for m in MODULE_ORDER)
    assert all(store.get_module("1000000000001", m)["baseline_path"] for m in MODULE_ORDER)
    assert all(c["action"] != "readback" for c in driver.calls[:next(i for i, c in enumerate(driver.calls) if c["action"] == "submit")])


@pytest.mark.parametrize("action", ["open", "check_page", "read_current", "delete", "add", "verify"])
@pytest.mark.asyncio
async def test_rule2_any_pre_submit_failure_never_submits(build, action):
    engine, driver, plan, _ = build([Fault(action, "deterministic", times=-1)])
    outcome = await engine.run_batch(tasks(), plan)
    assert outcome["items"][0]["status"] == "failed"
    assert driver.count("submit") == 0
    if driver.saved:
        assert driver.saved["1000000000001"]["images_34"] == "旧内容:images_34"


@pytest.mark.parametrize("status", ["invalid", "no_material"])
@pytest.mark.asyncio
async def test_rule3_unready_material_never_deletes(build, status):
    def check(task):
        return {m: Precheck(m, status if m == "images_34" else "ready", reasons=["测试原因"], fingerprint=m) for m in MODULE_ORDER}
    engine, driver, plan, _ = build(checks=check)
    await engine.run_batch(tasks(), plan)
    assert driver.count("delete", module="images_34") == 0
    if status == "invalid":
        assert driver.count("submit") == 0


@pytest.mark.asyncio
async def test_rule4_deleted_then_add_no_entry_cannot_skip_and_submit(build, store):
    engine, driver, plan, _ = build([Fault("add", "no_entry", module="images_11")])
    plan["no_entry"] = "skip_note"
    await engine.run_batch(tasks(), plan)
    assert driver.count("delete", module="images_11") == 1
    assert driver.count("submit") == 0
    assert store.get_module("1000000000001", "images_11")["status"] == "failed"
    assert store.get_module("1000000000001", "images_34")["status"] == "pending"


@pytest.mark.parametrize("kind", ["captcha", "slider", "login_expired", "account_mismatch"])
@pytest.mark.asyncio
async def test_rule5_attention_stops_whole_batch_without_retry(build, kind):
    engine, driver, plan, _ = build([Fault("check_page", kind, item_id="1000000000001")])
    outcome = await engine.run_batch(tasks("1000000000001", "1000000000002"), plan)
    assert outcome["status"] == "attention"
    assert driver.count("open", "1000000000001") == 1
    assert driver.count("open", "1000000000002") == 0
    assert driver.count("submit") == 0


@pytest.mark.parametrize("commit,expected", [(True, "done"), (False, "attention")])
@pytest.mark.asyncio
async def test_rule6_unknown_reopens_readback_never_resubmits(build, store, commit, expected):
    engine, driver, plan, _ = build([Fault("confirm_saved", "unknown", commit=commit)])
    outcome = await engine.run_batch(tasks(), plan)
    assert outcome["items"][0]["status"] == expected
    assert driver.count("submit") == 1
    assert driver.count("open") == 2
    assert driver.count("readback") == len(MODULE_ORDER)
    assert store.get_module("1000000000001", "images_11")["status"] == expected


@pytest.mark.asyncio
async def test_rule6_submit_timeout_never_enters_retry(build):
    engine, driver, plan, _ = build([Fault("submit", "timeout", commit=True)])
    outcome = await engine.run_batch(tasks(), plan)
    assert outcome["items"][0]["status"] == "done"
    assert driver.count("submit") == 1
    assert driver.count("add") == len(MODULE_ORDER)


@pytest.mark.asyncio
async def test_rule7_only_individually_verified_modules_become_done(build, store):
    engine, driver, plan, _ = build([Fault("readback", "mismatch", module="images_11")])
    await engine.run_batch(tasks(), plan)
    assert store.get_module("1000000000001", "images_34")["status"] == "done"
    assert store.get_module("1000000000001", "images_11")["status"] == "attention"
    assert store.get_module("1000000000001", "video")["status"] == "done"
    assert driver.count("submit") == 1


@pytest.mark.asyncio
async def test_rule9_pacing_and_retry_waits_are_not_shortened(build):
    engine, driver, plan, time = build([Fault("open", "timeout", item_id="1000000000001")], modules=["images_11"])
    plan["pacing"]["items_per_batch"] = 2
    await engine.run_batch(tasks("1000000000001", "1000000000002", "1000000000003"), plan)
    assert sum(time.waits) == 20 + 90 + 120
    assert driver.count("open", "1000000000001") == 3  # 两次编辑尝试 + 一次回读
    assert driver.count("submit", "1000000000001") == 1


@pytest.mark.parametrize("action", ["submit", "confirm_saved"])
@pytest.mark.asyncio
async def test_platform_requires_other_fields_records_original_and_never_fills(build, store, action):
    raw = "平台原文：请补填货号和面料成分"
    engine, driver, plan, _ = build([Fault(action, "mandatory_fields", message=raw)])
    result = await engine.run_batch(tasks("1000000000001", "1000000000002"), plan)
    assert result["status"] == "failed"
    assert driver.count("submit", "1000000000001") == 1
    assert driver.count("submit", "1000000000002") == 1
    assert driver.count("open", "1000000000002") == 2
    assert store.get_module("1000000000001", "images_11")["platform_text"] == raw
    assert driver.saved["1000000000001"]["images_11"] == "旧内容:images_11"
    assert not any("fill" in c["action"] for c in driver.calls)


@pytest.mark.asyncio
async def test_save_failure_does_not_retry_or_mark_done(build, store):
    engine, driver, plan, _ = build([Fault("confirm_saved", "save_failed")])
    result = await engine.run_batch(tasks(), plan)
    assert result["status"] == "failed"
    assert driver.count("submit") == 1
    assert driver.count("readback") == 0
    assert store.get_module("1000000000001", "images_11")["status"] == "failed"


@pytest.mark.asyncio
async def test_no_entry_skip_before_delete_preserves_other_results(build, store):
    engine, driver, plan, _ = build([Fault("read_current", "no_entry", module="images_11")])
    await engine.run_batch(tasks(), plan)
    assert driver.count("delete", module="images_11") == 0
    assert store.get_module("1000000000001", "images_11")["status"] == "skipped"
    assert store.get_module("1000000000001", "images_34")["status"] == "done"


@pytest.mark.asyncio
async def test_no_entry_abort_policy_does_not_submit(build):
    engine, driver, plan, _ = build([Fault("read_current", "no_entry", module="images_11")])
    plan["no_entry"] = "abort_item"
    await engine.run_batch(tasks(), plan)
    assert driver.count("submit") == 0


@pytest.mark.asyncio
async def test_dry_run_closes_without_saving_and_is_not_done(build, store):
    engine, driver, plan, _ = build(mode="dry")
    result = await engine.run_batch(tasks(), plan)
    assert result["items"][0]["status"] == "dry"
    assert driver.count("submit") == 0
    assert driver.working is None
    assert store.get_module("1000000000001", "images_11")["status"] == "pending"


@pytest.mark.parametrize("decision,submits", [("submit", 1), ("skip", 0)])
@pytest.mark.asyncio
async def test_confirm_callback_receives_only_verified_data(build, decision, submits):
    received = []
    async def confirm(data):
        received.append(data)
        return decision
    engine, driver, plan, _ = build(mode="confirm", callback=confirm)
    await engine.run_batch(tasks(), plan)
    assert driver.count("submit") == submits
    assert all(m["verified"] for m in received[0]["modules"])
    assert not any("payload" in m for m in received[0]["modules"])


@pytest.mark.asyncio
async def test_disabled_modules_have_no_page_calls(build):
    engine, driver, plan, _ = build(modules=["video"])
    await engine.run_batch(tasks(), plan)
    assert all(c["module"] in (None, "video") for c in driver.calls)


@pytest.mark.asyncio
async def test_stop_before_submit_discards_working_copy(build):
    engine = None
    def on_event(event):
        if event["type"] == "module_result":
            engine.stop()
    engine, driver, plan, _ = build(events=on_event)
    result = await engine.run_batch(tasks("1000000000001", "1000000000002"), plan)
    assert result["status"] == "stopped"
    assert driver.count("submit") == 0
    assert driver.count("open", "1000000000002") == 0
    assert driver.working is None


@pytest.mark.asyncio
async def test_stop_after_submit_still_finishes_save_and_readback(build):
    class StopDriver(FakeDriver):
        async def submit(self):
            await super().submit()
            engine.stop()
            engine.pause()
    engine, driver, plan, _ = build(driver=StopDriver())
    result = await engine.run_batch(tasks("1000000000001", "1000000000002"), plan)
    assert result["status"] == "stopped"
    assert result["items"][0]["status"] == "done"
    assert driver.count("confirm_saved") == 1
    assert driver.count("readback") == 7
    assert driver.count("open", "1000000000002") == 0


@pytest.mark.asyncio
async def test_pause_resume_uses_injected_wait_and_events(build):
    engine = None
    def on_event(event):
        if event["type"] == "waiting" and event["action"] == "paused":
            engine.resume()
    engine, driver, plan, time = build(events=on_event)
    engine.pause()
    await engine.run_batch(tasks(), plan)
    assert time.waits == [0.1]
    assert driver.count("submit") == 1


@pytest.mark.asyncio
async def test_daily_limit_counts_attempted_items_not_retries(build, store):
    engine, driver, plan, _ = build([Fault("open", "timeout", item_id="1000000000001")])
    plan["pacing"]["daily_limit"] = 1
    result = await engine.run_batch(tasks("1000000000001", "1000000000002"), plan)
    assert result["status"] == "stopped"
    assert store.daily_count("2026-11-11") == 1
    assert driver.count("open", "1000000000002") == 0


@pytest.mark.asyncio
async def test_consecutive_failures_stop_before_next_link(build):
    engine, driver, plan, _ = build([Fault("open", "missing_item", times=-1)])
    plan["pacing"]["stop_after_consecutive_failures"] = 2
    result = await engine.run_batch(tasks("1000000000001", "1000000000002", "1000000000003"), plan)
    assert result["status"] == "stopped"
    assert driver.count("open", "1000000000003") == 0


@pytest.mark.asyncio
async def test_resume_skips_done_modules_but_changed_fingerprint_reopens(build, store):
    fingerprints = {m: m for m in MODULE_ORDER}
    def precheck(task):
        return {m: Precheck(m, "ready", fingerprint=fingerprints[m]) for m in MODULE_ORDER}
    engine, driver, plan, _ = build(checks=precheck)
    await engine.run_batch(tasks(), plan)
    calls_before = len(driver.calls)
    skipped = await engine.run_batch(tasks(), plan)
    assert len(driver.calls) == calls_before
    assert skipped["items"][0]["status"] == "skipped"
    assert len(store.list_run_modules(skipped["run_id"])) == 7
    assert store.daily_count("2026-11-11") == 1
    fingerprints["video"] = "changed-video"
    await engine.run_batch(tasks(), plan)
    new_deletes = [c for c in driver.calls[calls_before:] if c["action"] == "delete"]
    assert [c["module"] for c in new_deletes] == ["video"]


@pytest.mark.asyncio
async def test_selected_and_failed_scope_include_repaired_material(build, store):
    fingerprint = ["old"]
    def precheck(task):
        return {m: Precheck(m, "ready", fingerprint=fingerprint[0] + m) for m in MODULE_ORDER}
    engine, driver, plan, _ = build([Fault("add", "add_failed", module="video")], checks=precheck)
    await engine.run_batch(tasks("1000000000001", "1000000000002"), plan, scope="selected", selected_ids=["1000000000001"])
    assert driver.count("open", "1000000000002") == 0
    fingerprint[0] = "fixed"
    result = await engine.run_batch(None, plan, scope="failed")
    assert [i["item_id"] for i in result["items"]] == ["1000000000001"]
    assert result["items"][0]["status"] == "done"


@pytest.mark.asyncio
async def test_material_changed_during_confirmation_never_submits(build):
    fingerprint = ["one"]
    def check(task):
        return {m: Precheck(m, "ready", fingerprint=fingerprint[0] + m) for m in MODULE_ORDER}
    def confirm(data):
        fingerprint[0] = "two"
        return "submit"
    engine, driver, plan, _ = build(checks=check, mode="confirm", callback=confirm)
    await engine.run_batch(tasks(), plan)
    assert driver.count("submit") == 0


@pytest.mark.asyncio
async def test_stop_interrupts_pending_confirmation_safely(build):
    async def confirm(data):
        engine.stop()
        await asyncio.Future()
    engine, driver, plan, _ = build(mode="confirm", callback=confirm)
    result = await engine.run_batch(tasks(), plan)
    assert result["status"] == "stopped"
    assert driver.count("submit") == 0


@pytest.mark.asyncio
async def test_unresolved_prior_submit_blocks_restart_even_after_material_change(build, store):
    task = tasks()[0]
    store.upsert_task(task)
    prior = store.start_run(default_plan())
    store.set_module(task.item_id, "images_11", "pending", fingerprint="prior-material")
    store.record_item(prior, task.item_id, "running", submission_started=True, submission_resolved=False,
                      expected_modules=[{"module": "images_11", "fingerprint": "prior-material"}])
    engine, driver, plan, _ = build()
    result = await engine.run_batch(tasks("1000000000001", "1000000000002"), plan)
    assert result["status"] == "failed"
    assert driver.count("open", "1000000000001") == 0
    assert driver.count("submit", "1000000000002") == 1
    assert store.get_module("1000000000001", "images_11")["fingerprint"] == "prior-material"


@pytest.mark.asyncio
async def test_close_failure_after_submit_does_not_reopen(build):
    engine, driver, plan, _ = build([Fault("close", "timeout")])
    result = await engine.run_batch(tasks("1000000000001", "1000000000002"), plan)
    assert result["status"] == "attention"
    assert driver.count("open") == 1
    assert driver.count("submit") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["dry", "confirm", "auto"])
async def test_guard_real_driver_without_any_page_call(build, mode):
    engine, driver, plan, _ = build()
    driver.is_fake = False
    plan["run_mode"] = mode
    # 未声明已接入模块的驱动，在任何模式都不能开页。
    with pytest.raises(ValueError, match="尚未实现"):
        await engine.run_batch(tasks(), plan)
    assert driver.calls == []


@pytest.mark.asyncio
async def test_duplicate_item_ids_refused_before_submission(build):
    engine, driver, plan, _ = build()
    with pytest.raises(ValueError, match="重复"):
        await engine.run_batch(tasks("1000000000001", "1000000000001"), plan)
    assert driver.calls == []


@pytest.mark.asyncio
async def test_engine_can_reset_controls_after_stopped_run(build):
    engine, driver, plan, _ = build()
    engine.stop()
    first = await engine.run_batch(tasks(), plan)
    assert first["status"] == "stopped"
    assert driver.count("open") == 0
    engine.reset_controls()
    second = await engine.run_batch(tasks(), plan)
    assert second["status"] == "completed"
    assert driver.count("submit") == 1


@pytest.mark.asyncio
async def test_final_verify_catches_later_module_damaging_earlier_one(build):
    class InterferingDriver(FakeDriver):
        async def add(self, module, material):
            await super().add(module, material)
            if module == "size_chart":
                self.working["images_34"] = "被后续动作意外改变"
    engine, driver, plan, _ = build(driver=InterferingDriver())
    await engine.run_batch(tasks(), plan)
    assert driver.count("submit") == 0


@pytest.mark.asyncio
async def test_post_confirmation_verify_rejects_page_changes(build):
    def confirm(data):
        driver.working["video"] = "等待人工期间页面改变"
        return "submit"
    engine, driver, plan, _ = build(mode="confirm", callback=confirm)
    await engine.run_batch(tasks(), plan)
    assert driver.count("submit") == 0


@pytest.mark.asyncio
async def test_attention_during_readback_prevents_further_page_reads(build, store):
    engine, driver, plan, _ = build([Fault("readback", "captcha", module="images_11")])
    result = await engine.run_batch(tasks("1000000000001", "1000000000002"), plan)
    assert result["status"] == "attention"
    assert driver.count("readback") == 2
    assert driver.count("open", "1000000000002") == 0
    assert store.get_module("1000000000001", "images_34")["status"] == "done"
    assert store.get_module("1000000000001", "video")["status"] == "attention"


@pytest.mark.asyncio
async def test_material_becomes_invalid_while_queued_never_opens_or_deletes(build):
    invalid = set()
    def check(task):
        return {m: Precheck(m, "invalid" if task.item_id in invalid else "ready",
                           reasons=["排队期间文件已损坏"] if task.item_id in invalid else [],
                           fingerprint=m) for m in MODULE_ORDER}
    def event(data):
        if data["type"] == "waiting" and data["action"] == "item_gap":
            invalid.add("1000000000002")
    engine, driver, plan, _ = build(checks=check, events=event, modules=["video"])
    await engine.run_batch(tasks("1000000000001", "1000000000002"), plan)
    assert driver.count("open", "1000000000002") == 0
    assert driver.count("delete", "1000000000002") == 0
    assert driver.count("submit", "1000000000002") == 0


@pytest.mark.asyncio
async def test_material_changed_after_read_current_never_deletes_module(build):
    fingerprint = ["old"]
    def check(task):
        return {m: Precheck(m, "ready", fingerprint=fingerprint[0] + m) for m in MODULE_ORDER}
    class ChangingDriver(FakeDriver):
        async def read_current(self, module):
            current = await super().read_current(module)
            fingerprint[0] = "changed"
            return current
    engine, driver, plan, _ = build(checks=check, driver=ChangingDriver())
    await engine.run_batch(tasks(), plan)
    assert driver.count("read_current") == 1
    assert driver.count("delete") == 0
    assert driver.count("submit") == 0
