"""Tk 无关的线程服务：唯一写连接、异步引擎与单独的 OCR 工作线程。"""
import asyncio
import copy
import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import uuid
import webbrowser
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from toolbox.compat import sanitize, setup_legacy_paths
from toolbox.core.lock import SingleInstanceLock, LockOccupied
from toolbox.core.paths import data_dir, default_lock_path
from toolbox.core.browser import BrowserSettings, BrowserSession
from toolbox.engine import Engine, FakeDriver, Fault
from toolbox.engine.plan import checked_plan, default_plan, load_plan, save_plan
from toolbox.engine.tasks import register_tasks
from toolbox.engine.selection import fake_run_ids, module_done, project_modules_for_mode, select_tasks
from toolbox.engine.driver import DriverError, ATTENTION_KINDS
from toolbox.engine.real_gate import guard_driver_plan, verified_modules
from toolbox.materials import import_tasks, scan_root
from toolbox.materials.naming import content_fingerprint
from toolbox.materials.precheck import find_root_entries, save_reviewed_chart
from toolbox.models import MODULE_ORDER, Task
from toolbox.report import export_report, report_data
from toolbox.report.artifacts import run_directory
from toolbox.state import StateStore
from toolbox.gui.fake import GuiFakeDriver
from toolbox.gui.data_layout import (prepare_data_layout, mode_data_path, relocated_legacy_path,
                                     relocated_real_legacy_path, atomic_json, checked_path,
                                     validated_material_root)
from toolbox.gui.data_layout import REAL_LEGACY_ASSETS, LEGACY_DIRECTORIES
from toolbox.gui.shop_profiles import ShopProfiles
from toolbox.core.notifier import WebhookNotifier, checked_notification, masked_webhook


class TaskMaterialUnavailable(ValueError):
    def __init__(self, task, reason):
        # The authenticated console already displays this registered task path.
        super().__init__("宝贝 {} 的素材目录不可用：{}（{}）".format(
            task.item_id, task.material_dir, sanitize(str(reason))))


