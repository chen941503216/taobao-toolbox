"""同源工作台网关。引擎仍是唯一写入者，浏览器刷新只重建界面。"""
import base64
import binascii
import hashlib
import json
import math
import re
import secrets
import threading
from collections import OrderedDict, deque
from concurrent.futures import TimeoutError
from dataclasses import asdict
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty
from time import monotonic, time
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from toolbox.compat import sanitize
from toolbox.engine.plan import PRESETS, PlanError, checked_plan, preset_plan
from toolbox.gui import mode_policy as policy, presentation as view
from toolbox.gui.data_layout import checked_path, validated_material_root
from toolbox.gui.reader import GuiReader
from toolbox.gui.service import TaskMaterialUnavailable
from toolbox.materials.scan import count_named_folders
from toolbox.models import MODULE_LABELS, MODULE_ORDER
from toolbox.organizer.server import (
    ACTION_ALIASES, ASSETS as ORGANIZER_ASSETS, CSP, MAX_BODY,
    OrganizerConflict, SINGLE_ITEM_WRITE_ACTIONS, _equal,
)
from toolbox.report.artifacts import run_directory
from toolbox.report.visual import SCRIPT as REPORT_SCRIPT, STYLE as REPORT_STYLE
from toolbox.version import VERSION


ASSETS = Path(__file__).parent / "static"
COOKIE = "toolbox_studio_session"
CONSOLE_PREFIX = "/api/console/"
BOOTSTRAP_LIMIT = 32
BOOTSTRAP_TTL = 180
FILES = {"/console": "console.html", "/console.css": "console.css", "/console.js": "console.js"}
ORGANIZER_FILES = {"/": "index.html", "/app.js": "app.js", "/app.css": "app.css"}
MIME = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8", ".png": "image/png",
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
MISSING_ROOT = "请先在主控台选择有效的素材根目录"
COMMANDS = frozenset({
    "mode_switch", "shop_create", "shop_rename", "shop_switch", "scan", "add", "delete",
    "note", "pending_reviews", "review_candidates", "ocr", "save_review", "invalidate_review",
    "plan_save", "precheck", "start", "pause", "resume", "stop", "selfcheck_confirm", "confirm",
    "resolve", "reset", "settings_save", "env_check", "export_report", "open_path",
    "export_diagnostics", "import_path", "import_upload", "catalog_import_upload",
    "open_organizer", "task_detail", "plan_load", "validate_plan", "visual_report_info", "pick_path",
})
ALIASES = {"import_path": "import", "export_report": "export", "start": "start_background"}
STATE_EVENTS = frozenset({"organizer_mutated", "organizer_synced", "mode_changed", "shops_changed",
                          "shop_confirmed", "run_finished", "run_released", "resolve", "reset"})
EMPTY_WAIT = {"active": False, "action": "", "action_label": "", "remaining_seconds": None,
              "total_seconds": None, "item_id": None}
ESTIMATED_WAITS = {"startup_buffer", "item_gap", "batch_gap", "retry_backoff"}


def _hash_source(source):
    return "'sha256-{}'".format(base64.b64encode(hashlib.sha256(source.encode()).digest()).decode())


# Existing reports embed this exact script and stylesheet. Only these hashes
# can execute on the report route. Local screenshots keep the Studio origin.
REPORT_CSP = ("default-src 'none'; script-src {}; style-src {}; img-src 'self' https: data:; "
              "connect-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
              "object-src 'none'; sandbox allow-scripts allow-same-origin").format(
                  _hash_source(REPORT_SCRIPT), _hash_source(REPORT_STYLE))


def _json_path(value):
    if isinstance(value, Path):
        return str(value)
    raise TypeError("无法序列化 {}".format(type(value).__name__))


def _upload_bytes(data):
    encoded = data.get("content_base64", data.get("content"))
    try:
        if isinstance(encoded, str):
            return base64.b64decode(encoded, validate=True)
        if isinstance(encoded, list) and all(type(value) is int and 0 <= value <= 255 for value in encoded):
            return bytes(encoded)
    except (binascii.Error, ValueError):
        pass
    raise ValueError("表格上传内容不是有效的 Base64 或字节数组")


