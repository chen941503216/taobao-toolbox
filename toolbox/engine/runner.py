"""单链接事务和批次调度。提交边界之后绝不进入重试分支。"""
import asyncio
import inspect
import json
import random
import threading
from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from toolbox.compat import sanitize
from toolbox.core.lock import SingleInstanceLock
from toolbox.core.paths import default_lock_path, guard_fake_store_path
from toolbox.core.sleep_guard import SleepGuard
from toolbox.core.notifier import WebhookNotifier
from toolbox.models import MODULE_ORDER, parse_expected_modules
from toolbox.modules import MODULES
from toolbox.report import export_report, save_baseline
from toolbox.report.baseline import _baseline_data
from toolbox.report.artifacts import run_directory, proof_directory, atomic_target
from toolbox.report.visual import export_visual_report
from .driver import ATTENTION_KINDS, DriverError, MissingPreuploadedError
from .plan import PlanError, default_plan, validate_plan
from .real_gate import guard_driver_plan
from .selection import fake_run_ids, module_done, select_tasks


class _Stopped(Exception):
    pass


class Engine:
    """在一个常驻工作线程/事件循环中使用；控制方法可由界面线程调用。

    event_callback 接收普通字典，建议直接 queue.put；confirm_callback 返回
    submit/skip，可返回 awaitable。事件回调不接收尺码原始数据；确认回调
    可接收去凭证的留底现状，此现状不写入事件日志。
    sleep(seconds)、clock()->datetime 和 random_uniform(lo,hi) 均可注入。
    registry_path 可指定审核人提供的放行登记，默认读取仓库登记；只读不写。
    """

    def __init__(self, driver, store, *, prechecker=None, sleep=asyncio.sleep,
                 clock=datetime.now, event_callback=None, confirm_callback=None,
                 lock_path=None, run_dir=None, random_uniform=random.uniform,
                 registry_path=None, sleep_guard_factory=SleepGuard, notifier=None):
        self.driver = driver
        self.store = store
        if prechecker is None:
            from toolbox.materials import MaterialPrechecker, MaterialSettings
            prechecker = MaterialPrechecker(MaterialSettings(min_item_id_digits=store.min_item_id_digits))
        self.prechecker = prechecker
        self.sleep = sleep
        self.clock = clock
        self.event_callback = event_callback
        self.confirm_callback = confirm_callback
        self.lock_path = Path(lock_path) if lock_path is not None else default_lock_path()
        self.run_dir = Path(run_dir) if run_dir is not None else Path(store.path).parent / "runs"
        self.random_uniform = random_uniform
        self.registry_path = Path(registry_path) if registry_path is not None else None
        self.sleep_guard_factory = sleep_guard_factory
        self.notifier = notifier or WebhookNotifier()
        self._paused = threading.Event()
        self._stopped = threading.Event()
        self._submitted_ids = set()
        self._verification_count = 0
        self._unresolved_items = {}
        self._opened_items = 0
        self._pacing_due = False
        self._running = False
        self._control_lock = threading.Lock()
        self._submit_lock = threading.Lock()

    def _manual_reason(self, item_id, reason):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("人工操作原因必填")
        if self.store.get_task(item_id) is None:
            raise ValueError("未登记宝贝ID：" + str(item_id))
        return reason.strip()

    def resolve(self, item_id, outcome, reason, expected_run_id=None):
        """登记人工核查结论；保存结论使用原提交期望，不读取当前素材。"""
        with self._run_guard():
            reason = self._manual_reason(item_id, reason)
            if outcome not in ("saved", "not_saved"):
                raise ValueError("人工核查结论必须为 saved 或 not_saved")
            if expected_run_id is not None and (not isinstance(expected_run_id, str) or not expected_run_id.strip()):
                raise ValueError("核查批次编号格式不合格")
            target = self.store.resolve_target(item_id)
            if target is None:
                raise ValueError("该链接没有未解决提交意图或待人工模块")
            actual_run_id = target["run_id"]
            if expected_run_id is not None and actual_run_id != expected_run_id:
                raise ValueError("该链接的待核查批次已变更为 {}（当前窗口对应 {}），请刷新「待人工」后重新打开核查窗口".format(
                    actual_run_id or "无明确批次", expected_run_id))
            if outcome == "saved" and not target["can_save"]:
                if target.get("stage_unknown"):
                    raise ValueError("该链接提交阶段未明且缺少提交期望指纹，不能登记 saved；请核对千牛后登记 not_saved")
                if item_id in self.store.unresolved_submissions():
                    raise ValueError("上次提交缺少完整的期望指纹，不能登记 saved；请核对千牛后登记 not_saved（未确认提交禁止直接重置）")
                raise ValueError("没有上次提交的期望指纹，不能登记 saved；请用 not_saved 或 reset")
            return self.store.apply_manual_action(item_id, target["modules"], "resolve", reason, outcome,
                                                  target["source_run_id"])

    def reset(self, item_id, modules, reason):
        """指定模块退回待办；未解决提交意图或阶段未明告警必须先 resolve。"""
        with self._run_guard():
            reason = self._manual_reason(item_id, reason)
            if item_id in self.store.unresolved_submissions():
                raise ValueError("存在未解决提交意图，必须先 resolve 人工对账，不能 reset 绕过")
            if item_id in self.store.unknown_stage_attentions():
                raise ValueError("存在提交阶段未明的历史告警，必须先 resolve 人工对账，不能 reset 绕过")
            if isinstance(modules, str):
                raise ValueError("modules 必须为模块名列表")
            modules = list(modules)
            if not modules or len(set(modules)) != len(modules) or any(m not in MODULE_ORDER for m in modules):
                raise ValueError("请选择不重复的有效模块")
            expected = [{"module": m, "fingerprint": self.store.get_module(item_id, m)["fingerprint"]} for m in modules]
            return self.store.apply_manual_action(item_id, expected, "reset", reason)

    def pause(self):
        self._paused.set()

    def resume(self):
        self._paused.clear()

    def stop(self):
        with self._submit_lock:
            self._stopped.set()

    def reset_controls(self):
        """停止后开始新批次前调用；运行中禁止清除停止请求。"""
        with self._control_lock:
            if self._running:
                raise RuntimeError("运行中不能重置控制状态，请先等待批次结束")
            self._stopped.clear()
            self._paused.clear()

    @contextmanager
    def _run_guard(self):
        with self._control_lock:
            if self._running:
                raise RuntimeError("同一个执行引擎正在运行另一批任务")
            self._running = True
        try:
            with SingleInstanceLock(self.lock_path):
                yield
        finally:
            with self._control_lock:
                self._running = False

    async def _sleep(self, seconds):
        await self.sleep(seconds)
        # 注入无等待的测试时也给确认 Future、GUI 队列等一个调度机会。
        await asyncio.sleep(0)

    async def _emit(self, kind, run_id, **fields):
        event = {"type": kind, "time": self.clock().isoformat(), "run_id": run_id}
        event.update(fields)
        for key in ("message", "reason", "platform_text"):
            if key in event:
                event[key] = sanitize(event[key])
        # 高频倒计时仅用于界面刷新，不能追加进永久审计日志。
        if kind != "waiting":
            self.store.record_event(event)
        if self.event_callback is not None:
            try:
                result = self.event_callback(deepcopy(event))
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                # 界面断开不能在提交后打断核对，也不能改变模块状态。
                # 一个失联的回调也不能让逐秒通知间接写爆日志。
                if getattr(self, "_callback_error_run_id", None) != run_id:
                    self._callback_error_run_id = run_id
                    self.store.record_event({"type": "callback_error", "time": self.clock().isoformat(),
                                             "run_id": run_id, "message": sanitize(str(exc))})

    async def _safe_point(self, run_id):
        if self._stopped.is_set():
            raise _Stopped()
        if not self._paused.is_set():
            return False
        await self._emit("paused", run_id, action="paused", result="paused")
        ticks = 0
        while self._paused.is_set():
            if ticks % 10 == 0:
                await self._emit("waiting", run_id, action="paused", result="paused", remaining_seconds=None)
            await self._sleep(0.1)
            ticks += 1
            if self._stopped.is_set():
                raise _Stopped()
        await self._emit("resumed", run_id, action="paused", result="running")
        if self._stopped.is_set():
            raise _Stopped()
        return True

    async def _wait(self, seconds, run_id, action):
        remaining = float(seconds)
        if remaining <= 0:
            return
        await self._emit("wait_start", run_id, action=action, reason=action,
                         result="waiting", total_seconds=remaining)
        result = "completed"
        try:
            while remaining > 0:
                await self._safe_point(run_id)
                await self._emit("waiting", run_id, action=action, result="waiting", remaining_seconds=remaining)
                step = min(1.0, remaining)
                await self._sleep(step)
                remaining -= step
        except BaseException:
            result = "stopped"
            raise
        finally:
            await self._emit("wait_end", run_id, action=action, reason=action,
                             result=result, remaining_seconds=remaining)

    def _set(self, task, module, status, run_id, **fields):
        prior = self.store.get_module(task.item_id, module)
        fields.setdefault("source_run_id", run_id)
        if prior.get("baseline_path") and "baseline_path" not in fields:
            fields["baseline_path"] = prior["baseline_path"]
        self.store.set_module(task.item_id, module, status, run_id=run_id, **fields)

    async def _result(self, task, module, status, run_id, **fields):
        self._set(task, module, status, run_id, **fields)
        await self._emit("module_result", run_id, item_id=task.item_id, module=module, result=status, **fields)

    async def _close(self, run_id, task, interventions=None, submission_started=None):
        submitted = task.item_id in self._submitted_ids if submission_started is None else bool(submission_started)
        try:
            await self.driver.close()
            return True
        except Exception as exc:
            self.stop()
            self._item_close_failure = exc
            intervention = isinstance(exc, DriverError) and exc.kind in ATTENTION_KINDS
            if intervention:
                self.stop()
                if interventions is not None:
                    interventions.append(exc)
            await self._emit("attention" if intervention else "close_failed", run_id,
                             item_id=task.item_id, action="close", result="attention" if intervention else "failed",
                             message="关闭编辑页失败：" + str(exc), submission_started=submitted,
                             **({"error_type": exc.kind, "screenshot_path": exc.screenshot_path} if intervention else {}))
            return False

    async def _confirm(self, data):
        if self.confirm_callback is None:
            return "skip"
        decision = self.confirm_callback(data)
        if inspect.isawaitable(decision):
            future = asyncio.ensure_future(decision)
            try:
                while not future.done():
                    await self._safe_point(data["run_id"])
                    await self._sleep(0.1)
                decision = await future
            except BaseException:
                future.cancel()
                await asyncio.gather(future, return_exceptions=True)
                raise
        if decision in ("submit", "提交"):
            return "submit"
        if decision in ("skip", "跳过"):
            return "skip"
        raise DriverError("deterministic", "逐品确认回调必须返回 submit 或 skip")

    def _prepare(self, task, plan):
        checks = self.prechecker(task)
        for module in MODULE_ORDER:
            if plan["modules"][module]["enabled"]:
                self.store.sync_fingerprint(task.item_id, module, checks[module].fingerprint)
        return checks

    async def run_batch(self, tasks=None, plan=None, scope="all", selected_ids=None, *,
                        initial_gap=False, shop_name=None, report_failure_is_warning=False):
        """唯一建议的运行入口；单链接也传 [task]，以共享锁和运行记录。

        scope 为 all/selected/failed/unfinished；已完成且指纹不变的模块总跳过。
        返回 run_id/status/items/report_path/visual_report_path。每次调用重新开始一个运行记录。
        initial_gap 供真实界面只读自检确认后使用，首个实际访问前缓冲 3 秒。
        shop_name 保存本次人工确认的店铺名；它是报告快照，不替代驱动账号核对。
        """
        plan = deepcopy(default_plan() if plan is None else plan)
        errors = validate_plan(plan)
        if errors:
            raise PlanError(errors)
        if scope not in ("all", "selected", "failed", "unfinished"):
            raise ValueError("范围必须是 all、selected、failed 或 unfinished")
        guard_driver_plan(self.driver, plan, registry_path=self.registry_path)
        if getattr(self.driver, "is_fake", False) and getattr(self.store, "path", None) is not None:
            guard_fake_store_path(self.store.path)
            has_runs = self.store.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'"
            ).fetchone()
            if has_runs and self.store.connection.execute(
                "SELECT 1 FROM runs WHERE json_extract(fields, '$.driver') = 'real' LIMIT 1"
            ).fetchone() is not None:
                raise ValueError("该状态库包含真实店铺运行记录，禁止使用假驱动混写")
        require_real = not self.driver.is_fake
        with self._run_guard(), self.sleep_guard_factory():
            tasks = list(self.store.list_tasks() if tasks is None else tasks)
            ids = [task.item_id for task in tasks]
            if len(ids) != len(set(ids)):
                raise ValueError("同一次运行不能包含重复宝贝ID")
            for task in tasks:
                self.store.upsert_task(task)
            self._unresolved_items = self.store.unresolved_submissions()
            self._unknown_stage_items = self.store.unknown_stage_attentions()
            ignored_runs = fake_run_ids(self.store) if require_real else frozenset()
            prepared = select_tasks(self.store, tasks, plan, self.prechecker, scope, selected_ids,
                                    require_real=require_real)
            for selection in prepared:
                if not selection.held:
                    for module in MODULE_ORDER:
                        if plan["modules"][module]["enabled"]:
                            self.store.sync_fingerprint(selection.task.item_id, module,
                                                        selection.checks[module].fingerprint)
            self._submitted_ids = set()
            self._verification_count = 0
            self._opened_items = 0
            self._pacing_due = bool(initial_gap)
            started = self.clock()
            confirmed_shop = (getattr(self.driver, "shop_name", "") if shop_name is None else shop_name) or ""
            run_id = self.store.start_run(plan, started_at=started.isoformat(),
                                         driver="fake" if self.driver.is_fake else "real", scope=scope,
                                         selected_ids=(sorted(selected_ids) if scope == "selected" and selected_ids is not None else []),
                                         shop_name=confirmed_shop)
            items = []
            status, stopped_reason = "completed", ""
            consecutive = 0
            pacing = plan["pacing"]
            try:
                set_run_directory = getattr(self.driver, "set_run_directory", None)
                if set_run_directory is not None:
                    set_run_directory(self.run_dir / run_id)
                for selection in prepared:
                    task, checks = selection.task, selection.checks
                    await self._safe_point(run_id)
                    # 保留本次报告快照，但不占每日尝试名额、不开页。
                    active = [m for m in MODULE_ORDER if plan["modules"][m]["enabled"]]
                    if (task.item_id not in self._unresolved_items
                            and task.item_id not in self._unknown_stage_items
                            and active and all(module_done(self.store.get_module(task.item_id, m), checks[m],
                                                           ignored_run_ids=ignored_runs) for m in active)):
                        await self._emit("item_skipped", run_id, item_id=task.item_id, result="done", message="素材未变，已完成模块不重跑")
                        self.store.record_item(run_id, task.item_id, "skipped", started_at=self.clock().isoformat(), counted=False,
                                               reason="素材未变，已完成模块不重跑", note=task.note,
                                               attempts=0, finished_at=self.clock().isoformat())
                        items.append({"item_id": task.item_id, "status": "skipped", "reason": "素材未变，已完成模块不重跑", "attempts": 0,
                                      "systemic_failure": False, "stop_batch": False})
                        continue
                    held = (task.item_id in self._unresolved_items
                            or task.item_id in self._unknown_stage_items
                            or any(self.store.get_module(task.item_id, m)["status"] == "attention" for m in active))
                    if held:
                        items.append(await self._skip_attention(task, run_id))
                        continue
                    outcome = await self.run_item(task, plan, run_id, checks)
                    items.append(outcome)
                    record = self.store.get_run_item(run_id, task.item_id)
                    if record.get("counted"):
                        self._opened_items += 1
                        self._pacing_due = True
                    if outcome.get("stop_batch"):
                        status = "attention" if outcome["status"] == "attention" and not outcome.get("user_stopped") else "stopped"
                        stopped_reason = outcome.get("reason", "需要人工介入")
                        break
                    if outcome.get("systemic_failure"):
                        consecutive += 1
                    elif outcome["status"] in ("done", "dry"):
                        consecutive = 0
                    if consecutive >= pacing["stop_after_consecutive_failures"]:
                        status, stopped_reason = "stopped", "连续失败达到上限，已停止整批"
                        break
                    if self._stopped.is_set():
                        status, stopped_reason = "stopped", "用户停止或页面关闭异常"
                        break
                if status == "completed" and any(item["status"] in ("failed", "invalid", "attention") for item in items):
                    status = "failed"
            except _Stopped:
                status, stopped_reason = "stopped", "用户停止"
            except BaseException as exc:
                status, stopped_reason = "failed", sanitize(str(exc))
                raise
            finally:
                elapsed = max(0.0, (self.clock() - started).total_seconds())
                summary = self._notification_summary(items, confirmed_shop, plan, elapsed,
                    "intervention" if status == "attention" or any(i.get("stop_batch") and i.get("action") in ("close", "readback") for i in items)
                    else "systemic" if consecutive >= pacing["stop_after_consecutive_failures"] else status)
                # 停批告警在导出报告之前发出；通知的网络/日志异常不会中断收尾。
                if status in ("attention", "stopped") and summary["reason"] in ("intervention", "systemic"):
                    await self._notify("stopped", summary, run_id)
                report_path, visual_report_path, report_error = "", "", ""
                try:
                    self.store.finish_run(run_id, finished_at=self.clock().isoformat(), status=status,
                                          elapsed_seconds=elapsed, verification_count=self._verification_count,
                                          stopped_reason=stopped_reason)
                    directory = None
                    try:
                        directory = run_directory(self.run_dir, run_id)
                        report_path = str(export_report(self.store, run_id, directory / "report.xlsx"))
                    except Exception:
                        if not report_failure_is_warning:
                            raise
                        report_error = "运行结束时 Excel 报告生成失败，可在历史批次中补导出。"
                        await self._artifact_warning("report_warning", run_id)
                    if directory is not None:
                        try:
                            visual_report_path = str(export_visual_report(self.store, run_id, directory))
                        except Exception:
                            visual_error = "验收画报生成失败，请查看本批 Excel 报告或运行日志。"
                            if report_failure_is_warning:
                                report_error = "；".join(filter(None, (report_error, visual_error)))
                            await self._artifact_warning("visual_report_warning", run_id)
                    await self._emit("batch_end", run_id, result=status, message=stopped_reason, report_path=report_path,
                                     visual_report_path=visual_report_path,
                                     elapsed_seconds=elapsed, verification_count=self._verification_count)
                except BaseException:
                    summary["reason"] = "failed"
                    raise
                finally:
                    await self._notify("finished", summary, run_id)
            result = {"run_id": run_id, "status": status, "items": items, "report_path": report_path,
                      "visual_report_path": visual_report_path, "reason": stopped_reason,
                      "elapsed_seconds": elapsed, "verification_count": self._verification_count,
                      "driver": "fake" if self.driver.is_fake else "real", "shop_name": confirmed_shop}
            if report_error:
                result["report_error"] = report_error
            return result

    async def _skip_attention(self, task, run_id):
        unknown_stage = getattr(self, "_unknown_stage_items", {})
        if task.item_id in self._unresolved_items:
            reason = "待人工，未处理：上次提交结果未确认，必须先 resolve；保留原素材指纹"
        elif task.item_id in unknown_stage:
            reason = "待人工，未处理：历史告警提交阶段未明，须先核对千牛并登记核查结论（未保存）"
        else:
            reason = "待人工，未处理；请先 resolve 人工核查结论或 reset 待人工模块"
        self.store.record_item(run_id, task.item_id, "attention", started_at=self.clock().isoformat(), counted=False, unprocessed=True, note=task.note)
        if task.item_id in self._unresolved_items:
            previous = self._unresolved_items[task.item_id]
            parsed_modules, _ = parse_expected_modules(previous.get("expected_modules"))
            source_run_id = previous.get("run_id")
            for expected in parsed_modules:
                prior = self.store.get_module(task.item_id, expected["module"])
                if prior["status"] not in ("done", "attention"):
                    raw_fp = expected.get("fingerprint")
                    expected_fp = raw_fp if isinstance(raw_fp, str) and raw_fp.strip() else ""
                    set_kwargs = {
                        "reason": reason,
                        "fingerprint": expected_fp or prior.get("fingerprint", ""),
                        "action": "recovery",
                    }
                    if isinstance(source_run_id, str) and source_run_id.strip():
                        set_kwargs["source_run_id"] = source_run_id.strip()
                    self._set(task, expected["module"], "attention", run_id, **set_kwargs)
        await self._emit("item_skipped", run_id, item_id=task.item_id, result="attention", message=reason)
        return self._finish_item(task, run_id, "attention", reason, 0, counted=False, unprocessed=True)

    async def run_item(self, task, plan, run_id, checks=None):
        """内部事务入口；调用方应优先使用 run_batch([task]) 持有单实例锁。"""
        close_interventions = []
        self._item_close_failure = None
        result = await self._run_item(task, plan, run_id, checks, close_interventions)
        if self._item_close_failure is not None:
            exc = self._item_close_failure
            error = exc if isinstance(exc, DriverError) else DriverError("close_failed", str(exc))
            # 关闭在 finally 中执行；在正常收尾后更新结果，不能吞掉取消或异常。
            return self._finish_item(task, run_id, "attention",
                                     result["reason"] + "；关闭编辑页失败：" + str(error), result["attempts"],
                                     action="close", error_type=error.kind, platform_text=str(error),
                                     screenshot_path=error.screenshot_path, stop_batch=True,
                                     submission_started=(task.item_id in self._submitted_ids),
                                     **({"submission_resolved": False} if task.item_id in self._submitted_ids else {}))
        return result

    async def _driver_details(self, task, run_id, error):
        if not getattr(error, 'details', None):
            return
        from toolbox.report.diagnostics import save_driver_details
        try:
            path = save_driver_details(self.run_dir, run_id, task.item_id, error)
            if path:
                await self._emit('sku_diff', run_id, item_id=task.item_id, module='sku_images',
                                 message=str(error), diagnostic_path=str(path))
        except Exception as exc:
            # 留证失败不改变原始失败的事务/停批判定。
            await self._emit('diagnostic_warning', run_id, item_id=task.item_id,
                             message='SKU 差异留证失败：' + sanitize(exc))

    async def _validate_driver_materials(self, task, materials, run_id, attempts):
        """驱动专有限制在等待/开页前检查；不合格不进入页面重试。"""
        try:
            await self.driver.validate_materials(task, materials)
        except DriverError as error:
            if error.kind not in ("invalid_material", "deterministic"):
                raise
            targets = [error.module] if error.module in materials else list(materials)
            for module in materials:
                if module not in targets:
                    self._set(task, module, "pending", run_id, reason="本链接尚未提交", attempt=attempts)
            for module in targets:
                await self._result(task, module, "invalid", run_id, reason=str(error),
                                   error_type=error.kind, action="driver_material_check", attempt=attempts,
                                   screenshot_path=error.screenshot_path, platform_text=str(error))
            return self._finish_item(task, run_id, "invalid", "素材不合格，本次未打开链接：" + str(error),
                                     attempts, action="driver_material_check", error_type=error.kind,
                                     platform_text=str(error), screenshot_path=error.screenshot_path)
        return None

    async def _run_item(self, task, plan, run_id, checks, close_interventions):
        self.store.record_item(run_id, task.item_id, "running", started_at=self.clock().isoformat(),
                               counted=False, note=task.note, submission_started=False)
        await self._emit("item_start", run_id, item_id=task.item_id, result="running")
        checks = checks if checks is not None else self._prepare(task, plan)
        enabled = [m for m in MODULE_ORDER if plan["modules"][m]["enabled"]]
        ignored_runs = fake_run_ids(self.store) if not self.driver.is_fake else frozenset()
        invalid = []
        ready = []
        for module in enabled:
            check = checks[module]
            if module_done(self.store.get_module(task.item_id, module), check, ignored_run_ids=ignored_runs):
                continue
            if check.status == "invalid":
                invalid.append(module)
                await self._result(task, module, "invalid", run_id, reason="；".join(check.reasons), action="precheck")
            elif check.status == "no_material":
                await self._result(task, module, "no_material", run_id, reason="；".join(check.reasons) or "无素材，跳过", action="precheck")
            elif check.status == "ready":
                ready.append(module)
            else:
                raise ValueError("预检返回未知状态：" + check.status)
        if invalid:
            return self._finish_item(task, run_id, "invalid", "素材预检不合格，本链接未打开", 0)
        if not ready:
            completed = any(self.store.get_module(task.item_id, m)["status"] == "done" for m in enabled)
            reason = "有素材的启用模块均已完成，其余模块无素材，跳过" if completed else "没有需要更换的素材"
            return self._finish_item(task, run_id, "skipped", reason, 0)
        rejected = await self._validate_driver_materials(
            task, {module: checks[module] for module in ready}, run_id, 0)
        if rejected is not None:
            return rejected
        recovered_missing = False
        recovery_budget = getattr(self.driver, "set_material_recovery_available", None)
        if recovery_budget is not None:
            recovery_budget(True)
        for attempt in range(1, plan["retry"]["max_attempts"] + 1):
            current, action = None, "open"
            baseline_paths = {}
            baseline_summaries = {}
            prepared = []
            submitted = False
            mutation_started = False
            exit_cause = None
            try:
                await self._safe_point(run_id)
                for module in ready:
                    self._set(task, module, "pending", run_id, reason="本链接尚未提交", attempt=attempt)
                while True:
                    # 等待前排除失效素材；等待后再次复查，过期预检不能授权开页。
                    await self._safe_point(run_id)
                    action = "material_recheck"
                    fresh = self.prechecker(task)
                    for current in ready:
                        if fresh[current].status != "ready" or fresh[current].fingerprint != checks[current].fingerprint:
                            raise DriverError("material_changed", "打开链接前素材发生变化或已不合格，请重新预检：" + "；".join(fresh[current].reasons))
                    current, action = None, "driver_material_check"
                    rejected = await self._validate_driver_materials(
                        task, {module: fresh[module] for module in ready}, run_id, attempt - 1)
                    if rejected is not None:
                        return rejected
                    current, action = None, "open"
                    record = self.store.get_run_item(run_id, task.item_id)
                    pacing = plan["pacing"]
                    if not record.get("counted") and self.store.daily_count(self.clock().date()) >= pacing["daily_limit"]:
                        return self._finish_item(task, run_id, "pending", "已达到每日链接上限", attempt - 1, stop_batch=True)
                    if not self._pacing_due:
                        break
                    if self._opened_items == 0:
                        # 仅自检确认会在尚未处理链接时启用等待。
                        gap, seconds = "startup_buffer", 3
                    else:
                        batch_boundary = self._opened_items % pacing["items_per_batch"] == 0
                        gap = "batch_gap" if batch_boundary else "item_gap"
                        bounds = pacing["batch_gap_seconds"] if batch_boundary else pacing["gap_seconds"]
                        seconds = self.random_uniform(*bounds)
                    await self._wait(seconds, run_id, gap)
                    # 等待只消费一次；本次开页失败也不重复等待。
                    self._pacing_due = False
                    if seconds <= 0:
                        break
                title = ""
                use_preflight = bool(getattr(self.driver, "supports_edit_preflight", False))
                if not use_preflight:
                    current, action = None, "prepare_materials"
                    materials = {module: fresh[module] for module in ready}
                    if self.driver.preparation_uses_page(materials) and not record.get("counted"):
                        # 预传即访问平台，失败也占一个链接额度；编辑页尚未打开。
                        self.store.record_item(run_id, task.item_id, "running", counted=True,
                                               opened_at=self.clock().isoformat())
                        record["counted"] = True
                    await self.driver.prepare_materials(task, materials)
                    await self._safe_point(run_id)
                    action = "open"
                    await self.driver.open(task.item_id)
                    if not record.get("counted"):
                        self.store.record_item(run_id, task.item_id, "running", counted=True, opened_at=self.clock().isoformat())
                        record["counted"] = True
                    action = "check_page"
                    await self.driver.check_page()
                    configure_discount = getattr(self.driver, "prepare_smart_discount", None)
                    if configure_discount is not None:
                        action = "smart_discount"
                        await configure_discount(plan.get("smart_discount", "decline"))
                    title = await self._read_item_title()
                    self.store.record_item(run_id, task.item_id, "running", title=title, note=task.note)
                    mod_state = {"current": current, "action": action, "mutation_started": mutation_started}
                    try:
                        await self._run_modules(
                            task, run_id, list(ready), checks, plan, attempt, title,
                            baseline_paths, baseline_summaries, prepared, mod_state,
                        )
                    finally:
                        current = mod_state["current"]
                        action = mod_state["action"]
                        mutation_started = mod_state["mutation_started"]
                else:
                    while True:
                        prepared.clear()
                        mutation_started = False
                        current = None
                        action = "open"
                        await self.driver.open(task.item_id)
                        if not record.get("counted"):
                            self.store.record_item(run_id, task.item_id, "running", counted=True,
                                                   opened_at=self.clock().isoformat())
                            record["counted"] = True
                        action = "check_page"
                        await self.driver.check_page()
                        title = await self._read_item_title()
                        self.store.record_item(run_id, task.item_id, "running", title=title, note=task.note)
                        action = "preflight"
                        executable_materials, preflight_skipped = await self.driver.preflight_item(
                            task, {module: fresh[module] for module in ready}, plan,
                        )
                        for skipped_mod, skip_exc in preflight_skipped.items():
                            await self._result(task, skipped_mod, "skipped", run_id,
                                               reason=str(skip_exc), error_type=skip_exc.kind,
                                               action="read_current", attempt=attempt)
                        if not executable_materials:
                            return self._finish_item(task, run_id, "skipped", "本链接没有可处理的模块入口", attempt)
                        await self._safe_point(run_id)
                        current, action = None, "prepare_materials"
                        await self.driver.prepare_materials(task, executable_materials)
                        await self._safe_point(run_id)
                        configure_discount = getattr(self.driver, "prepare_smart_discount", None)
                        if configure_discount is not None:
                            action = "smart_discount"
                            await configure_discount(plan.get("smart_discount", "decline"))
                        active_modules = [module for module in ready if module in executable_materials]
                        mod_state = {"current": current, "action": action, "mutation_started": mutation_started}
                        try:
                            try:
                                await self._run_modules(
                                    task, run_id, active_modules, checks, plan, attempt, title,
                                    baseline_paths, baseline_summaries, prepared, mod_state,
                                )
                            finally:
                                current = mod_state["current"]
                                action = mod_state["action"]
                                mutation_started = mod_state["mutation_started"]
                            break
                        except MissingPreuploadedError as missing_exc:
                            if submitted or recovered_missing or not hasattr(self.driver, "recover_missing_materials"):
                                raise
                            recovered_missing = True
                            if recovery_budget is not None:
                                recovery_budget(False)
                            await self._close(run_id, task, interventions=close_interventions, submission_started=submitted)
                            for mod_name in executable_materials:
                                self._set(task, mod_name, "pending", run_id,
                                          reason="素材远端缺失，补传后重开编辑页", attempt=attempt)
                            await self._emit("material_recovery", run_id, item_id=task.item_id,
                                             module=missing_exc.module or current,
                                             action="recover_missing_materials",
                                             message=str(missing_exc), attempt=attempt)
                            current = missing_exc.module or current
                            action = "prepare_materials"
                            await self.driver.recover_missing_materials(
                                task, executable_materials, missing_exc.missing_names,
                            )
                            action = "material_recheck"
                            fresh = self.prechecker(task)
                            for mod_name in executable_materials:
                                if fresh[mod_name].status != "ready" or fresh[mod_name].fingerprint != checks[mod_name].fingerprint:
                                    raise DriverError("material_changed", "补传后素材发生变化或已不合格，请重新预检")
                current = None
                if not prepared:
                    return self._finish_item(task, run_id, "skipped", "本链接没有可处理的模块入口", attempt)
                await self._safe_point(run_id)
                # 后续模块可能影响前面的卡片；全部填完后再逐项检查一次。
                action = "verify"
                for current in prepared:
                    if not await MODULES[current].verify(self.driver, checks[current]):
                        raise DriverError("mismatch", "最终提交前核对不一致，已中止本链接")
                current = None
                verify_fields = getattr(self.driver, "verify_submission_fields", None)
                if verify_fields is not None:
                    action = "mandatory_fields"
                    await verify_fields()
                if plan["run_mode"] == "dry":
                    await self._capture_acceptance(task, run_id, checks, prepared, "dry_verify")
                    return self._finish_item(task, run_id, "dry", "演练核对通过，未提交", attempt)
                if plan["run_mode"] == "confirm":
                    action = "confirm"
                    decision = await self._confirm({"run_id": run_id, "item_id": task.item_id,
                        "smart_discount": plan.get("smart_discount", "decline"),
                        "modules": [{"module": m, "fingerprint": checks[m].fingerprint, "verified": True,
                                     "baseline_path": baseline_paths[m],
                                     "material_files": [path.name for path in checks[m].files],
                                     "material_count": len(checks[m].files),
                                     "current_summary": baseline_summaries[m]} for m in prepared]})
                    if decision == "skip":
                        return self._finish_item(task, run_id, "skipped", "用户跳过，未提交", attempt)
                await self._safe_point(run_id)
                custom_submit = "submit" in vars(self.driver)
                prepare_submit = getattr(self.driver, "prepare_submit", None)
                click_submit = getattr(self.driver, "click_submit", None)
                use_split_submit = (not custom_submit) and prepare_submit is not None and click_submit is not None
                while True:
                    observed = await self._settle_unexpected_save(task, run_id, checks, prepared, attempt)
                    if observed is not None:
                        submitted = True
                        return observed
                    action = "material_recheck"
                    fresh = self.prechecker(task)
                    for current in prepared:
                        if fresh[current].status != "ready" or fresh[current].fingerprint != checks[current].fingerprint:
                            raise DriverError("material_changed", "运行过程中素材发生变化，请重新预检")
                    action = "verify"
                    for current in prepared:
                        if not await MODULES[current].verify(self.driver, checks[current]):
                            raise DriverError("mismatch", "确认后提交前核对不一致，已中止本链接")
                    current = None
                    if verify_fields is not None:
                        action = "mandatory_fields"
                        await verify_fields()
                    if use_split_submit:
                        action = "prepare_submit"
                        await prepare_submit()
                    observed = await self._settle_unexpected_save(task, run_id, checks, prepared, attempt)
                    if observed is not None:
                        submitted = True
                        return observed
                    if not await self._safe_point(run_id):
                        break
                self._record_submission(task, run_id, checks, prepared)
                submitted = True  # 必须在进入 await click_submit/submit 前设定，不以返回成功为准。
                action = "submit"
                transaction = asyncio.create_task(
                    self._commit_and_readback(task, run_id, checks, prepared, attempt, use_split_submit=use_split_submit)
                )
                try:
                    return await asyncio.shield(transaction)
                except asyncio.CancelledError:
                    # 外层任务被取消也先完成提交后的确认和回读，再返回安全点。
                    self.stop()
                    return await transaction
            except (asyncio.CancelledError, Exception) as exc:
                exit_cause = exc
                if not submitted and task.item_id not in self._submitted_ids:
                    observed = await self._settle_unexpected_save(task, run_id, checks, prepared, attempt, cause=exc)
                    if observed is not None:
                        submitted = True
                        return observed
                if isinstance(exc, _Stopped):
                    return self._finish_item(task, run_id, "pending", "用户停止，本链接未提交", attempt)
                if isinstance(exc, asyncio.CancelledError):
                    raise
                error = exc if isinstance(exc, DriverError) else DriverError("timeout" if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) else "deterministic", str(exc))
                await self._driver_details(task, run_id, error)
                attention = error.kind in ATTENTION_KINDS or error.kind == "mandatory_fields"
                if error.kind in ("captcha", "slider"):
                    self._verification_count += 1
                if action == "prepare_materials":
                    targets = [error.module] if error.module in ready else list(ready)
                    current = error.module if error.module in ready else None
                elif action == "preflight":
                    targets = [error.module] if error.module in ready else []
                    current = error.module if error.module in ready else None
                else:
                    targets = [current] if current else []
                for module in targets:
                    module_status = ("pending" if error.kind in ATTENTION_KINDS and not submitted
                                     else "attention" if attention else "failed")
                    await self._result(task, module, module_status, run_id,
                                       reason=str(error), error_type=error.kind, action=action, attempt=attempt,
                                       screenshot_path=error.screenshot_path, platform_text=str(error))
                if attention:
                    sub_started = bool(submitted or task.item_id in self._submitted_ids)
                    await self._emit("attention", run_id, item_id=task.item_id, module=current, action=action,
                                     result="attention", message=str(error), error_type=error.kind,
                                     submission_started=sub_started)
                    return self._finish_item(task, run_id, "attention", str(error), attempt, action=action,
                                             error_type=error.kind, platform_text=str(error), screenshot_path=error.screenshot_path,
                                             stop_batch=error.kind in ATTENTION_KINDS,
                                             submission_started=sub_started)
                retry = error.kind in ("timeout", "transient") and not submitted and attempt < plan["retry"]["max_attempts"]
                if not retry:
                    item_failure = (error.kind in ("template_rejected", "material_changed")
                                    or (error.kind == "no_entry" and action == "read_current")
                                    or (error.kind in ("missing_item", "no_entry", "invalid_material") and not mutation_started)
                                    or (getattr(error, "item_failure", False)
                                        and error.kind not in ("timeout", "transient", "add_failed") and action != "verify"))
                    return self._finish_item(task, run_id, "failed", str(error), attempt, action=action,
                                             error_type=error.kind, platform_text=str(error), screenshot_path=error.screenshot_path,
                                             systemic_failure=not item_failure)
            finally:
                terminal_save = None
                try:
                    if not submitted and task.item_id not in self._submitted_ids:
                        terminal_save = await self._settle_unexpected_save(
                            task, run_id, checks, prepared, attempt, cause=exit_cause)
                        submitted = terminal_save is not None
                finally:
                    await self._close(run_id, task, interventions=None if submitted else close_interventions,
                                      submission_started=bool(submitted or task.item_id in self._submitted_ids))
                if terminal_save is not None:
                    return terminal_save
            backoffs = plan["retry"]["backoff_seconds"]
            try:
                await self._wait(backoffs[min(attempt - 1, len(backoffs) - 1)], run_id, "retry_backoff")
            except _Stopped:
                return self._finish_item(task, run_id, "pending", "重试前已停止，本链接未提交", attempt)

    async def _read_item_title(self):
        try:
            reader = getattr(self.driver, "read_title", None)
            value = await asyncio.wait_for(reader(), timeout=3) if reader is not None else ""
            return _baseline_data(value) if isinstance(value, str) else ""
        except Exception:
            return ""

    async def _run_modules(self, task, run_id, active_modules, checks, plan, attempt, title,
                           baseline_paths, baseline_summaries, prepared, state):
        for current in active_modules:
            state["current"] = current
            state["action"] = "read_current"
            await self._safe_point(run_id)
            await self._emit("module_start", run_id, item_id=task.item_id, module=current, action="read_current", attempt=attempt)
            mod = MODULES[current]
            try:
                existing = await mod.read_current(self.driver)
            except DriverError as exc:
                if exc.kind == "no_entry" and plan["no_entry"] == "skip_note":
                    await self._result(task, current, "skipped", run_id, reason=str(exc), error_type=exc.kind,
                                       action=state["action"], attempt=attempt)
                    continue
                raise
            if current in baseline_paths:
                baseline = Path(baseline_paths[current])
            else:
                baseline = save_baseline(self.run_dir, run_id, task.item_id, current,
                                         dict(existing, title=title), attempt=attempt)
                baseline_paths[current] = str(baseline)
                baseline_summaries[current] = json.loads(baseline.read_text(encoding="utf-8"))["data"]
            self._set(task, current, "pending", run_id, baseline_path=str(baseline), attempt=attempt)
            # 前面模块操作和读现状也可能耗时；每次删除紧前再确认当前模块素材。
            state["action"] = "material_recheck"
            check_module = getattr(self.prechecker, "check_module", None)
            latest = check_module(task, current) if check_module else self.prechecker(task)[current]
            if latest.status != "ready" or latest.fingerprint != checks[current].fingerprint:
                raise DriverError("material_changed", "删除前素材发生变化或已不合格，请重新预检：" + "；".join(latest.reasons))
            guard_delete = getattr(self.driver, "verify_delete_material", None)
            if guard_delete is not None:
                await guard_delete(current, latest)
            state["action"] = "delete"
            state["mutation_started"] = True
            await mod.delete(self.driver)
            state["action"] = "add"
            await mod.add(self.driver, checks[current])
            state["action"] = "verify"
            if not await mod.verify(self.driver, checks[current]):
                raise DriverError("mismatch", "提交前核对不一致，已中止本链接")
            prepared.append(current)
            await self._emit("module_result", run_id, item_id=task.item_id, module=current, action="verify", result="pending",
                             message="提交前核对通过，等待统一提交", attempt=attempt)
        state["current"] = None

    def _finish_item(self, task, run_id, status, reason, attempts, **fields):
        fields.setdefault("systemic_failure", False)
        self.store.record_item(run_id, task.item_id, status, reason=sanitize(reason), attempts=attempts,
                               finished_at=self.clock().isoformat(), **fields)
        return dict(item_id=task.item_id, status=status, reason=sanitize(reason), attempts=attempts,
                    stop_batch=fields.get("stop_batch", False), unprocessed=fields.get("unprocessed", False),
                    systemic_failure=fields["systemic_failure"], action=fields.get("action", ""),
                    error_type=fields.get("error_type", ""))

    def _record_submission(self, task, run_id, checks, prepared, *, already_possible=False):
        with self._submit_lock:
            if self._stopped.is_set() and not already_possible:
                raise _Stopped()
            if task.item_id in self._submitted_ids:
                raise DriverError("deterministic", "同一次运行已提交过此链接，禁止再次提交")
            self._submitted_ids.add(task.item_id)
            self.store.record_item(run_id, task.item_id, "running", submission_started=True,
                                   submission_resolved=False, expected_modules=[
                                       {"module": m, "fingerprint": checks[m].fingerprint} for m in prepared])

    async def _settle_unexpected_save(self, task, run_id, checks, prepared, attempt, *, cause=None):
        inspect = getattr(self.driver, "inspect_pending_submit", None)
        if inspect is None or getattr(self.driver, "pending", None) is None:
            return None
        state = await inspect()
        if state == "unclicked":
            return None
        user_stopped = self._stopped.is_set()
        self._record_submission(task, run_id, checks, prepared, already_possible=True)
        self.driver._submitted = True
        if state == "clicked" and getattr(cause, "kind", None) not in ATTENTION_KINDS:
            evidence = await self.driver.capture_pending_submit_issue("已观察到原监听记录的人工点击")
            await self._emit("manual_save_observed", run_id, item_id=task.item_id, action="submit",
                             result="running", message="已观察到人工点击，直接确认和回读",
                             screenshot_path=evidence)
            transaction = asyncio.create_task(
                self._commit_and_readback(task, run_id, checks, prepared, attempt, skip_click=True))
            try:
                outcome = await asyncio.shield(transaction)
            except asyncio.CancelledError:
                self.stop()
                outcome = await transaction
            outcome["user_stopped"] = user_stopped
            return outcome
        reason = "保存监听无法核对或当前页面需要人工介入，提交状态待人工确认"
        evidence = await self.driver.capture_pending_submit_issue(reason)
        for module in prepared:
            await self._result(task, module, "attention", run_id, reason=reason, attempt=attempt,
                               action="submit", error_type="attention", screenshot_path=evidence)
        await self._emit("attention", run_id, item_id=task.item_id, action="submit", result="attention",
                         message=reason, error_type="attention", submission_started=True)
        outcome = self._finish_item(task, run_id, "attention", reason, attempt, stop_batch=True,
                                    action="submit", error_type="attention", screenshot_path=evidence)
        outcome["user_stopped"] = user_stopped
        return outcome

    async def _commit_and_readback(self, task, run_id, checks, prepared, attempt, *,
                                   use_split_submit=False, skip_click=False):
        """不可暂停区：不检查 stop/pause，不调用补填，不重试提交。"""
        saved = "unknown"
        save_error = None
        try:
            if not skip_click:
                if use_split_submit:
                    await self.driver.click_submit()
                else:
                    await self.driver.submit()
            saved = await self.driver.confirm_saved()
        except Exception as exc:
            error = exc if isinstance(exc, DriverError) else DriverError("unknown", str(exc))
            if error.kind in ATTENTION_KINDS or error.kind == "mandatory_fields":
                if error.kind in ("captcha", "slider"):
                    self._verification_count += 1
                for module in prepared:
                    await self._result(task, module, "attention", run_id, reason=str(error), error_type=error.kind,
                                       action="submit", attempt=attempt, screenshot_path=error.screenshot_path, platform_text=str(error))
                await self._emit("attention", run_id, item_id=task.item_id, action="submit", result="attention",
                                 message=str(error), submission_started=True)
                return self._finish_item(task, run_id, "attention", str(error), attempt,
                                         submission_resolved=error.kind == "mandatory_fields",
                                         action="submit", error_type=error.kind,
                                         stop_batch=error.kind in ATTENTION_KINDS)
            if error.kind == "save_failed":
                saved = "failed"
                save_error = error
            else:
                await self._emit("save_unknown", run_id, item_id=task.item_id, action="submit", result="unknown", message=str(error))
        if saved == "failed":
            evidence = ({"screenshot_path": save_error.screenshot_path, "platform_text": str(save_error)}
                        if save_error is not None else {})
            for module in prepared:
                await self._result(task, module, "failed", run_id, reason="平台明确提示保存失败；本次不再提交", error_type="save_failed", action="confirm_saved", attempt=attempt, **evidence)
            return self._finish_item(task, run_id, "failed", "平台明确提示保存失败；本次不再提交", attempt, submission_resolved=True, systemic_failure=True, **evidence)
        # 即使平台提示成功，也重新打开，从已保存内容回读；旧提示没有完成效力。
        if not await self._close(run_id, task, submission_started=True):
            for module in prepared:
                await self._result(task, module, "attention", run_id, reason="提交后关闭编辑页失败，未继续访问页面", action="close", attempt=attempt)
            return self._finish_item(task, run_id, "attention", "提交后关闭编辑页失败，结果待人工核查", attempt, stop_batch=True)
        try:
            await self.driver.validate_materials(task, {module: checks[module] for module in prepared})
            await self.driver.open(task.item_id)
            await self.driver.check_page()
        except Exception as exc:
            error = exc if isinstance(exc, DriverError) else DriverError("unknown", str(exc))
            if error.kind in ("captcha", "slider"):
                self._verification_count += 1
            for module in prepared:
                await self._result(task, module, "attention", run_id, reason="提交后无法回读：" + str(error), error_type=error.kind, action="readback", attempt=attempt,
                                   platform_text=str(error), screenshot_path=error.screenshot_path)
            await self._emit("attention", run_id, item_id=task.item_id, action="readback", result="attention",
                             message=str(error), submission_started=True)
            return self._finish_item(task, run_id, "attention", "提交后无法回读：" + str(error), attempt, stop_batch=True, action="readback")
        any_attention = False
        for index, module in enumerate(prepared):
            try:
                if not await MODULES[module].readback(self.driver, checks[module]):
                    raise DriverError("mismatch", "提交后回读不一致，需要人工核查")
            except Exception as exc:
                error = exc if isinstance(exc, DriverError) else DriverError("unknown", str(exc))
                any_attention = True
                await self._driver_details(task, run_id, error)
                await self._result(task, module, "attention", run_id, reason=str(error), error_type=error.kind, action="readback", attempt=attempt,
                                   platform_text=str(error), screenshot_path=error.screenshot_path)
                if error.kind in ATTENTION_KINDS:
                    if error.kind in ("captcha", "slider"):
                        self._verification_count += 1
                    # 风控出现后不再访问任何模块；未回读者保持待人工。
                    for pending in prepared[index + 1:]:
                        await self._result(task, pending, "attention", run_id, reason="人工介入中断回读，结果未确认", error_type=error.kind, action="readback", attempt=attempt)
                    break
            else:
                await self._result(task, module, "done", run_id, reason="提交后回读核对一致", action="readback", attempt=attempt,
                                   fingerprint=checks[module].fingerprint)
        if any_attention:
            await self._emit("attention", run_id, item_id=task.item_id, action="readback", result="attention",
                             message="部分模块回读未通过，请人工核查", submission_started=True)
        else:
            await self._capture_acceptance(task, run_id, checks, prepared, "readback")
        return self._finish_item(task, run_id, "attention" if any_attention else "done",
                                 "部分模块回读未通过" if any_attention else "所有参与模块回读一致", attempt,
                                 submission_resolved=not any_attention, stop_batch=any_attention,
                                 action="readback")

    async def _artifact_warning(self, kind, run_id, item_id=None):
        # 不把原始异常文本或尺码值写入事件；记录器自身失败同样不能影响事务。
        try:
            await self._emit(kind, run_id, item_id=item_id, action="report",
                             message="验收附件生成不完整，业务核对结论保留")
        except Exception:
            pass

    async def _capture_acceptance(self, task, run_id, checks, modules, stage):
        try:
            hook = getattr(self.driver, "capture_acceptance_proof", None)
            if hook is None:
                return
            from toolbox.gui.data_layout import atomic_json, checked_path
            from toolbox.report.artifacts import image_bytes
            directory = proof_directory(run_directory(self.run_dir, run_id), task.item_id)
            # 有界等待，证据采样不重试、不新增编辑页。
            data = await asyncio.wait_for(hook(task.item_id, modules, directory, stage=stage), timeout=20)
            if not isinstance(data, dict):
                raise ValueError("验收摘要结构不合法")
            data = dict(data, item_id=task.item_id, stage=stage)
            atomic_json(directory / "after.json", _baseline_data(data))
            for module in ("images_34", "images_11", "long_image"):
                if module in modules and checks[module].files:
                    source = checks[module].files[0]
                    checked_path(task.material_dir, source)
                    with atomic_target(directory / "source.png") as temporary:
                        temporary.write_bytes(image_bytes(source, thumbnail=True))
                    break
            if data.get("warnings"):
                await self._artifact_warning("proof_capture_warning", run_id, task.item_id)
        except (Exception, asyncio.CancelledError):
            await self._artifact_warning("proof_capture_warning", run_id, task.item_id)

    def _notification_summary(self, items, shop, plan, elapsed, reason):
        counts = {status: sum(row["status"] == status for row in items)
                  for status in ("done", "dry", "skipped", "invalid", "failed", "attention")}
        return dict(counts, shop_name=shop, mode=plan["run_mode"], driver="fake" if self.driver.is_fake else "real", total=len(items),
                    skipped_invalid=counts["skipped"] + counts["invalid"], elapsed_seconds=elapsed, reason=reason)

    async def _notify(self, kind, summary, run_id):
        if isinstance(self.notifier, WebhookNotifier) and not self.notifier.enabled:
            return
        try:
            # urllib 是同步 API，不占用引擎事件循环，停止/界面仍可响应。
            error = await asyncio.to_thread(self.notifier.send, kind, summary)
        except Exception:
            error = "远程通知发送失败，批次状态保留"
        if error:
            try:
                await self._emit("notification_error", run_id, action="notification", message="远程通知发送失败，批次状态保留")
            except Exception:
                pass

    async def notify_selfcheck_failure(self, plan, shop_name):
        # 自检尚未创建 run_id；不向不存在的批次写事件，仅发固定摘要。
        await self._notify("stopped", self._notification_summary([], shop_name, plan, 0, "intervention"), None)
