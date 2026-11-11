"""一个引擎线程持有写连接；GUI 使用 readonly=True 的独立连接。"""
import json
import re
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from toolbox.compat import sanitize
from toolbox.models import MODULE_ORDER, STATUS_LABELS, Task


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


class StateStore:
    """公开写方法仅供引擎/工作线程调用；sqlite 自身拒绝跨线程使用。"""

    def __init__(self, path, readonly=False):
        self.path = Path(path)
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
        if not isinstance(task.item_id, str) or not re.fullmatch(r"[0-9]+", task.item_id):
            raise ValueError("宝贝ID必须是纯数字字符串")
        now = timestamp()
        with self.connection:
            self.connection.execute(
                "INSERT INTO tasks VALUES(?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET material_dir=excluded.material_dir,note=excluded.note",
                (task.item_id, str(task.material_dir.expanduser().resolve()), sanitize(task.note), now))
            self.connection.executemany(
                "INSERT OR IGNORE INTO modules(item_id,module,status,updated_at) VALUES(?,?,'pending',?)",
                [(task.item_id, module, now) for module in MODULE_ORDER])

    def list_tasks(self):
        return [Task(row["item_id"], Path(row["material_dir"]), row["note"])
                for row in self.connection.execute("SELECT * FROM tasks ORDER BY rowid")]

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
        if changed:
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

    def list_run_modules(self, run_id):
        return [self._unpack(row) for row in self.connection.execute("SELECT * FROM run_modules WHERE run_id=? ORDER BY item_id,module", (run_id,))]

    def daily_count(self, day):
        """每日额度按实际开始的链接计数，重试同链接不重复计数。"""
        if hasattr(day, "isoformat"):
            day = day.isoformat()
        rows = self.connection.execute("SELECT fields FROM run_items WHERE substr(started_at,1,10)=?", (str(day)[:10],))
        # 不依赖可选 JSON1 扩展；已完成断点快照 counted=False 不占尝试名额。
        return sum(json.loads(row[0]).get("counted") is not False for row in rows)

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