def _confirmation_chart(evidence):
    size = next((row for row in evidence.get("modules", []) if row.get("module") == "size_chart"), None)
    if evidence.get("driver") != "real" or size is None:
        return "", ""
    try:
        fingerprint = size.get("fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            raise ValueError("本次素材指纹缺失，请跳过并重新预检")
        return policy.load_confirmation_chart(evidence.get("material_dir", ""), fingerprint,
                                              evidence.get("item_id")), ""
    except (OSError, ValueError, TypeError) as exc:
        return "", "完整尺码表无法读取，本次不能提交。请跳过后重新预检。\n" + sanitize(str(exc))


class StudioWebServer:
    def __init__(self, service, *, path_picker=None):
        self.service = service
        self.path_picker = path_picker
        self.token = secrets.token_urlsafe(32)
        self.cookie = secrets.token_urlsafe(32)
        self._tickets = OrderedDict()
        self._ticket_lock = threading.Lock()
        self._closed = threading.Event()
        self._event_lock = threading.Lock()
        self._command_lock = threading.Lock()
        self._suspended = False
        self._space = None
        self._events = deque(maxlen=2000)
        self._seq = 0
        self._formatter = view.EventLogFormatter()
        self._reset_runtime()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), StudioHandler)
        self.httpd.daemon_threads = True
        self.httpd.studio = self
        self.port = self.httpd.server_port
        self.base_url = "http://127.0.0.1:{}".format(self.port)
        self._event_thread = threading.Thread(target=self._consume_events, name="studio-events", daemon=True)
        self._http_thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": .05},
                                             name="toolbox-studio", daemon=True)
        self._event_thread.start()
        self._http_thread.start()

    @property
    def bootstrap_url(self):
        return self.mint_bootstrap_url()

    def mint_bootstrap_url(self, fragment=""):
        route = "/console"
        with self._ticket_lock:
            now = monotonic()
            self._expire_tickets(now)
            ticket = secrets.token_urlsafe(32)
            while ticket in self._tickets or ticket in (self.token, self.cookie):
                ticket = secrets.token_urlsafe(32)
            if len(self._tickets) >= BOOTSTRAP_LIMIT:
                self._tickets.popitem(last=False)
            self._tickets[ticket] = (now, route)
        suffix = "#" + fragment.lstrip("#") if fragment else ""
        return self.base_url + route + "?" + urlencode({"token": ticket}) + suffix

    def _expire_tickets(self, now):
        while self._tickets and now - next(iter(self._tickets.values()))[0] >= BOOTSTRAP_TTL:
            self._tickets.popitem(last=False)

    def redeem_ticket(self, supplied, route):
        with self._ticket_lock:
            self._expire_tickets(monotonic())
            record = self._tickets.get(supplied)
            if record is None or record[1] != route:
                return False
            del self._tickets[supplied]
            return True

    def close(self):
        if self._closed.is_set():
            return
        self._closed.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        self._http_thread.join()
        self._event_thread.join()

    def suspend_commands(self):
        with self._command_lock:
            self._suspended = True

    def resume_commands(self):
        with self._command_lock:
            self._suspended = False

    def _submit(self, command, *, timeout=300, **args):
        with self._command_lock:
            if self._closed.is_set() or self._suspended:
                raise RuntimeError("工作台正在退出或切换桌面")
            future = self.service.submit(command, **args)
        return future.result(timeout=timeout)

    @staticmethod
    def _new_runtime():
        return {
            "running": False, "paused": False, "stopped": False, "batch": None,
            "wait_state": dict(EMPTY_WAIT), "active_selfcheck_confirmation": None,
            "active_item_confirmation": None, "latest_attention": None, "attention_message": "",
            "last_run_result": None, "status_text": "已准备好，请添加任务并预检。",
            "progress": {"total": 0, "processed": 0, "item_id": "", "module": "", "run_id": None},
        }
    def _reset_runtime(self):
        self._runtime = self._new_runtime()
        self._run_ids = []
        self._wait = dict(EMPTY_WAIT)
        self._estimate_anchor = None
        self._frozen_at = None
        self._after_wait_seconds = None

    def _consume_events(self):
        while not self._closed.is_set():
            try:
                event = self.service.events.get(timeout=.1)
            except Empty:
                continue
            self._record(event)

    def _record(self, event):
        kind = event.get("type")
        evidence = event.get("evidence", {})
        confirmation = None
        if kind == "selfcheck_confirmation":
            confirmation = {"request_id": event["request_id"], "evidence": evidence, "text": policy.selfcheck_text(evidence)}
        elif kind == "confirmation":
            chart, error = _confirmation_chart(evidence)
            confirmation = {"request_id": event["request_id"], "evidence": evidence,
                            "text": view.confirmation_text(evidence), "chart_preview": chart, "chart_error": error}
        with self._event_lock:
            space = (event.get("driver"), event.get("active_shop_id"), event.get("data_path"))
            scope_changed = kind in ("ready", "mode_changed", "shops_changed") and self._space != space
            if scope_changed:
                self._space = space
                self._events.clear()
            if scope_changed or kind == "run_accepted":
                self._reset_runtime()
                self._formatter = view.EventLogFormatter()
            self._apply_event(event, confirmation)
            self._seq += 1
            # Confirmation material and review identities belong to state, never to the log stream.
            fields = {key: event[key] for key in ("run_id", "item_id", "module", "action", "request_id",
                                                  "total_seconds", "remaining_seconds") if key in event}
            lines = [] if kind in ("run_accepted", "run_released") else self._formatter.feed(event)
            self._events.append(dict(fields, seq=self._seq, type=kind, text=lines, refresh=kind in STATE_EVENTS))

    def _apply_event(self, event, confirmation):
        kind = event.get("type")
        runtime = self._runtime
        progress = runtime["progress"]
        driver = event.get("driver") or self.service.driver_mode
        status = view.run_status_text(event)
        if kind == "run_accepted":
            runtime["running"] = True
            batch = {key: event[key] for key in ("plan", "scope", "selected_ids", "runnable_ids") if key in event}
            if batch.get("plan"):
                batch["form"] = view.plan_to_form(batch["plan"])
            runtime["batch"] = batch
            if event.get("timing"):
                batch["estimate"] = self._estimate(batch["plan"], len(batch["runnable_ids"]), driver, event["timing"])
                progress["remaining_seconds"] = batch["estimate"]["seconds"]
            progress["total"] = event["total"]
            status = "正在进行真实模式只读自检…" if driver == "real" else "正在启动本批模拟运行…"
        elif kind == "run_started":
            runtime["running"] = True
            progress["total"] = event.get("total", 0)
            self._run_ids = event.get("item_ids", [])
            if driver == "real":
                status = "本批真实运行已开始。"
        elif kind == "item_start":
            progress["item_id"] = event.get("item_id", "")
            if progress["item_id"] in self._run_ids:
                progress["processed"] = self._run_ids.index(progress["item_id"]) + 1
            self._start_item_estimate(progress, runtime.get("batch") or {}, driver)
        elif kind == "module_start":
            progress["module"] = MODULE_LABELS.get(event.get("module"), "")
        elif kind in ("paused", "resumed"):
            runtime["paused"] = kind == "paused"
            if kind == "resumed" and driver == "real":
                status = "已继续真实运行。"
        elif kind == "browser_status":
            status = event.get("message")
        elif kind in ("attention", "save_unknown", "close_failed"):
            runtime["latest_attention"] = {k: v for k, v in event.items() if k != "evidence"}
            runtime["attention_message"] = policy.attention_message(event, driver)
        elif kind == "batch_interrupted":
            runtime["latest_attention"] = event
            runtime["attention_message"] = "本批执行中断，请查看日志和批次记录。"
            if event.get("message"):
                runtime["attention_message"] += "\n" + event["message"]
            status = "本批执行中断。"
        if event.get("run_id"):
            progress["run_id"] = event["run_id"]
        if status:
            runtime["status_text"] = status
        self._apply_wait(event, kind)
        self._apply_confirmation(event, kind, confirmation)
        if kind == "run_finished":
            result = event["result"]
            progress["remaining_seconds"] = [0, 0]
            runtime["last_run_result"] = dict(result, text=view.batch_result_text(result))
            runtime["stopped"] = result.get("status") in ("attention", "stopped")
            progress["run_id"] = result.get("run_id")
        if kind in ("run_finished", "run_released", "closed"):
            runtime["paused"] = runtime["running"] = False
            if kind == "run_released" and not runtime["last_run_result"] and runtime["latest_attention"]:
                runtime["stopped"] = True
        frozen = runtime["paused"] or runtime["active_selfcheck_confirmation"] or runtime["active_item_confirmation"]
        if frozen and self._frozen_at is None:
            self._frozen_at = time()
        elif not frozen and self._frozen_at is not None:
            if self._estimate_anchor is not None:
                self._estimate_anchor += time() - self._frozen_at
            self._frozen_at = None

    def _estimate_now(self):
        return self._frozen_at if self._frozen_at is not None else time()

    def _start_item_estimate(self, progress, batch, driver):
        estimate = batch.get("estimate")
        if not estimate or progress["item_id"] not in batch["runnable_ids"]:
            return
        done = min(batch["runnable_ids"].index(progress["item_id"]), estimate["effective_count"])
        pacing = batch["plan"]["pacing"]
        prefix = view.estimate_run_seconds(done, pacing, estimate["per_item_range"], driver)
        remaining = [a - b for a, b in zip(estimate["seconds"], prefix["seconds"])]
        # item_start precedes this item's pacing wait. Replace just that gap
        # when the engine reports its actual duration, keeping future batch boundaries.
        if done == 0:
            gap = [estimate["startup_buffer"]] * 2
        else:
            gap = pacing["batch_gap_seconds" if done % pacing["items_per_batch"] == 0 else "gap_seconds"]
        self._after_wait_seconds = [max(0, total - wait) for total, wait in zip(remaining, gap)]
        progress["remaining_seconds"] = remaining
        self._estimate_anchor = self._estimate_now()

    def _apply_wait(self, event, kind):
        action = event.get("action")
        if kind == "wait_start":
            total = event.get("total_seconds")
            self._wait = {"active": True, "action": action, "action_label": view.action_text(action),
                          "remaining_seconds": total, "total_seconds": total, "item_id": event.get("item_id")}
        elif kind == "waiting" and action != "paused":
            self._wait = dict(self._wait, remaining_seconds=event.get("remaining_seconds"),
                              item_id=event.get("item_id") or self._wait["item_id"])
        elif kind in ("wait_end", "batch_end", "run_finished", "run_released", "closed"):
            self._wait = dict(EMPTY_WAIT)
        if action in ESTIMATED_WAITS and kind in ("wait_start", "waiting", "wait_end") and self._after_wait_seconds is not None:
            left = 0 if kind == "wait_end" else self._wait["remaining_seconds"]
            if left is not None:
                self._runtime["progress"]["remaining_seconds"] = [left + work for work in self._after_wait_seconds]
                self._estimate_anchor = self._estimate_now()
        self._runtime["wait_state"] = (dict(self._wait, active=True, action="paused", action_label="暂停等待",
                                             remaining_seconds=None)
                                       if self._runtime["paused"] and kind not in ("run_released", "run_finished", "closed")
                                       else self._wait)

    def _apply_confirmation(self, event, kind, confirmation):
        for event_type, key in (("selfcheck_confirmation", "active_selfcheck_confirmation"),
                                ("confirmation", "active_item_confirmation")):
            current = self._runtime[key]
            if kind == event_type:
                self._runtime[key] = confirmation
                if event_type == "selfcheck_confirmation":
                    self._runtime["status_text"] = "只读自检已通过，等待确认店铺后开始运行。"
            elif kind in ("run_finished", "run_released", "closed") or (
                    kind == event_type + "_closed" and current and current["request_id"] == event.get("request_id")):
                self._runtime[key] = None

    def events(self, query):
        since = max(0, int(query.get("since", 0)))
        limit = min(2000, max(1, int(query.get("limit", 200))))
        with self._event_lock:
            events = [event for event in self._events if event["seq"] > since][:limit]
            return {"events": events, "cursor": events[-1]["seq"] if events else self._seq,
                    "latest_cursor": self._seq}

    def _context(self):
        return self._submit("console_context")

    @staticmethod
    def _reader(context):
        info = context["mode_info"]
        return GuiReader(info["db_path"], require_real=info["driver"] == "real")

    @staticmethod
    def _attention(snapshot):
        return view.attention_rows(snapshot["tasks"], snapshot["modules"], snapshot["latest"],
                                   snapshot["unresolved"], snapshot["resolve_targets"], snapshot["unknown_stage"])

    def _project_estimate(self, data):
        progress = data["progress"]
        now = self._estimate_now()
        elapsed = max(0, now - self._estimate_anchor)
        wait = self._wait
        wait_left = wait["remaining_seconds"] if wait["active"] else None
        if wait_left is not None and wait["action"] in ESTIMATED_WAITS:
            # Until wait_end, only consume the countdown, preserving the work after it.
            elapsed = min(elapsed, wait_left)
            wait_left -= elapsed
            if not data["paused"]:
                data["wait_state"] = dict(wait, remaining_seconds=math.ceil(wait_left))
        remaining = [max(wait_left or 0, s - elapsed) for s in progress["remaining_seconds"]]
        progress["remaining_seconds"] = [math.ceil(s) for s in remaining]
        if self._frozen_at is None:
            if remaining[1] > 0:
                progress["eta_range_ms"] = [math.ceil((now + s) * 1000) for s in remaining]
            else:
                progress["overrun"] = True

    def runtime(self, space_key=None):
        with self._event_lock:
            if space_key is not None and tuple(space_key) != self._space:
                data = self._new_runtime()
                space = space_key
            else:
                data = dict(self._runtime, progress=dict(self._runtime["progress"]))
                if data["running"] and self._estimate_anchor is not None:
                    self._project_estimate(data)
                space = self._space
            return dict(data, cursor=self._seq, runtime_space_key=space)

    def state(self):
        context = self._context()
        reader = self._reader(context)
        try:
            snapshot, runs = reader.snapshot(), reader.runs()
            daily_count = reader.daily_count()
            attention = self._attention(snapshot)
            for row in attention:
                if row["pre_submit"] and row["source_run_id"]:
                    source = reader.store.get_run(row["source_run_id"]) or {}
                    row["original_scope"] = source.get("scope")
                    row["selected_ids"] = source.get("selected_ids")
                if not row["can_save"]:
                    row["save_blocked_reason"] = ("提交阶段未明，无法确认本次提交的内容。" if row["stage_unknown"]
                                                  else "本次记录缺少可核对的提交证据。")
        finally:
            reader.close()
        tasks, modules, latest = snapshot["tasks"], snapshot["modules"], snapshot["latest"]
        index = view._latest_index(latest)
        by_item = {}
        for record in modules:
            by_item.setdefault(record["item_id"], []).append(record)
        ignored = frozenset(snapshot["ignored_run_ids"])
        rows = []
        for task in tasks:
            item_latest = index.get(task.item_id)
            item_modules = by_item.get(task.item_id, ())
            row = view.task_row(task, item_modules, item_latest, stage_unknown=task.item_id in snapshot["unknown_stage"],
                                ignored_run_ids=ignored)
            if task.item_id in snapshot["unresolved"] or task.item_id in snapshot["unknown_stage"]:
                row["tag"] = "attention"
            row.update(asdict(task), history_fake=bool(item_latest and item_latest.get("run_id") in ignored))
            for name in ("attention", "unfinished", "failed"):
                row[name] = bool(view.filter_tasks(
                    [task], item_modules, [item_latest] if item_latest else (), name,
                    snapshot["unresolved"], snapshot["unknown_stage"], ignored_run_ids=ignored))
            rows.append(row)
        info = context["mode_info"]
        info["identity"] = policy.mode_identity(info["driver"], info["shop_name"], info["shop"])
        for run in runs:
            try:
                run.update(self._report_info(context, run["run_id"]))
            except ValueError:
                run.update(has_visual_report=False, has_report_xlsx=False, visual_url=None, xlsx_url=None)
        return dict(context, **self.runtime(context["space_key"]), tasks=rows, daily_count=daily_count,
                    ready_folder_count=count_named_folders(context["settings"]["material_root"]) if not rows else 0, attention_rows=attention, runs=runs,
                    csrf_token=self.token, version=VERSION, module_order=MODULE_ORDER,
                    module_labels=MODULE_LABELS, preset_names=list(PRESETS),
                    plan_form=self._plan_form(context["settings"]["plan"], context))

    def _plan_form(self, plan, context):
        if context["mode_info"]["driver"] == "real":
            plan, _ = policy.filter_real_plan(checked_plan(plan), context["capabilities"]["modules"])
        return view.plan_to_form(plan)

    def _timing(self, context, plan):
        reader = self._reader(context)
        try:
            per_item, samples = reader.processing_range(plan)
            return {"per_item": per_item, "samples": samples, "daily_count": reader.daily_count()}
        finally:
            reader.close()

    @staticmethod
    def _estimate(plan, n, driver, timing):
        pacing = plan["pacing"]
        estimate = view.estimate_run_seconds(n, pacing, timing["per_item"], driver,
                                             daily_remaining=pacing["daily_limit"] - timing["daily_count"])
        return dict(estimate, estimated=not timing["samples"], sample_count=timing["samples"],
                    daily_count=timing["daily_count"], daily_limit=pacing["daily_limit"])

    def _validate_plan(self, data, context):
        form = data.get("form")
        capabilities = context["capabilities"]
        driver = context["mode_info"]["driver"]
        warnings = view.pacing_warnings(form) if isinstance(form, dict) else {}
        result = {}
        try:
            plan = view.form_to_plan(form) if isinstance(form, dict) else checked_plan(data.get("plan"))
            filtered, removed = (policy.filter_real_plan(plan, capabilities["modules"])
                                 if driver == "real" else (plan, []))
            result = {"plan": plan, "filtered_plan": filtered, "removed_modules": removed, "warnings": warnings}
            policy.validate_mode_plan(plan, driver, capabilities["modules"], capabilities["registry_error"])
        except PlanError as exc:
            return dict(result, valid=False, errors=exc.errors, warnings=warnings)
        return dict(result, valid=True, errors=[])

    def _report_info(self, context, run_id, item_id=None):
        directory = run_directory(Path(context["mode_info"]["data_path"]) / "runs", run_id)
        prefix = "/console/runs/" + run_id + "/"
        def exists(filename):
            try:
                return checked_path(directory, directory / filename).is_file()
            except ValueError:
                return False

        visual, excel = exists("visual_report.html"), exists("report.xlsx")
        if item_id is not None and (not isinstance(item_id, str) or not re.fullmatch(r"[0-9]+", item_id)):
            raise ValueError("宝贝编号不合法")
        return {"run_id": run_id, "has_visual_report": visual, "has_report_xlsx": excel,
                "visual_url": prefix + "visual_report.html" + ("#item-" + item_id if item_id else "") if visual else None,
                "xlsx_url": prefix + "report.xlsx" if excel else None, "folder": str(directory)}

    def report(self, path):
        context = self._context()
        prefix = "/console/report/" if path.startswith("/console/report/") else "/console/runs/"
        pieces = path[len(prefix):].split("/")
        if len(pieces) < 2 or any(piece in ("", ".", "..") or "\\" in piece or "\x00" in piece
                                  or ":" in piece for piece in pieces):
            raise PermissionError("只允许当前空间的验收画报和截图")
        directory = run_directory(Path(context["mode_info"]["data_path"]) / "runs", pieces[0])
        try:
            target = checked_path(directory, directory.joinpath(*pieces[1:]))
        except ValueError as exc:
            raise PermissionError(str(exc)) from None
        if target.name == "visual_report.html" and len(pieces) == 2:
            return target.read_bytes(), MIME[".html"], REPORT_CSP, ()
        if target.name == "report.xlsx" and len(pieces) == 2:
            return target.read_bytes(), MIME[".xlsx"], CSP, (("Content-Disposition", 'attachment; filename="report.xlsx"'),)
        suffix = target.suffix.lower()
        if suffix in (".png", ".jpg", ".jpeg", ".webp"):
            return target.read_bytes(), MIME[suffix], CSP, ()
        raise PermissionError("只允许当前空间的验收画报和截图")

    def _organizer_root(self, context):
        try:
            return validated_material_root(context["settings"]["material_root"])
        except (ValueError, OSError) as exc:
            raise ValueError(MISSING_ROOT + "：" + str(exc)) from None

    def _mount_organizer(self):
        organizer, scope, space = self._submit("mount_organizer_readonly")
        return organizer, scope, {"_expected_space": space}

    def organizer_request(self, action, data, *, readonly):
        organizer, scope, args = self._mount_organizer()
        # Preserve an explicit scope from an existing tab. New reads are pinned
        # to the mounted workspace before the action enters the service queue.
        if readonly:
            data.setdefault("scope", scope)

        def dispatch(name, payload, read_only):
            timeout = 3600 if name == "sync_live_skus" else 300
            return self._submit("organizer_request", action=name, data=payload, readonly=read_only,
                                studio_readonly=read_only, timeout=timeout, **args)

        response = organizer.request(action, data, readonly=readonly, dispatch=dispatch)
        if action == "state":
            response = dict(response, console_url="/console", csrf_token=self.token)
        elif action == "sync_tasks" and not response.get("errors"):
            # The registration lock has been released. Reuse the service's worker
            # scan, pinned to the original shop, before returning the sync summary.
            try:
                pending = self._submit("pending_reviews", **args)
            except (ValueError, RuntimeError, OSError) as exc:
                return dict(response, errors=["任务已登记，待审数量读取失败：" + str(exc)])
            response = dict(response, unreviewed_chart_ids=pending["item_ids"])
        return response

    def organizer_image(self, query):
        if "path" not in query or set(query) - {"path", "v", "w", "scope"}:
            raise ValueError("图片路径不合法")
        width = query.get("w")
        if width is not None and width not in ("160", "320", "750"):
            raise ValueError("缩略图尺寸不合法")
        scope = query.get("scope")
        if not scope:
            raise OrganizerConflict("店铺空间或素材目录已切换，请刷新后操作")
        try:
            organizer, _, _ = self._mount_organizer()
        except (ValueError, OrganizerConflict):
            raise OrganizerConflict("当前空间或素材目录已切换或失效，请刷新页面") from None
        body, mime = organizer.read_scoped_image(query["path"], scope=scope,
                                                  max_width=int(width) if width else None, strict=True)
        return body, mime, "no-store"

    def _task_detail(self, context, data):
        reader = self._reader(context)
        try:
            task = reader.store.get_task(data["item_id"])
            if task is None:
                raise ValueError("未登记宝贝 ID")
            detail = reader.detail(task.item_id)
            row = view.task_row(task, detail["modules"])
        finally:
            reader.close()
        return dict(row, task=asdict(task), modules=detail["modules"], notes=detail["notes"],
                    timeline=view.recent_event_lines(detail["events"]))

    def _check_attention(self, action, context, data):
        reader = self._reader(context)
        try:
            row = next((row for row in self._attention(reader.snapshot()) if row["item_id"] == data.get("item_id")), {})
        finally:
            reader.close()
        errors = view.validate_attention_action(action, data.get("item_id"), data.get("reason"),
                                                modules=data.get("modules", ()), outcome=data.get("outcome"),
                                                unresolved=row.get("unresolved") or row.get("stage_unknown"))
        if errors:
            raise ValueError("；".join(errors))
        if row.get("pre_submit"):
            raise ValueError(row["guidance"])
        if action == "resolve":
            source = data.get("source_run_id")
            if not source or source != row.get("source_run_id"):
                raise ValueError("请刷新待人工列表并提供当前核查批次编号（source_run_id）")
            if data["outcome"] == "saved" and not row.get("can_save"):
                raise ValueError("本次记录缺少可核对的提交证据，不能登记已保存")

    def action(self, action, data):
        if action not in COMMANDS:
            raise ValueError("未知主控台命令")
        context = self._context()
        args = dict(data)
        supplied_space = args.pop("space_key", context["space_key"])
        if supplied_space != context["space_key"]:
            raise OrganizerConflict("活动店铺空间已切换，请刷新主控台")
        args["_expected_space"] = context["space_key"]
        if action == "pick_path":
            kind = args.get("kind", "directory")
            if kind not in ("directory", "open", "save"):
                raise ValueError("未知文件选择方式")
            if self.path_picker is None:
                return {"supported": False, "error": "当前没有桌面文件选择器，请直接填写路径或上传文件。"}
            return {"supported": True, "path": self.path_picker(kind, args.get("purpose")) or ""}
        if action == "validate_plan":
            return self._validate_plan(data, context)
        if action == "plan_load":
            plan = (preset_plan(data["preset"]) if "preset" in data else self._submit("plan_load", **args))
            return {"plan": plan, "form": self._plan_form(plan, context)}
        if action == "task_detail":
            return self._task_detail(context, data)
        if action == "visual_report_info":
            run_id = data.get("run_id")
            if not run_id:
                reader = self._reader(context)
                try:
                    runs = reader.runs()
                finally:
                    reader.close()
                if not runs:
                    raise ValueError("还没有验收报告")
                run_id = runs[0]["run_id"]
            result = self._report_info(context, run_id, data.get("item_id"))
            visual_url = result["visual_url"]
            result["url"] = visual_url.replace("/console/runs/", "/console/report/", 1) if visual_url else None
            return result
        if action == "open_organizer":
            result = self._submit("open_organizer", _expected_space=supplied_space, open_browser=False,
                                  root=data.get("root"), folder=data.get("folder"), item_id=data.get("item_id"),
                                  module=data.get("module"))
            focus = {key: value for key, value in result["focus"].items() if value}
            message = ""
            if result["focused_parent"]:
                focus["parent"] = "1"
                message = "已切换到该款所在的上级目录"
            url = "/" + ("#" + urlencode(focus) if focus else "")
            return {"url": url, "root": result["root"], "message": message}
        if action in ("import_upload", "catalog_import_upload"):
            args = {"filename": args["filename"], "content": _upload_bytes(data), "_expected_space": supplied_space}
        elif action == "import_path":
            if Path(args["path"]).suffix.lower() not in (".csv", ".xlsx"):
                raise ValueError("只支持 .csv 或 .xlsx 任务表")
        elif action in ("precheck", "plan_save"):
            if "form" in data:
                args["plan"] = view.form_to_plan(args.pop("form"))
        elif action in ("resolve", "reset"):
            self._check_attention(action, context, data)
        elif action == "settings_save":
            args["studio"] = True
        elif action == "confirm" and data.get("decision") == "submit":
            with self._event_lock:
                pending = self._runtime["active_item_confirmation"]
            if not pending or pending["request_id"] != data.get("request_id"):
                raise ValueError("这次确认已结束，请使用当前链接的确认窗口")
            _, error = _confirmation_chart(pending["evidence"])
            if error:
                raise ValueError(error)
        elif action == "start":
            args["_timing"] = self._timing(context, checked_plan(args["plan"]))
            if context["mode_info"]["driver"] == "fake" and data.get("scenario") is None:
                args["scenario"] = "success"
        elif action == "export_report":
            args["studio"] = True
        result = self._submit(ALIASES.get(action, action), **args)
        if action == "precheck":
            result["groups"] = view.precheck_groups(result)
            plan = result["plan"]
            result["estimate"] = self._estimate(plan, result["summary"]["runnable"], context["mode_info"]["driver"],
                                                self._timing(context, plan))
        elif action == "settings_save" and "material_root" in data["settings"]:
            result["ready_folder_count"] = count_named_folders(result["material_root"])
        elif action == "ocr":
            for key in ("preview_png", "source_preview_png"):
                if isinstance(result.get(key), bytes):
                    result[key] = base64.b64encode(result[key]).decode("ascii")
        elif action in ("scan", "import_upload", "import_path", "add"):
            result["text"] = view.import_result_text(result)
        return result


