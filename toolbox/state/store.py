"""一个引擎线程持有写连接；GUI 使用 readonly=True 的独立连接。"""
import json
import re
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from toolbox.compat import sanitize
from toolbox.core.validation import DEFAULT_MIN_ITEM_ID_DIGITS, validate_item_id, validate_min_item_id_digits
from toolbox.models import MODULE_ORDER, STATUS_LABELS, Task, parse_expected_modules


def timestamp():
    return datetime.now().astimezone().isoformat()


def safe_data(value, redact_tables=True):
    """日志不接收凭证或表格原始值；沿用旧代码的文本脱敏。"""
    if isinstance(value, dict):
        result = {}
        for key, entry in value.items():
            name = str(key)
            lowered = name.lower()
            if re.search(r"cookie|token|password|passwd|pwd|secret|authorization|api.?key|session|credential|signature", lowered):
                result[name] = "***"
            elif redact_tables and lowered in {"rows", "headers", "table", "raw", "payload", "chart", "values"}:
                result[name] = "[原始内容未记录]"
            elif lowered in {"fingerprint", "screenshot_fingerprint", "content_fingerprint"}:
                # 机器比对字段不是日志文本，旧脱敏器会把长哈希误认为凭证。
                result[name] = entry
            elif lowered == "expected_modules" and isinstance(entry, dict):
                result[name] = {
                    module: fingerprint if module in MODULE_ORDER and isinstance(fingerprint, str)
                    and re.fullmatch(r"[0-9a-fA-F]{64}", fingerprint) else safe_data(fingerprint, redact_tables)
                    for module, fingerprint in entry.items()
                }
            elif lowered in {"baseline_path", "screenshot_path", "report_path"} and isinstance(entry, (str, Path)):
                # 证据路径需要能原样打开；不能把合法长路径误认为 base64 凭证。
                result[name] = str(entry)
            else:
                result[name] = safe_data(entry, redact_tables)
        return result
    if isinstance(value, (list, tuple)):
        return [safe_data(entry, redact_tables) for entry in value]
    if isinstance(value, Path):
        return sanitize(str(value))
    if isinstance(value, str):
        return sanitize(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return sanitize(str(value))


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


STAGE_UNKNOWN_ERROR_TYPES = frozenset(("captcha", "slider", "login_expired", "account_mismatch", "attention"))


class StateStore:
    """公开写方法仅供引擎/工作线程调用；sqlite 自身拒绝跨线程使用。"""

    def __init__(self, path, readonly=False, *, min_item_id_digits=DEFAULT_MIN_ITEM_ID_DIGITS):
        self.path = Path(path)
        self.min_item_id_digits = validate_min_item_id_digits(min_item_id_digits)
        self.readonly = readonly
        if readonly:
            self.connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(str(self.path))
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=5000")
        if not readonly:
            self.connection.execute("PRAGMA journal_mode=WAL")
            self._initialize()

    def _initialize(self):
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS tasks (
                item_id TEXT PRIMARY KEY, material_dir TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS archived_tasks (
                item_id TEXT PRIMARY KEY REFERENCES tasks(item_id), archived_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS modules (
                item_id TEXT NOT NULL REFERENCES tasks(item_id), module TEXT NOT NULL,
                status TEXT NOT NULL, fingerprint TEXT NOT NULL DEFAULT '',
                fields TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL,
                PRIMARY KEY(item_id, module)
            );
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL,
                finished_at TEXT, status TEXT NOT NULL, plan TEXT NOT NULL,
                fields TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS run_items (
                run_id TEXT NOT NULL REFERENCES runs(run_id),
                item_id TEXT NOT NULL REFERENCES tasks(item_id),
                status TEXT NOT NULL, started_at TEXT NOT NULL,
                fields TEXT NOT NULL DEFAULT '{}', PRIMARY KEY(run_id, item_id)
            );
            CREATE TABLE IF NOT EXISTS run_modules (
                run_id TEXT NOT NULL REFERENCES runs(run_id),
                item_id TEXT NOT NULL, module TEXT NOT NULL, status TEXT NOT NULL,
                fingerprint TEXT NOT NULL, fields TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL, PRIMARY KEY(run_id, item_id, module)
            );
            CREATE TABLE IF NOT EXISTS events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                time TEXT NOT NULL, run_id TEXT, item_id TEXT, module TEXT,
                action TEXT, result TEXT, screenshot_path TEXT,
                fields TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notes (
                note_id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT NOT NULL,
                item_id TEXT NOT NULL, module TEXT, run_id TEXT, text TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS submission_resolutions (
                run_id TEXT NOT NULL REFERENCES runs(run_id),
                item_id TEXT NOT NULL REFERENCES tasks(item_id),
                outcome TEXT NOT NULL, reason TEXT NOT NULL, resolved_at TEXT NOT NULL,
                PRIMARY KEY(run_id, item_id)
            );
            CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
                BEGIN SELECT RAISE(ABORT, '事件日志只允许追加'); END;
            CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
                BEGIN SELECT RAISE(ABORT, '事件日志只允许追加'); END;
            CREATE TRIGGER IF NOT EXISTS notes_no_update BEFORE UPDATE ON notes
                BEGIN SELECT RAISE(ABORT, '备注只允许追加'); END;
            CREATE TRIGGER IF NOT EXISTS notes_no_delete BEFORE DELETE ON notes
                BEGIN SELECT RAISE(ABORT, '备注只允许追加'); END;
            CREATE INDEX IF NOT EXISTS events_run ON events(run_id, event_id);
            CREATE INDEX IF NOT EXISTS run_items_day ON run_items(started_at);
            CREATE INDEX IF NOT EXISTS run_items_opened_day ON run_items(
                substr(COALESCE(json_extract(fields, '$.opened_at'), started_at), 1, 10)
            ) WHERE json_type(fields, '$.counted') = 'true';
        """)
        self.connection.commit()

    def _write(self):
        if self.readonly:
            raise PermissionError("只读状态连接不能写入；请把操作交给执行引擎的工作线程")

    @staticmethod
    def _module(module):
        if module not in MODULE_ORDER:
            raise ValueError("未知模块：{}".format(module))

    @staticmethod
    def _unpack(row):
        if row is None:
            return None
        result = dict(row)
        fields = json.loads(result.pop("fields", "{}"))
        # 固定身份和状态优先，调用方字段不能覆盖主键。
        return dict(fields, **result)

    def upsert_task(self, task):
        self._write()
        validate_item_id(task.item_id, self.min_item_id_digits)
        now = timestamp()
        with self.connection:
            self.connection.execute(
                "INSERT INTO tasks VALUES(?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET material_dir=excluded.material_dir,note=excluded.note",
                (task.item_id, str(task.material_dir.expanduser().resolve()), sanitize(task.note), now))
            self.connection.executemany(
                "INSERT OR IGNORE INTO modules(item_id,module,status,updated_at) VALUES(?,?,'pending',?)",
                [(task.item_id, module, now) for module in MODULE_ORDER])
            self.connection.execute("DELETE FROM archived_tasks WHERE item_id=?", (task.item_id,))

    def list_tasks(self, *, include_archived=False):
        # 旧数据库也允许直接用只读 CLI 查看；只读连接不能执行迁移。
        archived = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archived_tasks'").fetchone()
        sql = ("SELECT * FROM tasks WHERE item_id NOT IN (SELECT item_id FROM archived_tasks) ORDER BY rowid"
               if archived and not include_archived else "SELECT * FROM tasks ORDER BY rowid")
        return [Task(row["item_id"], Path(row["material_dir"]), row["note"])
                for row in self.connection.execute(sql)]

    def get_task(self, item_id):
        """仅查询活动任务；移除的任务保留审计历史，不可重新运行。"""
        archived = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archived_tasks'").fetchone()
        sql = "SELECT * FROM tasks WHERE item_id=?"
        if archived:
            sql += " AND item_id NOT IN (SELECT item_id FROM archived_tasks)"
        row = self.connection.execute(sql, (item_id,)).fetchone()
        return Task(row["item_id"], Path(row["material_dir"]), row["note"]) if row else None

    def remove_tasks(self, item_ids):
        """从当前任务列表移除，保留模块、运行、备注及审计历史；重新导入可恢复。"""
        self._write()
        item_ids = list(item_ids)
        active = {task.item_id for task in self.list_tasks()}
        if not item_ids or len(set(item_ids)) != len(item_ids) or set(item_ids) - active:
            raise ValueError("请选择不重复且已登记的任务")
        if set(item_ids).intersection(self.unresolved_submissions()):
            raise ValueError("存在未解决提交意图，必须先登记核查结论，不能删除任务绕过")
        if set(item_ids).intersection(self.unknown_stage_attentions()):
            raise ValueError("存在提交阶段未明的历史告警，必须先登记核查结论，不能删除任务绕过")
        now = timestamp()
        with self.connection:
            for item_id in item_ids:
                self.connection.execute("INSERT INTO archived_tasks VALUES(?,?)", (item_id, now))
                self.connection.execute(
                    "INSERT INTO events(time,item_id,action,result,fields) VALUES(?,?,?,?,?)",
                    (now, item_id, "remove_task", "archived", dump({"type": "remove_task", "message": "已从任务列表移除，历史记录保留"})))
        return len(item_ids)

    def get_module(self, item_id, module):
        self._module(module)
        row = self.connection.execute("SELECT * FROM modules WHERE item_id=? AND module=?", (item_id, module)).fetchone()
        return self._unpack(row) or {"item_id": item_id, "module": module, "status": "pending", "fingerprint": ""}

    def list_modules(self, item_id=None):
        if item_id is None:
            rows = self.connection.execute("SELECT * FROM modules ORDER BY item_id,module")
        else:
            rows = self.connection.execute("SELECT * FROM modules WHERE item_id=? ORDER BY module", (item_id,))
        return [self._unpack(row) for row in rows]

    def sync_fingerprint(self, item_id, module, fingerprint):
        self._write()
        prior = self.get_module(item_id, module)
        changed = prior["fingerprint"] != fingerprint
        if changed and prior["status"] != "attention":
            # 素材变化使旧结果失效；不影响同链接其他模块或历史运行快照。
            self.set_module(item_id, module, "pending", fingerprint=fingerprint,
                            reason="素材内容已变化，需要重新预检")
        return changed

    def set_module(self, item_id, module, status, run_id=None, **fields):
        self._write()
        self._module(module)
        if status not in STATUS_LABELS:
            raise ValueError("未知模块状态：{}".format(status))
        prior = self.get_module(item_id, module)
        fingerprint = fields.pop("fingerprint", prior["fingerprint"])
        updated_at = fields.pop("updated_at", timestamp())
        clean = safe_data(fields)
        with self.connection:
            self.connection.execute(
                "INSERT INTO modules VALUES(?,?,?,?,?,?) ON CONFLICT(item_id,module) DO UPDATE SET status=excluded.status,fingerprint=excluded.fingerprint,fields=excluded.fields,updated_at=excluded.updated_at",
                (item_id, module, status, fingerprint, dump(clean), updated_at))
            if run_id is not None:
                self.connection.execute(
                    "INSERT INTO run_modules VALUES(?,?,?,?,?,?,?) ON CONFLICT(run_id,item_id,module) DO UPDATE SET status=excluded.status,fingerprint=excluded.fingerprint,fields=excluded.fields,updated_at=excluded.updated_at",
                    (run_id, item_id, module, status, fingerprint, dump(clean), updated_at))

    def start_run(self, plan, started_at=None, **fields):
        self._write()
        from toolbox.engine.plan import checked_plan
        snapshot = checked_plan(plan)
        run_id = "run-" + uuid.uuid4().hex[:16]
        with self.connection:
            self.connection.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",
                                    (run_id, started_at or timestamp(), None, "running", dump(snapshot), dump(safe_data(fields))))
        return run_id

    def finish_run(self, run_id, finished_at=None, **fields):
        self._write()
        row = self.connection.execute("SELECT fields FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError("找不到运行记录：" + run_id)
        status = fields.pop("status", "finished")
        merged = dict(json.loads(row[0]), **safe_data(fields))
        with self.connection:
            self.connection.execute("UPDATE runs SET finished_at=?,status=?,fields=? WHERE run_id=?",
                                    (finished_at or timestamp(), status, dump(merged), run_id))

    def get_run(self, run_id):
        result = self._unpack(self.connection.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone())
        if result is not None:
            result["plan"] = json.loads(result["plan"])
        return result

    def list_runs(self):
        return [self.get_run(row[0]) for row in self.connection.execute("SELECT run_id FROM runs ORDER BY rowid")]

    def record_item(self, run_id, item_id, status, **fields):
        self._write()
        prior = self.connection.execute("SELECT * FROM run_items WHERE run_id=? AND item_id=?", (run_id, item_id)).fetchone()
        started_at = fields.pop("started_at", prior["started_at"] if prior else timestamp())
        merged = dict(json.loads(prior["fields"]) if prior else {}, **safe_data(fields))
        with self.connection:
            self.connection.execute(
                "INSERT INTO run_items VALUES(?,?,?,?,?) ON CONFLICT(run_id,item_id) DO UPDATE SET status=excluded.status,fields=excluded.fields",
                (run_id, item_id, status, started_at, dump(merged)))
            if prior is None:
                self.connection.execute(
                    "INSERT OR IGNORE INTO run_modules SELECT ?,item_id,module,status,fingerprint,fields,updated_at FROM modules WHERE item_id=?",
                    (run_id, item_id))

    def list_run_items(self, run_id):
        return [self._unpack(row) for row in self.connection.execute("SELECT * FROM run_items WHERE run_id=? ORDER BY rowid", (run_id,))]

    def get_run_item(self, run_id, item_id):
        return self._unpack(self.connection.execute(
            "SELECT * FROM run_items WHERE run_id=? AND item_id=?", (run_id, item_id)).fetchone())

    def latest_run_items(self):
        """按运行创建顺序取各链接最新快照；不以随机 run_id 或完成时序猜测。"""
        rows = self.connection.execute("""
            SELECT item.* FROM run_items AS item
            JOIN runs AS run ON run.run_id=item.run_id
            JOIN (SELECT ri.item_id, MAX(r.rowid) AS latest
                  FROM run_items AS ri JOIN runs AS r ON r.run_id=ri.run_id
                  GROUP BY ri.item_id) AS last
              ON last.item_id=item.item_id AND last.latest=run.rowid
            ORDER BY run.rowid,item.rowid
        """)
        return {row["item_id"]: self._unpack(row) for row in rows}

    def list_run_modules(self, run_id):
        return [self._unpack(row) for row in self.connection.execute("SELECT * FROM run_modules WHERE run_id=? ORDER BY item_id,module", (run_id,))]

    def daily_count(self, day):
        """每日额度只计成功打开编辑页的运行链接，重试不重复计数。"""
        if hasattr(day, "isoformat"):
            day = day.isoformat()
        # opened_at 可能跨过 started_at 的日期边界，必须沿用实际开页时间。
        # 部分索引只收 counted=true，SQL 内完成计数，不扫描/解析历史 JSON。
        return self.connection.execute("""
            SELECT COUNT(*) FROM run_items
            WHERE json_type(fields, '$.counted') = 'true'
              AND substr(COALESCE(json_extract(fields, '$.opened_at'), started_at), 1, 10)=?
        """, (str(day)[:10],)).fetchone()[0]

    def submission_history(self, item_id=None):
        """提交意图及独立人工结论；不改写原运行快照。"""
        sql = "SELECT * FROM run_items"
        args = ()
        if item_id is not None:
            sql += " WHERE item_id=?"
            args = (item_id,)
        rows = self.connection.execute(sql + " ORDER BY rowid", args)
        resolved = {(r[0], r[1]) for r in self.connection.execute(
            "SELECT run_id,item_id FROM submission_resolutions")}
        history = []
        for row in rows:
            item = self._unpack(row)
            if item.get("submission_started"):
                item["manually_resolved"] = (item["run_id"], item["item_id"]) in resolved
                history.append(item)
        return history

    def unresolved_submissions(self):
        return {item["item_id"]: item for item in self.submission_history()
                if not item.get("submission_resolved") and not item["manually_resolved"]}

    @staticmethod
    def _is_skip_placeholder(item):
        if item.get("unprocessed"):
            return True
        # 兼容旧版 _skip_attention() 落库后、_finish_item() 前中断留下的裸占位记录。
        return (
            item.get("status") == "attention"
            and item.get("counted") is False
            and item.get("submission_started") is None
            and not item.get("finished_at")
            and not item.get("error_type")
            and not item.get("reason")
            and not item.get("action")
            and item.get("attempts") is None
        )

    def unknown_stage_attentions(self):
        """最近非占位跳过运行记录中，缺少 submission_started 且尚未人工核销的历史告警。"""
        rows = self.connection.execute("""
            SELECT ri.* FROM run_items AS ri
            JOIN runs AS run ON run.run_id=ri.run_id
            ORDER BY run.rowid, ri.rowid
        """)
        resolved = {(r[0], r[1]) for r in self.connection.execute(
            "SELECT run_id,item_id FROM submission_resolutions")}
        last_real = {}
        for row in rows:
            item = self._unpack(row)
            if self._is_skip_placeholder(item):
                continue
            last_real[item["item_id"]] = item
        return {
            item_id: item
            for item_id, item in last_real.items()
            if (item.get("status") == "attention"
                and item.get("submission_started") is None
                and item.get("error_type") in STAGE_UNKNOWN_ERROR_TYPES
                and not item.get("submission_resolved")
                and (item["run_id"], item_id) not in resolved)
        }

    def resolve_target(self, item_id, *, unresolved_map=None, attention_modules=None, unknown_stage_map=None):
        """统一计算待人工登记的目标批次、完整涉及模块集合及是否允许登记 saved。"""
        unresolved = (self.unresolved_submissions() if unresolved_map is None else unresolved_map).get(item_id)
        unknown_stage = (self.unknown_stage_attentions() if unknown_stage_map is None else unknown_stage_map).get(item_id)
        if attention_modules is None:
            attention = [m for m in self.list_modules(item_id) if m["status"] == "attention"]
        else:
            attention = [m for m in attention_modules if m.get("status") == "attention"]
        if unresolved is None and unknown_stage is None and not attention:
            return None
        if unresolved is not None:
            modules, all_valid = parse_expected_modules(unresolved.get("expected_modules"))
            if not modules and attention:
                modules = [{"module": m["module"], "fingerprint": m.get("fingerprint", "")} for m in attention]
                can_save = False
            else:
                can_save = all_valid
            return {
                "run_id": unresolved["run_id"],
                "source_run_id": unresolved["run_id"],
                "modules": modules,
                "module_names": [m["module"] for m in modules],
                "can_save": can_save,
                "has_source": True,
                "stage_unknown": False,
            }
        if unknown_stage is not None:
            order_pos = {m: idx for idx, m in enumerate(MODULE_ORDER)}
            modules = [{"module": m["module"], "fingerprint": m.get("fingerprint", "")} for m in attention]
            modules.sort(key=lambda entry: order_pos.get(entry["module"], len(MODULE_ORDER)))
            return {
                "run_id": unknown_stage["run_id"],
                "source_run_id": unknown_stage["run_id"],
                "modules": modules,
                "module_names": [m["module"] for m in modules],
                "can_save": False,
                "has_source": False,
                "stage_unknown": True,
            }
        source = None
        history = self.submission_history(item_id)
        if history and not history[-1]["manually_resolved"]:
            candidate = history[-1]
            cand_modules, _ = parse_expected_modules(candidate.get("expected_modules"))
            expected_names = {m["module"] for m in cand_modules}
            if (expected_names
                    and {m["module"] for m in attention}.issubset(expected_names)
                    and all(m.get("source_run_id") == candidate["run_id"] for m in attention)):
                source = candidate
        if source is not None:
            actual_run_id = source["run_id"]
            modules, all_valid = parse_expected_modules(source.get("expected_modules"))
            if not modules and attention:
                modules = [{"module": m["module"], "fingerprint": m.get("fingerprint", "")} for m in attention]
                can_save = False
            else:
                can_save = all_valid
        else:
            raw_run_ids = [m.get("source_run_id") for m in attention]
            if attention and all(isinstance(rid, str) and bool(rid.strip()) for rid in raw_run_ids):
                unique_run_ids = {rid.strip() for rid in raw_run_ids}
                actual_run_id = next(iter(unique_run_ids)) if len(unique_run_ids) == 1 else None
            else:
                actual_run_id = None
            modules = [{"module": m["module"], "fingerprint": m.get("fingerprint", "")} for m in attention]
            can_save = False
        order_pos = {m: idx for idx, m in enumerate(MODULE_ORDER)}
        modules.sort(key=lambda entry: order_pos.get(entry["module"], len(MODULE_ORDER)))
        return {
            "run_id": actual_run_id,
            "source_run_id": source["run_id"] if source else None,
            "modules": modules,
            "module_names": [m["module"] for m in modules],
            "can_save": can_save,
            "has_source": source is not None,
            "stage_unknown": False,
        }

    def resolve_targets(self, tasks=None, modules=None, unresolved=None, unknown_stage=None):
        """批量构建快照内所有存在未解决提交、提交阶段未明告警或待人工模块的登记目标。"""
        unresolved_map = self.unresolved_submissions() if unresolved is None else unresolved
        unknown_stage_map = self.unknown_stage_attentions() if unknown_stage is None else unknown_stage
        all_modules = self.list_modules() if modules is None else modules
        attention_by_item = {}
        for row in all_modules:
            if row.get("status") == "attention":
                attention_by_item.setdefault(row.get("item_id", ""), []).append(row)
        item_ids = set(unresolved_map) | set(unknown_stage_map) | {iid for iid in attention_by_item if iid}
        if tasks is not None:
            known = {task.item_id if hasattr(task, "item_id") else task["item_id"] for task in tasks}
            item_ids &= known
        targets = {}
        for item_id in sorted(item_ids):
            target = self.resolve_target(
                item_id,
                unresolved_map=unresolved_map,
                attention_modules=attention_by_item.get(item_id, []),
                unknown_stage_map=unknown_stage_map,
            )
            if target is not None:
                targets[item_id] = target
        return targets

    def apply_manual_action(self, item_id, modules, action, reason, outcome=None, source_run_id=None):
        """引擎持运行锁调用；状态、人工结论和审计事件原子写入。"""
        self._write()
        now = timestamp()
        status = "done" if outcome == "saved" else "pending"
        event = safe_data(dict(type=action, item_id=item_id, reason=reason,
                               outcome=outcome, modules=modules, source_run_id=source_run_id))
        with self.connection:
            for module in modules:
                self._module(module["module"])
                fields = {"reason": reason, "action": action}
                if source_run_id is not None:
                    fields["source_run_id"] = source_run_id
                self.connection.execute(
                    "UPDATE modules SET status=?,fingerprint=?,fields=?,updated_at=? WHERE item_id=? AND module=?",
                    (status, module["fingerprint"], dump(safe_data(fields)),
                     now, item_id, module["module"]))
            if action == "resolve" and source_run_id is not None:
                self.connection.execute("INSERT INTO submission_resolutions VALUES(?,?,?,?,?)",
                                        (source_run_id, item_id, outcome, sanitize(reason), now))
            self.connection.execute(
                "INSERT INTO events(time,item_id,action,result,fields) VALUES(?,?,?,?,?)",
                (now, item_id, action, status, dump(event)))
        return dict(item_id=item_id, action=action, outcome=outcome, reason=sanitize(reason),
                    modules=[m["module"] for m in modules], source_run_id=source_run_id)

    def record_event(self, event):
        self._write()
        clean = safe_data(dict(event))
        when = clean.pop("time", None) or timestamp()
        values = [clean.get(key) for key in ("run_id", "item_id", "module", "action", "result", "screenshot_path")]
        # 结果允许普通结构数据，SQLite 索引列只存简单文本。
        values = [dump(value) if isinstance(value, (dict, list)) else value for value in values]
        with self.connection:
            cursor = self.connection.execute("INSERT INTO events(time,run_id,item_id,module,action,result,screenshot_path,fields) VALUES(?,?,?,?,?,?,?,?)",
                                             [when] + values + [dump(clean)])
        return cursor.lastrowid

    def list_events(self, run_id=None):
        if run_id is None:
            rows = self.connection.execute("SELECT * FROM events ORDER BY event_id")
        else:
            rows = self.connection.execute("SELECT * FROM events WHERE run_id=? ORDER BY event_id", (run_id,))
        result = []
        for row in rows:
            event = dict(row)
            event.update(json.loads(event.pop("fields")))
            result.append(event)
        return result

    def add_note(self, item_id, text, module=None, run_id=None):
        self._write()
        if module is not None:
            self._module(module)
        with self.connection:
            cursor = self.connection.execute("INSERT INTO notes(time,item_id,module,run_id,text) VALUES(?,?,?,?,?)",
                                             (timestamp(), item_id, module, run_id, sanitize(text)))
        return cursor.lastrowid

    def list_notes(self, item_id=None):
        if item_id is None:
            rows = self.connection.execute("SELECT * FROM notes ORDER BY note_id")
        else:
            rows = self.connection.execute("SELECT * FROM notes WHERE item_id=? ORDER BY note_id", (item_id,))
        return [dict(row) for row in rows]

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
