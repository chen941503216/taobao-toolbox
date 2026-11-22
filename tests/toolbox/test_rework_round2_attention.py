"""第二轮第 1 条：提交前人工介入停批，但不锁住未保存的模块。"""
from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from toolbox.engine import Engine, FakeDriver, Fault
from toolbox.engine.fake import MESSAGES
from toolbox.engine.plan import default_plan
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


A, B = "1000000000001", "1000000000002"


class FinalVerifyFaultDriver(FakeDriver):
    """将故障放在所有模块填完后的核对，而非模块内的第一次核对。"""

    def __init__(self, initial, fault):
        super().__init__(initial=initial)
        self.final_fault = fault

    async def verify(self, module, material):
        if (self.final_fault is not None and self.item_id == A
                and module == "images_11" and self.count("verify", A, module) == 1):
            self.faults.append(self.final_fault)
            self.final_fault = None
        return await super().verify(module, material)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["captcha", "slider", "login_expired", "account_mismatch"])
@pytest.mark.parametrize("stage", ["delete", "check_page", "final_verify"])
async def test_round2_pre_submit_intervention_stays_pending_and_resumes_without_manual_registration(
        tmp_path, kind, stage):
    plan = default_plan()
    plan["run_mode"] = "auto"
    for module in MODULE_ORDER:
        plan["modules"][module]["enabled"] = module in ("images_34", "images_11", "video")
    initial = {A: {module: "旧内容:" + module for module in MODULE_ORDER}}
    initial[A]["video"] = "new-video"
    reason = MESSAGES[kind]
    action = "verify" if stage == "final_verify" else stage
    fault = Fault(action, kind, item_id=A,
                  module=None if stage == "check_page" else "images_11",
                  message=reason, screenshot_path="/tmp/round2-attention.png")
    driver = (FinalVerifyFaultDriver(initial, fault) if stage == "final_verify"
              else FakeDriver(initial=initial, faults=[fault]))
    now = [datetime(2026, 11, 11, 9)]

    async def sleep(seconds):
        now[0] += timedelta(seconds=seconds)

    with StateStore(tmp_path / "state.sqlite3") as store:
        store.upsert_task(Task(A, "."))
        store.set_module(A, "video", "done", fingerprint="new-video", reason="上次已回读通过")
        completed_video = deepcopy(store.get_module(A, "video"))
        engine = Engine(
            driver, store,
            prechecker=lambda task: {
                module: Precheck(module, "ready", fingerprint="new-" + module)
                for module in MODULE_ORDER
            },
            sleep=sleep, clock=lambda: now[0], random_uniform=lambda low, high: low,
            lock_path=tmp_path / "run.lock", run_dir=tmp_path / "runs",
        )
        tasks = [Task(A, "."), Task(B, ".")]

        first = await engine.run_batch(tasks, plan)

        assert first["status"] == "attention"
        assert first["items"][0]["stop_batch"] is True
        assert first["items"][0]["attempts"] == 1
        assert driver.count("open", A) == 1
        assert driver.count("open", B) == 0
        assert driver.count("submit") == 0
        assert driver.saved == initial
        assert driver.working is None
        assert store.unresolved_submissions() == {}
        record = store.list_run_items(first["run_id"])[0]
        assert record["status"] == "attention"
        assert record["reason"] == reason
        assert record["error_type"] == kind
        assert record["action"] == action
        assert record["screenshot_path"] == "/tmp/round2-attention.png"
        assert not record.get("submission_started", False)
        events = store.list_events(first["run_id"])
        assert any(event["type"] == "attention" and event["item_id"] == A
                   and event["message"] == reason and event["error_type"] == kind
                   and event["action"] == action for event in events)
        assert store.get_module(A, "images_34")["status"] == "pending"
        assert store.get_module(A, "images_11")["status"] == "pending"
        assert store.get_module(A, "video") == completed_video
        assert driver.count("delete", A, "video") == 0

        # 故障已由人处理（一次性故障已消耗），直接再运行，不登记 resolve/reset。
        second = await engine.run_batch(tasks, plan)

        assert second["status"] == "completed"
        assert [item["status"] for item in second["items"]] == ["done", "done"]
        assert driver.count("open", A) == 3  # 首轮一次，第二轮编辑与回读各一次。
        assert driver.count("submit", A) == 1
        assert driver.count("submit", B) == 1
        assert driver.saved[A]["images_11"] == "new-images_11"
        assert store.get_module(A, "images_11")["status"] == "done"
        assert store.get_module(A, "video") == completed_video
        assert driver.count("delete", A, "video") == 0
        assert store.list_run_items(first["run_id"])[0] == record
        assert store.list_events(first["run_id"]) == events


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["dry", "confirm"])
async def test_round2_pre_submit_close_intervention_records_reason_and_stops(tmp_path, mode):
    plan = default_plan()
    plan["run_mode"] = mode
    for module in MODULE_ORDER:
        plan["modules"][module]["enabled"] = module == "images_11"
    reason = "关闭编辑页时出现验证码，需要人工介入"
    screenshot_path = "/tmp/round2-close-attention.png"
    initial = {A: {module: "旧内容:" + module for module in MODULE_ORDER}}
    driver = FakeDriver(initial=initial, faults=[Fault(
        "close", "captcha", item_id=A, message=reason, screenshot_path=screenshot_path,
    )])
    now = [datetime(2026, 11, 11, 9)]

    async def sleep(seconds):
        now[0] += timedelta(seconds=seconds)

    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = Engine(
            driver, store,
            prechecker=lambda task: {
                module: Precheck(module, "ready", fingerprint="new-" + module)
                for module in MODULE_ORDER
            },
            confirm_callback=lambda data: "skip", sleep=sleep, clock=lambda: now[0],
            random_uniform=lambda low, high: low,
            lock_path=tmp_path / "run.lock", run_dir=tmp_path / "runs",
        )

        result = await engine.run_batch([Task(A, "."), Task(B, ".")], plan)

        assert result["status"] in ("attention", "stopped")
        assert driver.count("open", B) == 0
        assert driver.count("open", A) == 1
        assert driver.count("submit") == 0
        assert driver.saved == initial
        assert store.get_module(A, "images_11")["status"] == "pending"
        assert store.unresolved_submissions() == {}
        record = store.list_run_items(result["run_id"])[0]
        assert reason in record["reason"]
        assert record["error_type"] == "captcha"
        assert record["action"] == "close"
        assert record["screenshot_path"] == screenshot_path
        assert reason in result["items"][0]["reason"]
        assert any(event["type"] == "attention" and event["item_id"] == A
                   and reason in event["message"] and event["error_type"] == "captcha"
                   and event["action"] == "close" and event["submission_started"] is False
                   for event in store.list_events(result["run_id"]))