class ToolboxService:
    """构造不阻塞界面；ready 完成后可打开同库的独立只读连接。

    submit 返回 detached Future，调用者取消 Future 不会取消已进入提交的运行。
    所有结果由 Future 传回；events 只用于引擎进度、确认请求及生命周期通知。
    close 返回 Future，必须等完成后才能销毁窗口或退出进程，不杀线程。
    """

    def __init__(self, data_path=None, *, driver_factory=GuiFakeDriver, engine_options=None,
                 ocr_parser=None, real_driver_factory=None, session_factory=BrowserSession,
                 registry_path=None, browser_opener=None):
        self.root_path = Path(data_path) if data_path is not None else data_dir()
        self.data_path = mode_data_path(self.root_path, "fake")
        self.db_path = self.data_path / "state.sqlite3"
        self.events = queue.Queue()
        self.ready = Future()
        self._closed_future = Future()
        self._driver_factory = driver_factory
        self._real_driver_factory = real_driver_factory
        self._session_factory = session_factory
        self._registry_path = registry_path
        self._browser_opener = browser_opener or webbrowser.open
        self._diagnostic_jobs = 0
        self._organizer = None
        self._organizer_jobs = 0
        self._organizer_write_jobs = 0
        self.driver_mode = "fake"
        self._session = None
        self._store = None
        self._engine = None
        self._selfcheck_confirmation = None
        self._mode_changing = False
        self._confirmed_shop = ""
        self.active_shop_id = "default"
        self._profiles = ShopProfiles(self.root_path)
        self._cleanup_error = ""
        self._engine_options = dict(engine_options or {})
        self._ocr_parser = ocr_parser
        self._running = threading.Event()
        self._closed = threading.Event()
        self._closing = threading.Event()
        self._loop = None
        self._run_task = None
        self._commands = set()
        self._review_jobs = set()
        self._confirmation = None
        self._precheck = None
        self._thread = threading.Thread(target=self._thread_main, name="toolbox-engine", daemon=False)
        self._thread.start()

    @property
    def is_running(self):
        return self._running.is_set()

    @property
    def is_closed(self):
        return self._closed.is_set()

    def submit(self, command, **kwargs):
        answer = Future()
        if self._closing.is_set() or self._closed.is_set():
            answer.set_exception(RuntimeError("程序正在安全退出，不能接受新操作"))
            return answer
        payload = copy.deepcopy(kwargs)

        def enqueue(_=None):
            try:
                self.ready.result()
                self._loop.call_soon_threadsafe(self._schedule, command, payload, answer)
            except Exception as exc:
                if not answer.done():
                    answer.set_exception(exc)

        self.ready.add_done_callback(enqueue)
        return answer

    def _schedule(self, command, kwargs, answer):
        if self._closing.is_set():
            if not answer.done():
                answer.set_exception(RuntimeError("程序正在安全退出，不能接受新操作"))
            return

        def accepted():
            if not answer.done():
                answer.set_result({"accepted": True})

        operation = (self._dispatch("start", kwargs, accepted=accepted) if command == "start_background"
                     else self._dispatch(command, kwargs))
        task = self._loop.create_task(operation)
        self._commands.add(task)

        def finished(done):
            self._commands.discard(done)
            try:
                result = done.result()
            except BaseException as exc:
                if not answer.done():
                    answer.set_exception(exc)
            else:
                if not answer.done():
                    answer.set_result(result)
        task.add_done_callback(finished)

    def close(self):
        if not self._closing.is_set():
            if self._closed_future.done() and not self._closed.is_set():
                self._closed_future = Future()
            self._closing.set()

            def enqueue(_):
                if self.ready.exception() is None:
                    self._loop.call_soon_threadsafe(self._shutdown_requested.set)
            self.ready.add_done_callback(enqueue)
        return self._closed_future

    def _thread_main(self):
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        error = None
        try:
            loop.run_until_complete(self._serve())
        except BaseException as exc:
            error = exc
            if not self.ready.done():
                self.ready.set_exception(exc)
        finally:
            loop.close()
            self._closed.set()
            self.events.put({"type": "closed", "error": sanitize(str(error)) if error else ""})
            if error:
                self._closed_future.set_exception(error)
            else:
                self._closed_future.set_result(None)

    async def _serve(self):
        with SingleInstanceLock(self._engine_options.get("lock_path") or default_lock_path()):
            prepare_data_layout(self.root_path)
            self._profiles.ensure_default()
            settings = self._read_settings()
            self.active_shop_id = settings["active_shop_id"]
            self._write_json(self.root_path / "settings.json", settings)
        self._ocr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="toolbox-ocr")
        self._shutdown_requested = asyncio.Event()
        try:
            self._activate_mode(self._read_settings()["driver"])
            self.ready.set_result(self._mode_info())
            self.events.put(dict(self._mode_info(), type="ready"))
            while True:
                await self._shutdown_requested.wait()
                self._stop_run()
                # 不取消任何运行；提交后保存确认、回读和报告必须正常收尾。
                while self._commands:
                    await asyncio.gather(*list(self._commands), return_exceptions=True)
                    await asyncio.sleep(0)
                try:
                    await self._close_session()
                except Exception as exc:
                    # Keep the live event loop and session ownership so closing can
                    # be retried; never exit while abandoning a browser or its tabs.
                    self._cleanup_error = sanitize(str(exc))
                    self.events.put({"type": "attention", "error_type": "close_failed",
                                     "message": self._cleanup_error, "driver": self.driver_mode})
                    failed = self._closed_future
                    self._shutdown_requested.clear()
                    self._closing.clear()
                    failed.set_exception(exc)
                    continue
                break
        finally:
            self._ocr_pool.shutdown(wait=True)
            try:
                await self._close_session()
            finally:
                try:
                    if self._organizer is not None:
                        await asyncio.to_thread(self._organizer.close)
                finally:
                    if self._store is not None:
                        self._store.close()

    def _mode_info(self):
        return {"driver": self.driver_mode, "db_path": str(self.db_path),
                "data_path": str(self.data_path), "root_path": str(self.root_path),
                "shop_name": self._confirmed_shop, "active_shop_id": self.active_shop_id,
                "shop": self._profiles.get(self.active_shop_id), "shops": self._profiles.list()}

    def _build_mode(self, mode, browser=None, shop_id=None, notification=None):
        settings_data = self._read_settings()
        profile = self._profiles.get(shop_id or self.active_shop_id)
        target = (self._profiles.directory(profile["shop_id"]) if mode == "real"
                  else mode_data_path(self.root_path, mode))
        for name in REAL_LEGACY_ASSETS:
            checked_path(self.root_path, target / name, directory=name in LEGACY_DIRECTORIES)
        target.mkdir(parents=True, exist_ok=True)
        from toolbox.organizer.catalog import load_catalog
        load_catalog(target)
        store = StateStore(target / "state.sqlite3")
        session = None
        try:
            if mode == "fake":
                driver = self._driver_factory()
                if not isinstance(driver, FakeDriver) or not driver.is_fake:
                    raise ValueError("模拟模式必须使用假驱动")
            else:
                from toolbox.drivers.real import RealDriver
                settings = BrowserSettings(**dict(browser or settings_data["browser"],
                                                  expected_shop_name=profile["bound_shop_name"] or None))
                session = self._session_factory(settings, status_callback=self._browser_status,
                                                data_root=target)
                driver = (self._real_driver_factory or RealDriver)(
                    session, output_dir=target / "uploads", status_callback=self._browser_status)
                if getattr(driver, "is_fake", True):
                    raise ValueError("真实模式必须使用真实驱动")
            options = dict(self._engine_options)
            options["registry_path"] = self._registry_path or options.get("registry_path")
            options.setdefault("notifier", WebhookNotifier(notification or settings_data["notification"]))
            engine = Engine(driver, store, event_callback=self.events.put,
                            confirm_callback=self._confirm, run_dir=target / "runs", **options)
        except BaseException:
            store.close()
            raise
        return target, store, engine, session

    def _activate_mode(self, mode, configuration=None):
        target, store, engine, session = configuration or self._build_mode(mode)
        if self._store is not None:
            self._store.close()
        self._store, self._engine = store, engine
        self._session = session
        self.driver_mode, self.data_path = mode, target
        self.db_path = target / "state.sqlite3"
        self._precheck = None
        self._confirmed_shop = ""
        self._retarget_organizer()

    async def _change_mode(self, mode, settings):
        if self._review_jobs:
            raise RuntimeError("尺码识别尚未结束，不能重建模式或浏览器配置")
        # Constructing BrowserSession/RealDriver is lazy. Validate the complete new
        # assembly before closing the active session or replacing persisted settings.
        configuration = self._build_mode(mode, settings["browser"], settings["active_shop_id"], settings["notification"])
        old_session = self._session
        try:
            if self._organizer is not None:
                from toolbox.organizer.catalog import sync_catalog_from_space
                sync_catalog_from_space(configuration[0])
            await self._close_session()
            self._write_json(self.root_path / "settings.json", settings)
        except BaseException:
            configuration[1].close()
            # A successfully closed old session can reconnect on the next explicit
            # run; a failed close retains its ownership for a later retry.
            self._session = old_session
            raise
        self.active_shop_id = settings["active_shop_id"]
        self._activate_mode(mode, configuration)

    async def _close_session(self):
        if self._session is not None:
            # BrowserSession owns only its pages; CDP disconnect never closes user tabs.
            await self._session.close()
            self._session = None

    def _browser_status(self, message):
        self.events.put({"type": "browser_status", "message": sanitize(str(message)),
                         "driver": self.driver_mode})

    def _cancel_selfcheck(self):
        pending = self._selfcheck_confirmation
        if pending is not None and not pending[1].done():
            pending[1].set_result(False)

    def _stop_run(self):
        self._engine.stop()
        self._cancel_selfcheck()
        pending = self._confirmation
        if pending is not None and not pending[1].done():
            pending[1].set_result("skip")

    def _capabilities(self):
        from toolbox.drivers.real import RealDriver
        from toolbox.gui.mode_policy import module_states
        implementation = (self._engine.driver if self.driver_mode == "real" else
                          (self._real_driver_factory or RealDriver))
        error = ""
        try:
            registered = verified_modules(self._engine.registry_path)
        except ValueError as exc:
            registered, error = frozenset(), str(exc)
        return {"modules": module_states(getattr(implementation, "implemented_modules", ()), registered),
                "registry_error": error}

    def _validate_mode_plan(self, plan):
        from toolbox.gui.mode_policy import validate_mode_plan
        capabilities = self._capabilities()
        return validate_mode_plan(plan, self.driver_mode, capabilities["modules"],
                                  capabilities["registry_error"])

    def _idle(self, *, allow_organizer_writes=False, expire_organizer_uploads=True):
        if self._cleanup_error:
            raise RuntimeError("浏览器尚未安全关闭，请再次关闭程序：" + self._cleanup_error)
        if self.is_running or self._mode_changing or self._diagnostic_jobs or self._organizer_jobs:
            raise RuntimeError("正在运行，请等待批次结束后再修改任务、方案数据或审核结果")
        if not allow_organizer_writes:
            if self._organizer_write_jobs:
                raise RuntimeError("素材整理台正在写入素材，请稍候再操作")
            if self._organizer is not None and self._organizer.has_rollback_conflicts():
                raise RuntimeError("素材整理台存在回滚冲突待人工核对，请先在整理台确认解除")
            if self._organizer is not None and self._organizer.has_active_uploads(expire=expire_organizer_uploads):
                raise RuntimeError("素材整理台正在分批导入图片，请等待完成或取消")

    def _organizer_space_name(self):
        return ("模拟空间" if self.driver_mode == "fake" else
                self._profiles.get(self.active_shop_id)["display_name"])

    def _organizer_write_guard(self):
        if self._closing.is_set() or self.is_closed:
            return "程序正在安全退出，禁止整理写入"
        try:
            self._idle(allow_organizer_writes=True)
        except RuntimeError as exc:
            return str(exc)
        if self._review_jobs:
            return "尺码识别尚未结束，请等待后整理"
        return None

    def _configure_organizer(self, root, *, cleanup):
        from toolbox.organizer.server import OrganizerServer

        space_name = self._organizer_space_name()
        if self._organizer is None:
            self._organizer = OrganizerServer(
                root, self.data_path, space_name=space_name, write_guard=self._organizer_write_guard,
                on_mutated=self._organizer_mutated, sync_tasks=self._organizer_sync_tasks,
                request_handler=self._organizer_http_request, ocr_parser=self._ocr_parser,
                listen=False, cleanup=cleanup)
        else:
            self._organizer.configure(root, self.data_path, space_name, cleanup=cleanup)
        return self._organizer

    def _retarget_organizer(self):
        organizer = self._organizer
        if organizer is None:
            return
        try:
            root = validated_material_root(organizer.workspace.root)
        except (OSError, ValueError):
            # Keep a removed or unsafe directory out of the new shop space.
            self._organizer = None
            organizer.close()
        else:
            organizer.configure(root, self.data_path, self._organizer_space_name())

    def _organizer_mutated(self):
        self._precheck = None
        self.events.put({"type": "organizer_mutated", "driver": self.driver_mode})

    def _organizer_sync_tasks(self, *, only_ready=False):
        self._idle()
        if self._organizer is None:
            raise ValueError("请先打开素材整理台")
        scan = self._organizer.workspace.scan_bound_tasks(only_ready=only_ready)
        # 调用者持有机器锁；数据库始终在唯一引擎线程访问。图像解码校验交由桌面后台扫描，不阻塞服务线程。
        result = {"imported": register_tasks(self._store, scan.tasks), "errors": scan.errors,
                  "unrecognized": scan.unrecognized, "pending_reviews_deferred": True}
        self._precheck = None
        self.events.put({
            "type": "organizer_synced",
            "imported": result["imported"],
            "pending_reviews_deferred": True,
            "driver": self.driver_mode,
            "space_key": [self.driver_mode, self.active_shop_id, str(self.data_path)],
        })
        return result

    def _organizer_http_request(self, action, data, readonly):
        timeout = 3600 if action == "sync_live_skus" else 300
        return self.submit("organizer_request", action=action, data=data, readonly=readonly).result(timeout=timeout)

    async def _sync_live_skus(self, data):
        from datetime import datetime, timezone
        from toolbox.organizer.catalog import load_catalog, update_catalog

        organizer = self._organizer
        target_space = self.data_path
        folder_name = data.get("folder_name")

        def prepare():
            with organizer._lock:
                entries = load_catalog(target_space)
                if folder_name is not None:
                    row = organizer.workspace.inspect_item(folder_name, entries)
                    if not row.get("bound") or not row.get("item_id"):
                        raise ValueError("请先为该款绑定宝贝 ID，再从后台读取 SKU")
                    return "single", [(row["folder_name"], row["item_id"])], 1, 0
                force = data.get("force") is True
                rows = organizer.workspace.list_items(entries)
                bound = [r for r in rows if not r.get("error") and r.get("bound") and r.get("item_id")]
                if not bound:
                    raise ValueError("当前目录还没有已绑宝贝 ID 的商品，请先绑定 ID 后再同步后台 SKU")
                items = [
                    (r["folder_name"], r["item_id"])
                    for r in bound
                    if force or not r.get("modules", {}).get("sku_images", {}).get("colors")
                ]
                return "batch", items, len(bound), len(bound) - len(items)

        mode, todo, total_bound, skipped_count = await asyncio.to_thread(prepare)
        if not todo:
            return {
                "mode": mode,
                "shop_name": self._confirmed_shop,
                "synced_count": 0,
                "skipped_count": skipped_count,
                "total_bound": total_bound,
                "synced": [],
                "warnings": [],
                "stopped_error": "",
                "already_complete": True,
            }

        self._engine.reset_controls()
        driver = self._engine.driver
        profile = self._profiles.get(self.active_shop_id)
        bound_shop = profile["bound_shop_name"]
        verified_shop = self._confirmed_shop or bound_shop or ""
        self._session.settings = replace(self._session.settings, expected_shop_name=verified_shop or None)
        self._session.recheck_login()

        synced, warnings, stopped_error, catalog_changed = [], [], "", False
        try:
            for index, (item_folder, item_id) in enumerate(todo):
                if self._closing.is_set() or self._engine._stopped.is_set():
                    stopped_error = "已收到停止指令，中止后续后台读取"
                    break
                if index > 0:
                    wait_seconds = self._engine.random_uniform(2.5, 4.5)
                    self._browser_status("等待 {:.1f} 秒后继续只读读取下一款（{}/{}）".format(
                        wait_seconds, index + 1, len(todo)))
                    await self._engine.sleep(wait_seconds)
                    if self._closing.is_set() or self._engine._stopped.is_set():
                        stopped_error = "已收到停止指令，中止后续后台读取"
                        break
                self._browser_status("正在只读读取后台 SKU（{}/{}）：{}".format(index + 1, len(todo), item_id))
                title, colors, shop, no_sku_entry_note, failure = "", [], "", "", None
                try:
                    await driver.open(item_id)
                    await driver.check_page(readonly=True)
                    shop = str(getattr(driver, "shop_name", "") or "").strip()
                    if not shop:
                        raise DriverError("account_mismatch", "未读取到店铺名，请确认千牛后台已登录后重试")
                    if bound_shop and bound_shop != shop:
                        raise DriverError("account_mismatch", "当前空间绑定店铺：{}；实际登录店铺：{}".format(
                            bound_shop, shop))
                    try:
                        self._profiles.check_binding(self.active_shop_id, shop)
                    except ValueError as exc:
                        raise DriverError("account_mismatch", str(exc)) from None
                    if verified_shop and verified_shop != shop:
                        raise DriverError("account_mismatch", "读取期间登录店铺发生变化，立即停止")
                    verified_shop = shop
                    self._session.settings = replace(self._session.settings, expected_shop_name=shop)
                    if hasattr(driver, "read_title"):
                        title = str(await driver.read_title() or "").strip()
                    try:
                        snapshot = await driver.read_current("sku_images")
                        raw_colors = snapshot.get("colors", []) if isinstance(snapshot, dict) else []
                        seen_colors = set()
                        for raw_color in raw_colors:
                            if isinstance(raw_color, str):
                                name = raw_color.strip()
                                if name and name not in seen_colors:
                                    seen_colors.add(name)
                                    colors.append(name)
                    except DriverError as exc:
                        if getattr(exc, "kind", "") != "no_entry":
                            raise
                        no_sku_entry_note = "{}：{}".format(item_id, sanitize(str(exc)))
                    await driver.check_page(readonly=True)
                except Exception as exc:
                    failure = exc
                finally:
                    try:
                        await driver.close()
                    except Exception as exc:
                        if failure is None:
                            failure = exc
                        else:
                            failure = DriverError(
                                getattr(failure, "kind", "close_failed"),
                                "{}；关闭标签页也失败：{}".format(failure, exc),
                                getattr(failure, "screenshot_path", ""),
                            )
                if failure is not None:
                    err_msg = "{}：{}".format(item_id, sanitize(str(failure)))
                    if not synced and not warnings:
                        raise ValueError(err_msg)
                    stopped_error = err_msg
                    break
                if colors or title:
                    def persist():
                        with organizer._lock:
                            update_catalog(target_space, [{
                                "item_id": item_id,
                                "title": title,
                                "colors": colors,
                                "updated_at": datetime.now(timezone.utc).isoformat(),
                            }])
                            if colors:
                                organizer.workspace.clear_sku_targets_override(item_folder)
                    await asyncio.to_thread(persist)
                    catalog_changed = True
                if no_sku_entry_note:
                    warnings.append(no_sku_entry_note)
                else:
                    if not colors:
                        warnings.append("{}：编辑页未返回任何 SKU 颜色".format(item_id))
                    synced.append({"folder_name": item_folder, "item_id": item_id, "title": title, "colors": colors})
        finally:
            if catalog_changed:
                self._organizer_mutated()

        self._browser_status("后台只读 SKU 同步结束：成功 {} 款，跳过 {} 款".format(len(synced), skipped_count))
        return {
            "mode": mode,
            "shop_name": verified_shop,
            "synced_count": len(synced),
            "skipped_count": skipped_count,
            "total_bound": total_bound,
            "synced": synced,
            "warnings": warnings,
            "stopped_error": stopped_error,
            "already_complete": False,
        }

    def _task(self, item_id):
        task = self._store.get_task(item_id)
        if task is None:
            raise ValueError("未登记宝贝ID：" + str(item_id))
        return task

    async def _confirm(self, evidence):
        evidence = copy.deepcopy(evidence)
        if self.driver_mode == "real":
            # Only a material directory crosses the transient confirmation channel.
            # Raw chart cells are read by the GUI and never enter event logs.
            for module in evidence.get("modules", []):
                current = module.get("current_summary")
                if isinstance(current, dict) and module.get("module") == "size_chart":
                    module["current_summary"] = self._current_summary("size_chart", current)
            evidence.update(driver="real", shop_name=self._confirmed_shop,
                            material_dir=str(self._task(evidence["item_id"]).material_dir))
        request_id = uuid.uuid4().hex
        future = self._loop.create_future()
        self._confirmation = (request_id, future)
        self.events.put({"type": "confirmation", "request_id": request_id,
                         "evidence": copy.deepcopy(evidence)})
        try:
            return await future
        finally:
            if self._confirmation and self._confirmation[0] == request_id:
                self._confirmation = None
            self.events.put({"type": "confirmation_closed", "request_id": request_id})

    def _space_key(self):
        return [self.driver_mode, self.active_shop_id, str(self.data_path)]

    async def _dispatch(self, command, args, *, accepted=None):
        # 已排队但尚未执行的 start 也不能在关闭请求后清除停止标记。
        if self._closing.is_set():
            raise RuntimeError("程序正在安全退出，已排队操作不再开始")
        expected_space = args.get("_expected_space")
        if expected_space is not None and expected_space != self._space_key():
            if command in ("mount_organizer_readonly", "organizer_request"):
                from toolbox.organizer.server import OrganizerConflict
                raise OrganizerConflict("店铺空间或素材目录已切换，请刷新后操作")
            raise ValueError("活动店铺空间已切换，请刷新主控台")
        if command == "studio_handoff":
            self._idle()
            if self._review_jobs:
                raise RuntimeError("请等待尺码识别完成")
            return self._mode_info()
        if command == "console_context":
            return {"mode_info": self._mode_info(), "space_key": self._space_key(),
                    "capabilities": await self._dispatch("capabilities", {}),
                    "settings": await self._dispatch("settings_get", {}),
                    "plans": await self._dispatch("plan_list", {}),
                    "precheck_token": self._precheck["token"] if self._precheck else None}
        if command in ("pause", "resume", "stop"):
            if command == "stop":
                self._stop_run()
            else:
                getattr(self._engine, command)()
            return {"action": command}
        if command == "selfcheck_confirm":
            pending = self._selfcheck_confirmation
            if not pending or pending[0] != args.get("request_id") or pending[1].done():
                raise ValueError("这次自检确认已结束，请重新预检并运行")
            if not isinstance(args.get("confirmed"), bool):
                raise ValueError("请明确确认或取消本次自检")
            pending[1].set_result(args["confirmed"])
            return {"confirmed": args["confirmed"]}
        if command == "confirm":
            decision = args.get("decision")
            if decision not in ("submit", "skip"):
                raise ValueError("请选择提交或跳过")
            pending = self._confirmation
            if not pending or pending[0] != args.get("request_id") or pending[1].done():
                raise ValueError("这次确认已结束，请使用当前链接的确认窗口")
            pending[1].set_result(decision)
            return {"decision": decision}
        if command == "note":
            self._task(args["item_id"])
            if "source_run_id" in args:
                self._idle()
                source = args["source_run_id"]
                target = self._store.resolve_target(args["item_id"]) or {}
                if not source or source != target.get("run_id"):
                    raise ValueError("核查来源批次已变化，请刷新待人工列表")
            text = args.get("text", "")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("备注不能为空")
            return self._store.add_note(args["item_id"], text.strip(), args.get("module"), args.get("source_run_id"))
        if command == "settings_get":
            return self._settings_view(self._read_settings())
        if command == "env_check":
            from toolbox.core.env_check import collect_env_checks, format_env_report
            report = await asyncio.to_thread(collect_env_checks, self.root_path)
            return dict(report, text=format_env_report(report))
        if command == "shops_list":
            return self._mode_info()
        if command == "pending_reviews":
            tasks = list(self._store.list_tasks())
            prechecker = self._engine.prechecker
            space_key = [self.driver_mode, self.active_shop_id, str(self.data_path)]

            def scan_pending():
                pending_ids = []
                for task in tasks:
                    if task.material_dir.is_dir() and any(
                            p.is_file() for p in find_root_entries(task.material_dir, ("尺码表.png", "尺码表.jpg"))):
                        if prechecker.check_module(task, "size_chart").status != "ready":
                            pending_ids.append(task.item_id)
                return pending_ids

            pending_ids = await asyncio.to_thread(scan_pending)
            return {"item_ids": pending_ids, "space_key": space_key}
        if command == "mount_organizer_readonly":
            root = validated_material_root(self._read_settings()["material_root"])
            organizer = self._organizer
            if organizer is None or organizer.workspace.root != root or organizer.space_path != self.data_path:
                organizer = self._configure_organizer(root, cleanup=False)
            return organizer, organizer.scope, self._space_key()
        if command == "open_organizer":
            from toolbox.organizer.server import OrganizerServer
            from toolbox.organizer.catalog import sync_catalog_from_space

            open_browser = args.get("open_browser", True)
            focus = OrganizerServer._normalize_focus(
                folder=args.get("folder"), item_id=args.get("item_id"), module=args.get("module")
            ) or {}
            # 自动归位和过期暂存清理都可能写入同级款，只在打开整个根目录时执行。
            whole_root = not (focus.get("folder") or focus.get("item_id"))
            self._idle(expire_organizer_uploads=whole_root)
            if self._review_jobs:
                raise RuntimeError("尺码识别尚未结束，不能切换素材目录")
            configured = self._read_settings()["material_root"]
            root = args.get("root")
            if root is not None:
                root = validated_material_root(root)
            focused_parent = False
            task = self._store.get_task(focus["item_id"]) if focus.get("item_id") else None
            if task is None and focus.get("item_id") and (not open_browser or root is None):
                raise ValueError("未登记宝贝ID：" + focus["item_id"])
            if task is not None:
                try:
                    material = validated_material_root(task.material_dir)
                except (ValueError, OSError) as exc:
                    raise TaskMaterialUnavailable(task, exc) from None
                try:
                    candidate = validated_material_root(configured)
                except (ValueError, OSError):
                    candidate = None
                root = material.parent
                focused_parent = candidate != root
                focus["folder"] = material.name
            target_root = validated_material_root(configured if root is None else root)
            with SingleInstanceLock(self._engine.lock_path):
                sync_catalog_from_space(self.data_path)
                organizer = self._configure_organizer(target_root, cleanup=whole_root)
                workspace = organizer.workspace
                self._organizer_mutated()
                if (whole_root and self._organizer_write_guard() is None
                        and not organizer.has_active_uploads()
                        and not organizer.has_rollback_conflicts()):
                    with workspace.fast_mode(True):
                        workspace.batch_auto_organize()
                self._save_settings({"material_root": str(workspace.root)})
                if open_browser:
                    organizer.set_initial_focus(**focus)
                    organizer.start_http()
                    open_url = organizer.bootstrap_url_for(**focus)
            if open_browser:
                self._organizer_jobs += 1
                try:
                    await asyncio.to_thread(self._browser_opener, open_url)
                except Exception as exc:
                    raise RuntimeError(sanitize(str(exc)).replace(organizer.token, "***")) from None
                finally:
                    self._organizer_jobs -= 1
                return {"url": organizer.base_url, "root": str(workspace.root), "port": organizer.port}
            return {"root": str(workspace.root), "focus": focus, "focused_parent": focused_parent}
        if command == "import_upload":
            self._idle()
            filename = args["filename"]
            suffix = Path(filename).suffix.lower()
            if suffix not in (".csv", ".xlsx"):
                raise ValueError("只支持 .csv 或 .xlsx 任务表")
            upload_root = checked_path(self.data_path, self.data_path / "_tmp_uploads", directory=True)
            upload_root.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=upload_root) as temporary:
                path = Path(temporary) / ("tasks" + suffix)
                path.write_bytes(args["content"])
                # 上传文件的相对素材路径按当前素材根目录解析。
                return await self._dispatch("import", {"path": path, "upload": True})
        if command == "catalog_import_upload":
            self._idle()
            from toolbox.organizer.catalog import import_catalog_bytes, update_catalog
            with SingleInstanceLock(self._engine.lock_path):
                imported = import_catalog_bytes(args["filename"], args["content"])
                update_catalog(self.data_path, imported["entries"])
            return {"imported": len(imported["entries"]), "warnings": imported["warnings"]}
        if command == "catalog_import":
            self._idle()
            from toolbox.organizer.catalog import import_catalog_table, update_catalog
            with SingleInstanceLock(self._engine.lock_path):
                imported = import_catalog_table(args["path"])
                update_catalog(self.data_path, imported["entries"])
            return {"imported": len(imported["entries"]), "warnings": imported["warnings"]}
        if command == "organizer_sync_tasks":
            self._idle()
            with SingleInstanceLock(self._engine.lock_path):
                return self._organizer_sync_tasks(only_ready=args.get("only_ready", False))
        if command == "organizer_request":
            from toolbox.organizer.server import ACTION_ALIASES, OrganizerConflict, WRITE_ACTIONS
            if self._organizer is None:
                raise ValueError("整理台未启动")
            action, data = ACTION_ALIASES.get(args["action"], args["action"]), args["data"]
            if action in WRITE_ACTIONS:
                reason = self._organizer_write_guard()
                if reason:
                    raise OrganizerConflict(reason)
                if data.get("scope") != self._organizer.scope:
                    raise OrganizerConflict("店铺空间或素材目录已切换，请刷新后操作")
                organizer = self._organizer
                def write():
                    try:
                        with SingleInstanceLock(self._engine.lock_path):
                            return organizer.perform(action, data, args.get("readonly", False))
                    except LockOccupied as exc:
                        raise OrganizerConflict(str(exc)) from None
                if action == "sync_live_skus":
                    if args.get("readonly", False):
                        raise ValueError("写操作必须使用 POST")
                    if "op_id" in data and (not isinstance(data["op_id"], str) or not data["op_id"].strip()):
                        raise ValueError("op_id 必须是非空字符串")
                    try:
                        self._idle()
                    except RuntimeError as exc:
                        raise OrganizerConflict(str(exc)) from None
                    if organizer.has_active_uploads() or organizer.has_rollback_conflicts():
                        raise OrganizerConflict("存在分批导入或回滚冲突，请等待完成或确认解除")
                    if self.driver_mode != "real":
                        raise ValueError("当前为模拟空间，请先在桌面工具箱切换到「真实模式」并选择对应店铺空间后再读取后台 SKU")
                    self._organizer_jobs += 1
                    try:
                        with SingleInstanceLock(self._engine.lock_path):
                            return await self._sync_live_skus(data)
                    except LockOccupied as exc:
                        raise OrganizerConflict(str(exc)) from None
                    finally:
                        self._organizer_jobs -= 1
                if action == "sync_tasks":
                    try:
                        self._idle()
                    except RuntimeError as exc:
                        raise OrganizerConflict(str(exc)) from None
                    return write()  # SQLite 只在服务线程访问。
                self._organizer_write_jobs += 1
                try:
                    return await asyncio.to_thread(write)
                finally:
                    self._organizer_write_jobs -= 1
            if action in ("candidates", "chart_ocr"):
                try:
                    self._idle()
                except RuntimeError as exc:
                    raise OrganizerConflict(str(exc)) from None
                job = self._loop.run_in_executor(self._ocr_pool, self._organizer.perform,
                                                  action, data, args.get("readonly", False))
                self._review_jobs.add(job)
                try:
                    return await job
                finally:
                    self._review_jobs.discard(job)
            return await asyncio.to_thread(self._organizer.perform, action, data, args.get("readonly", False),
                                           read_effects=not args.get("studio_readonly", False))
        if command in ("shop_create", "shop_rename", "shop_switch"):
            self._idle()
            if self.driver_mode != "real":
                raise ValueError("请先进入真实模式再管理店铺空间")
            if self._review_jobs:
                raise RuntimeError("尺码识别尚未结束，不能修改店铺")
            self._mode_changing = True
            try:
                if command == "shop_switch":
                    shop_id = args.get("shop_id")
                    self._profiles.get(shop_id)
                    if shop_id != self.active_shop_id:
                        settings = self._read_settings()
                        settings["active_shop_id"] = shop_id
                        with SingleInstanceLock(self._engine.lock_path):
                            await self._change_mode("real", settings)
                else:
                    with SingleInstanceLock(self._engine.lock_path):
                        if command == "shop_create":
                            self._profiles.create(args.get("display_name"), args.get("shop_id"))
                        else:
                            self._profiles.rename(args.get("shop_id"), args.get("display_name"))
                    if command == "shop_rename":
                        self._retarget_organizer()
                result = self._mode_info()
                self.events.put(dict(result, type="shops_changed"))
                return result
            finally:
                self._mode_changing = False
        if command == "capabilities":
            return self._capabilities()
        if command == "mode_switch":
            self._idle()
            if self._review_jobs:
                raise RuntimeError("尺码识别尚未结束，不能切换模式")
            target = args.get("driver")
            mode_data_path(self.root_path, target)
            if target == self.driver_mode:
                return self._mode_info()
            if target == "real" and args.get("confirmed") is not True:
                raise ValueError("切换真实模式须确认：会打开浏览器、操作千牛后台、修改店铺里的链接")
            self._mode_changing = True
            try:
                settings = self._settings_candidate({"driver": target}, mode=target)
                with SingleInstanceLock(self._engine.lock_path):
                    await self._change_mode(target, settings)
                result = self._mode_info()
                self.events.put(dict(result, type="mode_changed"))
                return result
            finally:
                self._mode_changing = False
        if command == "open_path":
            path = Path(args["path"]).expanduser().absolute()
            if self.driver_mode == "fake":
                path = Path(relocated_legacy_path(self.root_path, path))
            elif self.active_shop_id == "default":
                path = Path(relocated_real_legacy_path(self.root_path, path))
            checked_path(self.data_path, path, directory=path.is_dir())
            try:
                path.relative_to(self.root_path.resolve())
            except ValueError:
                raise ValueError("只允许打开数据目录内的文件夹或 Excel 报告")
            if not path.exists() or not (path.is_dir() or (path.is_file() and path.suffix.lower() == ".xlsx")):
                raise ValueError("只能打开现有文件夹或 Excel 报告")
            if os.name == "nt":
                os.startfile(str(path))
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
            return {"path": str(path)}
        if command == "open_visual_report":
            run_id = args.get("run_id")
            item_id = args.get("item_id")
            if item_id is not None and (not isinstance(item_id, str) or not re.fullmatch(r"[0-9]+", item_id)):
                raise ValueError("宝贝编号不合法")
            if not run_id and not args.get("path"):
                runs = self._store.list_runs()
                if not runs:
                    raise ValueError("还没有可视化验收画报")
                run_id = runs[-1]["run_id"]
            path = (Path(args["path"]).expanduser().absolute() if args.get("path") else
                    run_directory(self.data_path / "runs", run_id) / "visual_report.html")
            path = checked_path(self.data_path / "runs", path)
            if path.suffix.lower() != ".html" or not path.is_file():
                raise ValueError("只能打开当前空间 runs 内的 HTML 画报")
            if item_id:
                html_text = await asyncio.to_thread(path.read_text, encoding="utf-8", errors="ignore")
                anchored = ('id="item-{}"'.format(item_id) in html_text)
                uri = path.as_uri() + ("#item-" + item_id if anchored else "")
                await asyncio.to_thread(self._browser_opener, uri)
                return {"path": str(path), "anchored": anchored, "item_id": item_id}
            await asyncio.to_thread(self._browser_opener, path.as_uri())
            return {"path": str(path)}
        if command == "export_diagnostics":
            self._idle()
            # 固定当前空间，后台自己打开只读 SQLite 连接；绝不跨线程共享连接。
            target_space, database = self.data_path, self.db_path
            self._diagnostic_jobs += 1
            def export():
                from toolbox.report.diagnostics import export_diagnostic_bundle
                with StateStore(database, readonly=True) as store:
                    return export_diagnostic_bundle(store, target_space, args["path"],
                        run_id=args.get("run_id"), max_recent_events=args.get("max_recent_events", 500))
            try:
                path = await asyncio.to_thread(export)
                return {"path": str(path)}
            finally:
                self._diagnostic_jobs -= 1
        if command == "settings_save":
            if self._mode_changing:
                raise RuntimeError("正在切换模式，请稍候")
            updates = args["settings"]
            if args.get("studio") is True and isinstance(updates, dict) and updates.get("material_root", "") != "":
                updates = dict(updates, material_root=str(validated_material_root(updates["material_root"])))
            settings = self._settings_candidate(updates)
            root_changed = (args.get("studio") is True and
                            settings["material_root"] != self._read_settings()["material_root"])
            if root_changed:
                self._idle()
            if "browser" in args["settings"]:
                if settings["browser"] != self._read_settings()["browser"]:
                    self._idle()
                    self._mode_changing = True
                    try:
                        with SingleInstanceLock(self._engine.lock_path):
                            await self._change_mode(self.driver_mode, settings)
                        self.events.put({"type": "shop_confirmed", "shop_name": "", "driver": self.driver_mode})
                        return self._settings_view(settings)
                    finally:
                        self._mode_changing = False
            saved = self._save_settings(updates)
            if root_changed:
                self._precheck = None
                self.events.put({"type": "organizer_mutated", "driver": self.driver_mode})
            if not self.is_running:
                self._engine.notifier = WebhookNotifier(saved["notification"])
            return self._settings_view(saved)
        if command == "plan_list":
            return sorted(path.stem for path in (self.root_path / "plans").glob("*.json"))
        if command == "plan_load":
            return load_plan(self._plan_path(args["name"]))
        if command == "plan_save":
            plan = checked_plan(args["plan"])
            return str(save_plan(self._plan_path(args.get("name") or plan["name"]), plan))
        if command == "export":
            self._idle()
            run_id = args.get("run_id")
            if not run_id:
                runs = self._store.list_runs()
                if not runs:
                    raise ValueError("还没有运行记录可以导出")
                run_id = runs[-1]["run_id"]
            path = args.get("path")
            if args.get("studio") is True:
                directory = run_directory(self.data_path / "runs", run_id)
                if not path:
                    path = checked_path(directory, directory / "report.xlsx")
            path = Path(path or self.data_path / "reports" / (run_id + ".xlsx"))
            path.parent.mkdir(parents=True, exist_ok=True)
            export_report(self._store, run_id, path)
            return {"path": str(path), "run_id": run_id,
                    "summary": report_data(self._store, run_id)["item_counts"]}
        self._idle()
        if command in ("scan", "import", "add", "delete"):
            with SingleInstanceLock(self._engine.lock_path):
                if command == "delete":
                    result = {"removed": self._store.remove_tasks(args["item_ids"])}
                elif command == "add":
                    task = Task(args["item_id"], args["material_dir"], args.get("note", ""))
                    result = {"imported": register_tasks(self._store, [task]), "errors": [], "unrecognized": []}
                else:
                    if command == "scan":
                        root = validated_material_root(args["root"])
                        scan = scan_root(root)
                    elif args.get("upload") is True:
                        root = self._read_settings()["material_root"]
                        scan = import_tasks(args["path"], relative_to=Path(root) if root else None)
                    else:
                        scan = import_tasks(args["path"])
                    result = {"imported": register_tasks(self._store, scan.tasks),
                              "errors": scan.errors, "unrecognized": scan.unrecognized}
            self._precheck = None
            if command == "scan":
                self._save_settings({"material_root": str(root)})
            return result
        if command in ("resolve", "reset"):
            if command == "resolve":
                source_run_id = args.get("source_run_id")
                if not isinstance(source_run_id, str) or not source_run_id.strip():
                    raise ValueError("桌面人工登记必须指定有效的核查批次编号（source_run_id）")
                result = self._engine.resolve(
                    args["item_id"], args["outcome"], args["reason"],
                    expected_run_id=source_run_id.strip(),
                )
            else:
                result = self._engine.reset(args["item_id"], args["modules"], args["reason"])
            self._precheck = None
            return result
        if command == "precheck":
            result = self._build_precheck(args["plan"], args.get("scope", "all"), args.get("selected_ids"))
            result["token"] = uuid.uuid4().hex
            self._precheck = copy.deepcopy(result)
            return result
        if command == "start":
            return await self._start(args, accepted=accepted)
        if command == "review_candidates":
            return self._review_candidates(args["item_ids"], args.get("include_reviewed", False))
        if command == "ocr":
            task = self._task(args["item_id"])
            screenshot = self._screenshot(task)
            job = self._loop.run_in_executor(self._ocr_pool, self._recognize, task.item_id,
                                             screenshot, args.get("prefer_reviewed", True) and not args.get("force_ocr", False),
                                             args.get("crop_box"), args.get("weight_jin_to_kg", False))
            self._review_jobs.add(job)
            try:
                return await job
            finally:
                self._review_jobs.discard(job)
        if command in ("save_review", "invalidate_review"):
            task = self._task(args["item_id"])
            screenshot = self._screenshot(task)
            expected = args.get("screenshot_sha256")
            source_changed = False
            with SingleInstanceLock(self._engine.lock_path):
                source_changed = content_fingerprint(screenshot) != expected
                if not expected or (source_changed and not (
                        command == "invalidate_review" and args.get("allow_source_changed") is True)):
                    raise ValueError("尺码截图已变化，请重新识别并审核")
                if command in ("save_review", "invalidate_review"):
                    if "review_identity" not in args or args["review_identity"] is None:
                        raise ValueError("审核写入必须携带有效的 review_identity")
                    from toolbox.organizer.workspace import _validate_review_identity
                    observed = _validate_review_identity(args["review_identity"])
                    path = screenshot.parent / "尺码表.json"
                    try:
                        review_bytes = path.read_bytes()
                    except FileNotFoundError:
                        review_bytes = None
                    actual = {"sha256": hashlib.sha256(review_bytes).hexdigest() if review_bytes is not None else None}
                    if observed != actual:
                        raise ValueError("磁盘审核身份已变化，请关闭后重新加载审核")
                if command == "save_review":
                    path = save_reviewed_chart(screenshot, args["headers"], args["rows"],
                                               processing=args.get("processing"))
                    # 保存函数也计算哈希；若截图在校验/保存之间变化，结果立即失效。
                    if content_fingerprint(screenshot) != expected:
                        data = json.loads(path.read_text(encoding="utf-8"))
                        data["approved"] = False
                        self._write_json(path, data)
                        raise ValueError("保存期间尺码截图发生变化，请重新审核")
                else:
                    if review_bytes is not None:
                        data = json.loads(review_bytes.decode("utf-8"))
                        data["approved"] = False
                        self._write_json(path, data)
                review_identity = {"sha256": content_fingerprint(path) if path.is_file() else None}
            self._precheck = None
            return {"item_id": task.item_id, "path": str(path),
                    "source_changed": source_changed,
                    "review_identity": review_identity}
        raise ValueError("未知服务命令：" + str(command))

    def _build_precheck(self, plan, scope, selected_ids):
        plan = self._validate_mode_plan(checked_plan(plan))
        selected = set(selected_ids or [])
        require_real = (getattr(self, "driver_mode", None) == "real"
                        or not getattr(getattr(self._engine, "driver", None), "is_fake", True))
        selections = select_tasks(self._store, self._store.list_tasks(), plan,
                                  self._engine.prechecker, scope, selected,
                                  require_real=require_real)
        active = [m for m in MODULE_ORDER if plan["modules"][m]["enabled"]]
        rows, items, checks_by_id, identities = [], [], {}, []
        summary = {"runnable": 0, "skipped": 0, "invalid": 0, "total": 0}
        for selection in selections:
            task, checks = selection.task, selection.checks
            checks_by_id[task.item_id] = {}
            for module in active:
                check = checks[module]
                row = {"item_id": task.item_id, "module": module, "status": check.status,
                       "reasons": list(check.reasons), "files": [str(p) for p in check.files],
                       "fingerprint": check.fingerprint}
                rows.append(row)
                checks_by_id[task.item_id][module] = copy.deepcopy(row)
            status, reason = selection.status, selection.reason
            items.append({"item_id": task.item_id, "status": status, "reason": reason})
            identities.append((task.item_id, str(task.material_dir), task.note))
            summary[status] += 1
            summary["total"] += 1
        ignored_runs = fake_run_ids(self._store) if require_real else frozenset()
        return {"plan": plan, "scope": scope, "selected_ids": sorted(selected), "rows": rows,
                "items": items, "checks_by_id": checks_by_id, "summary": summary,
                "identities": identities,
                "modules": project_modules_for_mode(self._store.list_modules(), ignored_run_ids=ignored_runs)}

    async def _start(self, args, *, accepted=None):
        studio_mode = accepted is not None
        if self._closing.is_set():
            raise RuntimeError("程序正在安全退出，不能开始运行")
        if self._review_jobs:
            raise RuntimeError("尺码识别尚未结束，请先完成审核并重新预检")
        old = self._precheck
        if not old or args.get("precheck_token") != old["token"]:
            raise ValueError("请先在预检页查看本次方案和范围的预检结果")
        plan = self._validate_mode_plan(checked_plan(args["plan"]))
        guard_driver_plan(self._engine.driver, plan, self._engine.registry_path)
        if plan["run_mode"] == "auto" and args.get("confirm_auto") is not True:
            raise ValueError("自动模式需要再次勾选确认")
        current = self._build_precheck(plan, args.get("scope", "all"), args.get("selected_ids"))
        if any(current[key] != old[key] for key in ("plan", "scope", "selected_ids", "rows", "identities", "items")):
            self._precheck = None
            raise ValueError("方案、范围、任务状态或素材已变化，请重新预检并查看结果")
        if not current["summary"]["runnable"]:
            raise ValueError("本次没有可运行链接（已全部完成、存在不合格项或范围为空），请检查预检结果")
        scenario = args.get("scenario")
        scenarios = {"success": [], "captcha": [Fault("check_page", "captcha")],
                     "mandatory_fields": [Fault("submit", "mandatory_fields", message="模拟平台原文：请补填必填属性")],
                     "readback_mismatch": [Fault("readback", "mismatch")]}
        if scenario is not None:
            if self.driver_mode != "fake":
                raise ValueError("真实模式不能使用模拟场景")
            if scenario not in scenarios:
                raise ValueError("未知模拟场景")
            self._engine.driver.faults = scenarios[scenario]
        self._precheck = None
        if self._closing.is_set():
            raise RuntimeError("程序正在安全退出，不能开始运行")
        self._engine.reset_controls()
        if "notifier" not in self._engine_options:
            self._engine.notifier = WebhookNotifier(self._read_settings()["notification"])
        self._running.set()
        # Only the offline Studio simulates elapsed pacing. Keep explicit test clocks
        # and every real driver on their original sleeper.
        original_sleep = self._engine.sleep
        if studio_mode and self.driver_mode == "fake" and isinstance(self._engine.driver, FakeDriver) and original_sleep is asyncio.sleep:
            self._engine.sleep = lambda seconds: asyncio.sleep(min(seconds, .005))
        phase = "selfcheck" if self.driver_mode == "real" else "run"
        if studio_mode:
            self.events.put({"type": "run_accepted", "driver": self.driver_mode, "total": len(current["items"]),
                             "plan": plan, "scope": current["scope"], "selected_ids": current["selected_ids"],
                             "runnable_ids": [row["item_id"] for row in current["items"] if row["status"] == "runnable"],
                             "timing": args.get("_timing")})
            accepted()
        try:
            if self.driver_mode == "real":
                # The machine lock covers all readonly browser work and the confirmation.
                # No other uploader/engine may enter while the first page is inspected.
                with SingleInstanceLock(self._engine.lock_path):
                    confirmed = await self._selfcheck(current)
                if not confirmed:
                    result = {"status": "stopped", "items": [], "reason": "自检未确认，未开始处理链接",
                              "driver": "real", "shop_name": ""}
                    self.events.put({"type": "run_finished", "result": result})
                    return result
                # Materials can change while the user is reading the self-check.
                fresh = self._build_precheck(plan, current["scope"], current["selected_ids"])
                if any(fresh[key] != current[key] for key in ("plan", "rows", "identities", "items")):
                    raise ValueError("自检确认期间任务或素材已变化，请重新预检并运行")
            self.events.put({"type": "run_started", "total": len(current["items"]),
                             "item_ids": [item["item_id"] for item in current["items"]],
                             "driver": self.driver_mode, "shop_name": self._confirmed_shop})
            phase = "run"
            result = await self._engine.run_batch(plan=plan, scope=current["scope"],
                                                   selected_ids=current["selected_ids"],
                                                   initial_gap=self.driver_mode == "real",
                                                   shop_name=self._confirmed_shop,
                                                   report_failure_is_warning=studio_mode)
            try:
                result["summary"] = report_data(self._store, result["run_id"])["item_counts"]
            except Exception as exc:
                if not studio_mode:
                    raise
                warning = "批次汇总生成失败：" + sanitize(str(exc))
                result["report_error"] = "；".join(filter(None, (result.get("report_error"), warning)))
                self.events.put({"type": "report_warning", "action": "report", "run_id": result["run_id"],
                                 "message": warning})
            self.events.put({"type": "run_finished", "result": copy.deepcopy(result)})
            return result
        except Exception as exc:
            self.events.put({"type": "attention" if phase == "selfcheck" else "batch_interrupted",
                             "driver": self.driver_mode, "action": phase,
                             "submission_started": False if phase == "selfcheck" else None,
                             "error_type": getattr(exc, "kind", "selfcheck_failed"),
                             "message": sanitize(str(exc))})
            if phase == "selfcheck" and getattr(exc, "kind", "") in ATTENTION_KINDS.union({"close_failed"}):
                await self._engine.notify_selfcheck_failure(current["plan"],
                    self._profiles.get(self.active_shop_id)["bound_shop_name"])
            raise
        finally:
            self._engine.sleep = original_sleep
            self._running.clear()
            if studio_mode:
                self.events.put({"type": "run_released", "driver": self.driver_mode})

    @staticmethod
    def _current_summary(module, current):
        """Expose counts only; chart values remain in the local baseline, never events."""
        if not isinstance(current, dict):
            return {"summary": "已读取现有内容"}
        count = current.get("count")
        if module == "size_chart":
            chart = current.get("form", current.get("value", current))
            if isinstance(chart, dict):
                rows = chart.get("rows")
                if isinstance(rows, (list, tuple)):
                    count = len(rows)
        if isinstance(count, int):
            unit = "个视频" if module == "video" else ("行" if module == "size_chart" else "张")
            return {"count": count, "summary": "现有 {} {}".format(count, unit)}
        return {"summary": "入口存在，已读取现有内容"}

    async def _selfcheck(self, current):
        runnable = [row for row in current["items"] if row["status"] == "runnable"]
        if not runnable:
            raise ValueError("本次没有可运行链接，请检查预检结果")
        task = self._task(runnable[0]["item_id"])
        driver = self._engine.driver
        # A fresh check asks the user to confirm the current shop. Only that explicit
        # confirmation becomes the expected identity for every subsequent open().
        self._confirmed_shop = ""
        self.events.put({"type": "shop_confirmed", "shop_name": "", "driver": "real"})
        profile = self._profiles.get(self.active_shop_id)
        bound = profile["bound_shop_name"]
        self._session.settings = replace(self._session.settings, expected_shop_name=bound or None)
        self._session.recheck_login()
        self._browser_status("正在只读自检：连接浏览器、确认登录并读取第一个链接")
        modules = []
        failure = None
        try:
            checks = self._engine.prechecker(task)
            require_real = (getattr(self, "driver_mode", None) == "real"
                            or not getattr(getattr(self._engine, "driver", None), "is_fake", True))
            ignored_runs = fake_run_ids(self._store) if require_real else frozenset()
            ready = {m: checks[m] for m in MODULE_ORDER
                     if current["plan"]["modules"][m]["enabled"] and checks[m].status == "ready"
                     and not module_done(self._store.get_module(task.item_id, m), checks[m],
                                         ignored_run_ids=ignored_runs)}
            if not ready:
                raise ValueError("首件商品已无待执行模块，请重新预检")
            await driver.validate_materials(task, ready)
            await driver.open(task.item_id)
            await driver.check_page(readonly=True)
            shop = str(getattr(driver, "shop_name", "") or "").strip()
            if not shop:
                raise DriverError("account_mismatch", "自检未读取到店铺名，不能确认账号，请检查登录后重新预检并运行")
            if bound and bound != shop:
                raise DriverError("account_mismatch", "当前空间绑定店铺：{}；实际登录店铺：{}".format(bound, shop))
            try:
                self._profiles.check_binding(self.active_shop_id, shop)
            except ValueError as exc:
                raise DriverError("account_mismatch", str(exc)) from None
            missing = []
            for module in ready:
                try:
                    existing = await driver.read_current(module)
                except DriverError as exc:
                    if exc.kind != "no_entry" or current["plan"]["no_entry"] != "skip_note":
                        raise
                    missing.append(exc)
                    modules.append({"module": module, "entry": False,
                                    "summary": "缺入口，按方案跳过：" + str(exc)})
                    continue
                summary = self._current_summary(module, existing)
                modules.append({"module": module, "entry": True,
                                "current_summary": summary, "summary": summary["summary"]})
            if len(missing) == len(ready):
                raise missing[0]
            await driver.check_page(readonly=True)
        except Exception as exc:
            failure = exc
        finally:
            try:
                await driver.close()
            except Exception as exc:
                if failure is None:
                    failure = exc
                else:
                    failure = DriverError(getattr(failure, "kind", "close_failed"),
                                          "{}；关闭自检页也失败：{}".format(failure, exc),
                                          getattr(failure, "screenshot_path", ""))
        if failure is not None:
            raise failure
        if self._closing.is_set() or self._engine._stopped.is_set():
            return False
        request_id, future = uuid.uuid4().hex, self._loop.create_future()
        self._selfcheck_confirmation = (request_id, future)
        evidence = {"shop_name": shop, "shop": profile, "item_id": task.item_id, "modules": modules,
                    "smart_discount": current["plan"].get("smart_discount", "decline"),
                    "total": len(runnable), "run_mode": current["plan"]["run_mode"], "driver": "real"}
        self.events.put({"type": "selfcheck_confirmation", "request_id": request_id, "evidence": evidence})
        try:
            accepted = await future
        finally:
            self._selfcheck_confirmation = None
            self.events.put({"type": "selfcheck_confirmation_closed", "request_id": request_id})
        if not accepted or self._closing.is_set() or self._engine._stopped.is_set():
            return False
        try:
            self._profiles.bind(self.active_shop_id, shop)
        except ValueError as exc:
            raise DriverError("account_mismatch", str(exc)) from None
        self._confirmed_shop = shop
        self._session.settings = replace(self._session.settings, expected_shop_name=shop)
        self.events.put({"type": "shop_confirmed", "shop_name": shop, "driver": "real",
                         "shop": self._profiles.get(self.active_shop_id)})
        return True

    @staticmethod
    def _screenshot(task):
        context = "{}：绑定素材目录【{}】".format(task.item_id, task.material_dir)
        if not task.material_dir.is_dir():
            raise ValueError(context + "：素材目录不存在或不是文件夹，请重新扫描素材根目录，或手动添加同一宝贝ID并重新绑定正确目录")
        paths = [p for p in find_root_entries(task.material_dir, ("尺码表.png", "尺码表.jpg"))
                 if p.is_file()]
        if not paths:
            raise ValueError(context + "：未找到尺码截图，请放入一张 尺码表.png 或 尺码表.jpg（仅支持这两个文件名）")
        if len(paths) > 1:
            raise ValueError(context + "：找到 {} 张尺码截图：{}；请只保留一张用于审核".format(
                len(paths), "、".join(path.name for path in paths)))
        return paths[0]

    def _review_candidates(self, item_ids, include_reviewed):
        candidates, errors = [], []
        for item_id in dict.fromkeys(item_ids):
            try:
                task = self._task(item_id)
                screenshot = self._screenshot(task)
                check = self._engine.prechecker.check_module(task, "size_chart")
                if include_reviewed or check.status != "ready":
                    candidates.append({"item_id": item_id, "screenshot": str(screenshot),
                                       "reason": "；".join(check.reasons)})
            except (ValueError, OSError) as exc:
                errors.append(str(exc))
        return {"candidates": candidates, "errors": errors}

    def _recognize(self, item_id, screenshot, prefer_reviewed, crop_box=None, weight_jin_to_kg=False):
        from toolbox.gui.recognition import recognize_chart, chart_previews
        setup_legacy_paths()
        from sizechart.image_crop import validate_processing
        from sizechart.parse_chart import Chart, parse_image
        from sizechart.xls_surgery import validate_chart
        fingerprint = content_fingerprint(screenshot)
        approved = False
        chart = None
        processing = None
        review = screenshot.parent / "尺码表.json"
        try:
            review_bytes = review.read_bytes()
        except FileNotFoundError:
            review_bytes = None
        review_identity = {"sha256": hashlib.sha256(review_bytes).hexdigest() if review_bytes is not None else None}
        if prefer_reviewed and review_bytes is not None:
            try:
                data = json.loads(review_bytes.decode("utf-8"))
                if type(data.get("schema_version")) is int and data["schema_version"] == 1 and data.get("screenshot_sha256") == fingerprint:
                    chart = Chart(data["headers"], data["rows"])
                    validate_chart(chart)
                    previews = chart_previews(screenshot)
                    if "processing" in data:
                        processing = validate_processing(data["processing"], previews["image_size"])
                        previews = chart_previews(screenshot, processing["crop_box"])
                    approved = data.get("approved") is True
            except (OSError, ValueError, KeyError, TypeError):
                chart = None
        if chart is None:
            result = recognize_chart(screenshot, self._ocr_parser or parse_image,
                                     crop_box=crop_box, weight_jin_to_kg=weight_jin_to_kg)
            chart, processing = result["chart"], result["processing"]
            previews = {key: result[key] for key in ("preview_png", "source_preview_png", "image_size")}
        if content_fingerprint(screenshot) != fingerprint:
            raise ValueError("识别期间尺码截图发生变化，请重新识别")
        suspects = [list(pair) for pair in sorted(chart.suspects)]
        return dict(previews, item_id=item_id, screenshot=str(screenshot), screenshot_sha256=fingerprint,
                    headers=list(chart.headers), rows=[list(row) for row in chart.rows],
                    suspicious_cells=suspects, suspects=suspects, processing=processing, approved=approved,
                    review_identity=review_identity)

    def _plan_path(self, name):
        if not isinstance(name, str) or not name.strip() or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.strip() in (".", ".."):
            raise ValueError("方案名称不能为空，不能包含路径分隔符或 Windows 文件名禁用字符")
        name = name.strip()
        if name.endswith(".") or name.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL"}.union(
                {"COM" + str(i) for i in range(1, 10)}, {"LPT" + str(i) for i in range(1, 10)}):
            raise ValueError("方案名称不能使用 Windows 保留文件名")
        return self.root_path / "plans" / (name + ".json")

    def _read_settings(self):
        path = self.root_path / "settings.json"
        checked_path(self.root_path, path)
        if not path.exists():
            data = {}
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("设置文件格式不合格")
        result = dict({"material_root": "", "plan": default_plan(), "geometry": "1280x820", "driver": "fake",
                       "browser": {"connection": "launch", "cdp_url": None, "channel": None},
                       "active_shop_id": "default", "notification": checked_notification({})}, **data)
        mode_data_path(self.root_path, result["driver"])
        result["browser"] = self._checked_browser(result["browser"])
        self._profiles.get(result["active_shop_id"])
        result["notification"] = checked_notification(result["notification"])
        return result

    @staticmethod
    def _checked_browser(value):
        if not isinstance(value, dict) or set(value) - {"connection", "cdp_url", "channel"}:
            raise ValueError("浏览器设置字段不合格")
        normalized = dict({"connection": "launch", "cdp_url": None, "channel": None}, **value)
        BrowserSettings(**normalized)
        return normalized

    def _settings_candidate(self, updates, mode=None):
        if not isinstance(updates, dict) or set(updates) - {"material_root", "plan", "geometry", "driver", "browser", "active_shop_id", "notification"}:
            raise ValueError("设置字段不合格")
        settings = self._read_settings()
        if updates.get("active_shop_id", self.active_shop_id) != self.active_shop_id:
            raise ValueError("切换店铺空间必须使用店铺切换命令")
        old_notification = settings["notification"]
        settings.update(updates)
        candidate = settings["notification"]
        if isinstance(candidate, dict) and candidate.get("url") == masked_webhook(old_notification["url"]):
            candidate = dict(candidate, url=old_notification["url"])
        settings["notification"] = checked_notification(candidate)
        if settings["notification"] != old_notification:
            self._idle()
        if settings.get("driver") != (mode or self.driver_mode):
            raise ValueError("切换真实驱动或模拟驱动必须使用模式切换并完成确认")
        settings["browser"] = self._checked_browser(settings["browser"])
        checked_plan(settings["plan"])
        if not isinstance(settings["material_root"], str):
            raise ValueError("素材根目录必须是文字路径")
        if not isinstance(settings["geometry"], str) or not re.fullmatch(r"\d+x\d+(?:[+-]\d+[+-]\d+)?", settings["geometry"]):
            raise ValueError("窗口大小不合格")
        return settings

    def _save_settings(self, updates):
        settings = self._settings_candidate(updates)
        self._write_json(self.root_path / "settings.json", settings)
        return settings

    @staticmethod
    def _write_json(path, data):
        atomic_json(path, data)

    @staticmethod
    def _settings_view(settings):
        result = copy.deepcopy(settings)
        result["notification"]["url"] = masked_webhook(result["notification"]["url"])
        return result
