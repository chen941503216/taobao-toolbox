"""报告读取运行快照，和 GUI 共享 report_data 的普通数据结果。"""
from collections import Counter
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill

from toolbox.models import MODULE_LABELS, STATUS_LABELS


def _category(status):
    return {"done": "成功", "failed": "失败", "invalid": "失败",
            "skipped": "跳过", "no_material": "跳过", "dry": "跳过",
            "attention": "待人工"}.get(status, "未完成")


def relocated_report_paths(store, value):
    """只映射模拟/默认真实店铺的旧证据副本，不重写审计或跨店猜测。"""
    parent = store.path.parent
    if parent.name == "fake":
        root = parent.parent
        from toolbox.gui.data_layout import relocated_legacy_path as project
    elif parent.name == "default" and parent.parent.name == "shops" and parent.parent.parent.name == "real":
        root = parent.parent.parent.parent
        from toolbox.gui.data_layout import relocated_real_legacy_path as project
    else:
        return value
    if isinstance(value, dict):
        return {key: (project(root, entry)
                      if key in {"report_path", "baseline_path", "screenshot_path"}
                      and isinstance(entry, str) else relocated_report_paths(store, entry))
                for key, entry in value.items()}
    if isinstance(value, list):
        return [relocated_report_paths(store, entry) for entry in value]
    return value


def report_data(store, run_id):
    run = store.get_run(run_id)
    if run is None:
        raise ValueError("找不到运行记录：" + run_id)
    details = [row for row in store.list_run_modules(run_id)
               if run["plan"]["modules"][row["module"]]["enabled"]]
    items = store.list_run_items(run_id)
    failures = [row for row in details if row["status"] in ("failed", "invalid", "attention")]
    failed_items = {row["item_id"] for row in failures}
    # 打开链接、检查登录等失败没有模块归属，仍须出现在失败页。
    for item in items:
        if item["status"] in ("failed", "invalid", "attention") and (
                item["item_id"] not in failed_items or item.get("unprocessed")):
            failures.append(dict(item, module="", attempt=item.get("attempts", ""),
                                 updated_at=item.get("finished_at", item["started_at"])))
    return relocated_report_paths(store, {"run": run, "items": items, "details": details,
            "failures": failures,
            "item_counts": dict(Counter(_category(row["status"]) for row in items)),
            "module_counts": dict(Counter(_category(row["status"]) for row in details))})


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "；".join(str(entry) for entry in value)
    return str(value)


def _append(sheet, values):
    sheet.append([ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value for value in values])
    # 来自平台或用户的字段绝不能成为 Excel 公式。
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"


def export_report(store, run_id, path):
    return export_report_data(report_data(store, run_id), path)


def export_report_data(data, path):
    from toolbox.report.baseline import _baseline_data
    from toolbox.report.artifacts import atomic_target
    data = _baseline_data(data)
    run = data["run"]
    run_id = run["run_id"]
    workbook = Workbook()
    summary = workbook.active
    summary.title = "汇总"
    _append(summary, ["项目", "值"])
    for key, value in (("运行编号", run_id), ("方案", run["plan"]["name"]),
                       ("数据模式", "真实" if run.get("driver") == "real" else "模拟"),
                       ("店铺名", run.get("shop_name") or "未确认"),
                       ("运行模式", {"dry": "演练（不提交）", "confirm": "逐品确认", "auto": "自动"}[run["plan"]["run_mode"]]),
                       ("开始时间", run["started_at"]), ("结束时间", run.get("finished_at", "")),
                       ("耗时（秒）", run.get("elapsed_seconds", "")),
                       ("出现验证次数", run.get("verification_count", 0)),
                       ("停止原因", run.get("stopped_reason", ""))):
        _append(summary, [key, value])
    for category in ("成功", "失败", "跳过", "待人工", "未完成"):
        _append(summary, ["链接·" + category, data["item_counts"].get(category, 0)])
        _append(summary, ["模块·" + category, data["module_counts"].get(category, 0)])
    headers = ["宝贝ID", "模块", "状态", "原因", "动作", "错误类型", "平台原文", "截图路径", "留底路径", "尝试次数", "时间"]
    detail = workbook.create_sheet("明细")
    failures = workbook.create_sheet("失败")
    for sheet, rows in ((detail, data["details"]), (failures, data["failures"])):
        _append(sheet, headers)
        for row in rows:
            _append(sheet, [row["item_id"], MODULE_LABELS.get(row["module"], "链接级检查"), STATUS_LABELS[row["status"]],
                            _text(row.get("reason", row.get("error", ""))), _text(row.get("action")),
                            _text(row.get("error_type")), _text(row.get("platform_text")),
                            _text(row.get("screenshot_path")), _text(row.get("baseline_path")),
                            row.get("attempt", ""), row.get("updated_at", "")])
    for sheet in workbook:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="24475C")
        for column in sheet.columns:
            width = max(len(str(cell.value or "")) for cell in column)
            sheet.column_dimensions[column[0].column_letter].width = min(max(width + 4, 14), 65)
    target = Path(path)
    try:
        with atomic_target(target) as temporary:
            workbook.save(temporary)
    finally:
        workbook.close()
    return target