@pytest.mark.asyncio
async def test_round2_post_submit_close_intervention_marks_submission_started(tmp_path):
    plan = default_plan()
    plan["run_mode"] = "auto"
    for module in MODULE_ORDER:
        plan["modules"][module]["enabled"] = module == "images_11"
    initial = {A: {module: "旧内容:" + module for module in MODULE_ORDER}}
    driver = FakeDriver(initial=initial, faults=[
        Fault("close", "captcha", item_id=A, message="提交后关页遇到验证码", screenshot_path="/tmp/post-close.png"),
    ])
    now = [datetime(2026, 11, 11, 9)]

    async def sleep(seconds):
        now[0] += timedelta(seconds=seconds)

    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = Engine(
            driver, store,
            prechecker=lambda task: {
                module: Precheck(module, "ready", fingerprint="new-" + module)
                for module in MODULE_ORDER
            },
            sleep=sleep, clock=lambda: now[0], random_uniform=lambda low, high: low,
            lock_path=tmp_path / "run.lock", run_dir=tmp_path / "runs",
        )
        result = await engine.run_batch([Task(A, "."), Task(B, ".")], plan)
        assert A in store.unresolved_submissions()
        assert any(event["type"] == "attention" and event["item_id"] == A
                   and event["action"] == "close" and event["error_type"] == "captcha"
                   and event["submission_started"] is True
                   for event in store.list_events(result["run_id"]))
