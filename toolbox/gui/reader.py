"""界面线程专用的只读查询；最近事件有上限，不回写运行快照。"""
import json

from toolbox.state import StateStore


class GuiReader:
    def __init__(self, path):
        self.store = StateStore(path, readonly=True)
        self.store.connection.execute("PRAGMA busy_timeout=50")

    def snapshot(self):
        latest = self.store.connection.execute(
            "SELECT r.* FROM run_items r JOIN "
            "(SELECT item_id,MAX(rowid) rid FROM run_items GROUP BY item_id) last "
            "ON r.rowid=last.rid")
        return {"tasks": self.store.list_tasks(), "modules": self.store.list_modules(),
                "latest": [self.store._unpack(row) for row in latest],
                "unresolved": self.store.unresolved_submissions()}

    def detail(self, item_id):
        events = []
        for row in self.store.connection.execute(
                "SELECT * FROM events WHERE item_id=? ORDER BY event_id DESC LIMIT 60", (item_id,)):
            event = dict(row)
            event.update(json.loads(event.pop("fields")))
            events.append(event)
        return {"modules": self.store.list_modules(item_id),
                "notes": self.store.list_notes(item_id), "events": events}

    def runs(self):
        runs = [self.store._unpack(row) for row in self.store.connection.execute(
            "SELECT * FROM runs ORDER BY rowid DESC LIMIT 100")]
        for row in runs:
            row["plan"] = json.loads(row["plan"])
            row.setdefault("report_path", str(self.store.path.parent / "runs" / row["run_id"] / "report.xlsx"))
        return runs

    def close(self):
        self.store.close()

    def run_result(self, run_id):
        """读取历史快照，供当前批次与历史报告使用同一结束说明。"""
        run = self.store.get_run(run_id)
        return dict(run, reason=run.get("stopped_reason", ""),
                    items=self.store.list_run_items(run_id))
