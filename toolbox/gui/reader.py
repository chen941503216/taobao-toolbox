"""界面线程专用的只读查询；最近事件有上限，不回写运行快照。"""
import json

from toolbox.core.paths import is_real_workspace_db
from toolbox.engine.selection import fake_run_ids, project_modules_for_mode
from toolbox.state import StateStore
from toolbox.report.excel import relocated_report_paths


class GuiReader:
    def __init__(self, path, *, require_real=None):
        self.store = StateStore(path, readonly=True)
        self.store.connection.execute("PRAGMA busy_timeout=50")
        self.require_real = is_real_workspace_db(self.store.path) if require_real is None else bool(require_real)

    def snapshot(self):
        latest = self.store.connection.execute(
            "SELECT r.* FROM run_items r JOIN "
            "(SELECT item_id,MAX(rowid) rid FROM run_items GROUP BY item_id) last "
            "ON r.rowid=last.rid")
        tasks = self.store.list_tasks()
        raw_modules = self.store.list_modules()
        ignored = fake_run_ids(self.store) if self.require_real else frozenset()
        modules = project_modules_for_mode(raw_modules, ignored_run_ids=ignored)
        unresolved = self.store.unresolved_submissions()
        unknown_stage = self.store.unknown_stage_attentions()
        resolve_targets = self.store.resolve_targets(tasks, raw_modules, unresolved, unknown_stage=unknown_stage)
        return relocated_report_paths(self.store, {
            "tasks": tasks,
            "modules": modules,
            "latest": [self.store._unpack(row) for row in latest],
            "unresolved": unresolved,
            "unknown_stage": unknown_stage,
            "resolve_targets": resolve_targets,
            "ignored_run_ids": sorted(ignored),
        })

    def detail(self, item_id):
        events = []
        for row in self.store.connection.execute(
                "SELECT * FROM events WHERE item_id=? ORDER BY event_id DESC LIMIT 60", (item_id,)):
            event = dict(row)
            event.update(json.loads(event.pop("fields")))
            events.append(event)
        ignored = fake_run_ids(self.store) if self.require_real else frozenset()
        modules = project_modules_for_mode(self.store.list_modules(item_id), ignored_run_ids=ignored)
        return relocated_report_paths(self.store, {"modules": modules,
                "notes": self.store.list_notes(item_id), "events": events})

    def runs(self):
        runs = [self.store._unpack(row) for row in self.store.connection.execute(
            "SELECT * FROM runs ORDER BY rowid DESC LIMIT 100")]
        for row in runs:
            row["plan"] = json.loads(row["plan"])
            row.setdefault("driver", "fake")
            row.setdefault("shop_name", "")
            row.setdefault("report_path", str(self.store.path.parent / "runs" / row["run_id"] / "report.xlsx"))
        return relocated_report_paths(self.store, runs)

    def close(self):
        self.store.close()

    def run_result(self, run_id):
        """读取历史快照，供当前批次与历史报告使用同一结束说明。"""
        run = self.store.get_run(run_id)
        return relocated_report_paths(self.store, dict(run, reason=run.get("stopped_reason", ""),
                    items=self.store.list_run_items(run_id)))