class StudioHandler(BaseHTTPRequestHandler):
    @property
    def studio(self):
        return self.server.studio

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def _reply(self, status, body=b"", mime="application/json; charset=utf-8", *,
               extra=(), csp=CSP, cache="no-store"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False, default=_json_path).encode("utf-8")
        self.send_response(status)
        if getattr(self, "_organizer_api", False):
            self.send_header("X-Studio-Console", "/console")
        for name, value in (
                ("Content-Type", mime), ("Content-Length", str(len(body))), ("Content-Security-Policy", csp),
                ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                ("X-Frame-Options", "DENY"), ("Cache-Control", cache), *extra):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _local_origin(self):
        host = "127.0.0.1:{}".format(self.studio.port)
        if self.headers.get_all("Host", []) != [host]:
            return False
        for name in ("Origin", "Referer"):
            values = self.headers.get_all(name, [])
            if len(values) > 1:
                return False
            if values:
                value = values[0]
                try:
                    url = urlsplit(value)
                except ValueError:
                    return False
                if url.scheme != "http" or url.netloc != host or (name == "Origin" and value != self.studio.base_url):
                    return False
        return all(value.lower() not in ("cross-site", "same-site")
                   for value in self.headers.get_all("Sec-Fetch-Site", []))

    def _authenticated(self, post):
        headers = self.headers.get_all("X-Console-Token", []) + self.headers.get_all("X-Organizer-Token", [])
        csrf_valid = len(headers) == 1 and _equal(headers[0], self.studio.token)
        cookies = self.headers.get_all("Cookie", [])
        if len(cookies) != 1 or len(headers) > 1 or (headers and not csrf_valid):
            return False
        cookie = SimpleCookie()
        try:
            cookie.load(cookies[0])
            session = cookie.get(COOKIE)
            return bool(session and _equal(session.value, self.studio.cookie) and (csrf_valid or not post))
        except (ValueError, TypeError, CookieError):
            return False

    def _payload(self):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding", []) or len(lengths) != 1:
            raise ValueError("请求必须有唯一 Content-Length")
        length = int(lengths[0])
        if not 0 < length <= MAX_BODY or self.headers.get_content_type() != "application/json":
            raise ValueError("请求必须是最多 24MB 的 JSON")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("请求数据不完整")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("请求必须是 JSON 对象")
        return data

    def _GET(self, path, query):
        studio = self.studio
        if path in FILES or path in ORGANIZER_FILES:
            if path == "/":
                try:
                    studio._organizer_root(studio._context())
                except ValueError:
                    self._reply(302, extra=(("Location", "/console#need-material-root"),))
                    return
            root = ASSETS if path in FILES else ORGANIZER_ASSETS
            file = root / (FILES.get(path) or ORGANIZER_FILES[path])
            self._reply(200, file.read_bytes(), MIME[file.suffix])
        elif path == CONSOLE_PREFIX + "state":
            self._reply(200, studio.runtime() if query.get("runtime") == "1" else studio.state())
        elif path == CONSOLE_PREFIX + "events":
            self._reply(200, studio.events(query))
        elif path.startswith(("/console/runs/", "/console/report/")):
            body, mime, csp, extra = studio.report(path)
            self._reply(200, body, mime, csp=csp, extra=extra)
        elif path == "/image":
            body, mime, cache = studio.organizer_image(query)
            self._reply(200, body, mime, cache=cache)
        elif path.startswith("/api/") and not path.startswith(CONSOLE_PREFIX):
            self._reply(200, studio.organizer_request(path[5:], query, readonly=True))
        else:
            self._reply(403, {"error": "只允许工作台资源和受控路径"})

    def _POST(self, path, query):
        if not path.startswith("/api/") or query:
            raise ValueError("未知写入路径")
        data = self._payload()
        if path.startswith(CONSOLE_PREFIX):
            result = self.studio.action(path[len(CONSOLE_PREFIX):], data)
        else:
            action = ACTION_ALIASES.get(path[5:], path[5:])
            revision = data.get("expected_revision")
            if action in SINGLE_ITEM_WRITE_ACTIONS and (not isinstance(revision, str) or not revision.strip()):
                raise ValueError("单款写请求必须携带 expected_revision")
            result = self.studio.organizer_request(action, data, readonly=False)
        self._reply(200, result)

    def _handle(self, post=False):
        try:
            parts = urlsplit(self.path)
            if parts.scheme or parts.netloc or parts.fragment or not self._local_origin() or self.studio._closed.is_set():
                self._reply(403, {"error": "会话凭证或来源不合法"})
                return
            query = parse_qs(parts.query, keep_blank_values=True, max_num_fields=24)
            path = unquote(parts.path, errors="strict")
            self._organizer_api = path.startswith("/api/") and not path.startswith(CONSOLE_PREFIX)
            if not post and path == "/console" and "token" in query:
                if set(query) == {"token"} and len(query["token"]) == 1 and self.studio.redeem_ticket(query["token"][0], path):
                    self._reply(302, extra=(("Location", "/console"), ("Set-Cookie",
                        "{}={}; HttpOnly; SameSite=Strict; Path=/".format(COOKIE, self.studio.cookie))))
                else:
                    self._reply(403, {"error": "会话凭证或来源不合法"})
                return
            if not self._authenticated(post):
                self._reply(403, {"error": "会话凭证或来源不合法"})
                return
            if any(len(values) != 1 for values in query.values()):
                raise ValueError("查询参数不能重复")
            handle = self._POST if post else self._GET
            handle(path, {key: values[0] for key, values in query.items()})
        except (BrokenPipeError, ConnectionError):
            return
        except PermissionError as exc:
            self._reply(403, {"error": sanitize(str(exc))})
        except OrganizerConflict as exc:
            self._reply(409, {"error": sanitize(str(exc))})
        except TaskMaterialUnavailable as exc:
            self._reply(400, {"error": str(exc)})
        except TimeoutError:
            self._reply(504, {"error": "等待本地后台超时，请查看当前状态后再操作"})
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            self._reply(400, {"error": sanitize(str(exc))})
        except Exception as exc:
            self._reply(500, {"error": sanitize(str(exc))})

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle(post=True)
