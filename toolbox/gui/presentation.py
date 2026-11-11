"""Tk 无关的界面投影和输入校验；不读写文件，不调用引擎。"""
import math
from collections.abc import Mapping

from toolbox.engine.plan import PlanError, checked_plan
from toolbox.models import MODULE_LABELS, MODULE_ORDER, STATUS_LABELS

MODE_LABELS = {"dry": "演练（不提交）", "confirm": "逐品确认", "auto": "自动"}
NO_ENTRY_LABELS = {"skip_note": "跳过并备注", "abort_item": "中止这个链接"}
FILTER_LABELS = {"all": "全部", "failed": "失败", "attention": "待人工", "unfinished": "未完成"}
STATUS_COLORS = {"pending": "#43546B", "no_material": "#667085", "invalid": "#B42318",
                 "done": "#067647", "failed": "#B42318", "skipped": "#667085", "attention": "#9A3412"}
PRECHECK_LABELS = {"ready": "可做", "no_material": "无素材", "invalid": "不合格"}
RESULT_LABELS = dict(STATUS_LABELS, dry="演练通过（未保存）", completed="批次结束",
                     stopped="已停止", running="运行中")
PRE_SUBMIT_KINDS = {"captcha", "slider", "login_expired", "account_mismatch", "attention"}
ATTENTION_HELP = (
    "登记核查结论：先核对上次提交的内容，再选择“已保存”或“未保存”。已保存会将上次提交涉及的模块记为完成；"
    "未保存会把它们退回待办。\n"
    "重置为待办：只重置所选模块，用于重新更换或强制重跑已完成模块。不会撤销已经保存的内容。"
    "上次提交结果未确认时，必须先登记核查结论。所有操作都要填写原因。\n"
    "提交前出现验证码、登录过期或账号不对：先处理现场，再重新运行，不需要登记核查结论或重置。"
    "本阶段为模拟模式，提示和保存结果均来自假驱动。"
)


def _get(value, name, default=None):
    return value.get(name, default) if isinstance(value, Mapping) else getattr(value, name, default)


def _module_index(modules):
    """接受 list_modules()，或模块名/宝贝ID 索引的字典。"""
    if isinstance(modules, Mapping):
        rows = []
        for key, value in modules.items():
            if isinstance(value, Mapping) and "status" in value:
                rows.append(dict(value, module=value.get("module", key)))
            elif isinstance(value, Mapping):
                rows.extend(dict(row, item_id=key, module=module)
                            for module, row in value.items())
    else:
        rows = modules or ()
    return {(row.get("item_id", ""), row["module"]): row for row in rows}


def _latest_index(latest_items):
    if isinstance(latest_items, Mapping):
        if "item_id" in latest_items:
            return {latest_items["item_id"]: latest_items}
        return latest_items
    # Store callers can pass records in historical order; the last record wins.
    return {row["item_id"]: row for row in latest_items or ()}


def _pre_submit_attention(latest):
    return (latest.get("status") == "attention" and not latest.get("submission_started")
            and latest.get("error_type") in PRE_SUBMIT_KINDS)


def task_row(task, modules, latest=None):
    """返回 Treeview 所需文字和行颜色标签；七个模块始终按固定顺序。"""
    item_id = _get(task, "item_id")
    index = _module_index(modules)
    latest = latest or {}
    states = {module: index.get((item_id, module), index.get(("", module), {})).get("status", "pending")
              for module in MODULE_ORDER}
    if "attention" in states.values() or _pre_submit_attention(latest):
        tag = "attention"
    elif any(status in ("failed", "invalid") for status in states.values()) or latest.get("status") in ("failed", "invalid"):
        tag = "failed"
    elif all(status in ("done", "no_material", "skipped") for status in states.values()):
        tag = "done" if "done" in states.values() else "skipped"
    else:
        tag = "pending"
    result = RESULT_LABELS.get(latest.get("status"), latest.get("status", "尚未运行"))
    if latest.get("reason"):
        result += "：" + str(latest["reason"])
    return {"item_id": item_id, "statuses": states, "tag": tag,
            "values": (item_id, _get(task, "note", "")) + tuple(STATUS_LABELS.get(states[m], states[m]) for m in MODULE_ORDER) + (result,)}


def filter_tasks(tasks, modules, latest_items=(), mode="all", unresolved=None):
    if mode not in FILTER_LABELS:
        raise ValueError("未知筛选条件：" + str(mode))
    latest = _latest_index(latest_items)
    unresolved = unresolved or {}
    output = []
    for task in tasks:
        item_id = _get(task, "item_id")
        row = task_row(task, modules, latest.get(item_id))
        states = row["statuses"].values()
        held = item_id in unresolved or "attention" in states or _pre_submit_attention(latest.get(item_id, {}))
        failed = any(s in ("failed", "invalid") for s in states) or latest.get(item_id, {}).get("status") in ("failed", "invalid")
        unfinished = held or any(s not in ("done", "no_material", "skipped") for s in states)
        if mode == "all" or {"failed": failed, "attention": held, "unfinished": unfinished}.get(mode):
            output.append(task)
    return output


def _number_text(number):
    return str(int(number)) if float(number).is_integer() else str(number)


def plan_to_form(plan):
    plan = checked_plan(plan)
    pacing = plan["pacing"]
    return {"name": plan["name"], "run_mode": plan["run_mode"], "no_entry": plan["no_entry"],
            "modules": {module: plan["modules"][module]["enabled"] for module in MODULE_ORDER},
            "max_attempts": str(plan["retry"]["max_attempts"]),
            "backoff_seconds": ", ".join(_number_text(n) for n in plan["retry"]["backoff_seconds"]),
            "gap_min": _number_text(pacing["gap_seconds"][0]), "gap_max": _number_text(pacing["gap_seconds"][1]),
            "batch_gap_min": _number_text(pacing["batch_gap_seconds"][0]), "batch_gap_max": _number_text(pacing["batch_gap_seconds"][1]),
            "items_per_batch": str(pacing["items_per_batch"]), "daily_limit": str(pacing["daily_limit"]),
            "stop_after_consecutive_failures": str(pacing["stop_after_consecutive_failures"])}


def form_to_plan(form, auto_confirmed=False, for_run=False):
    """方案编辑允许存自动模式；开始运行时必须另外明确勾选确认。"""
    errors = []
    module_values = form.get("modules", {})
    if not isinstance(module_values, Mapping):
        errors.append("请为七个模块分别勾选是否启用")
        module_values = {}

    def number(key, label, integer=False):
        value = form.get(key, "")
        try:
            if isinstance(value, bool):
                raise ValueError()
            parsed = int(value) if integer else float(value)
            if integer and str(value).strip() != str(parsed):
                raise ValueError()
            if not math.isfinite(parsed):
                raise ValueError()
            return parsed
        except (ValueError, TypeError, OverflowError):
            errors.append(label + ("必须填写整数" if integer else "必须填写有限数字"))
            return 0

    backoff = form.get("backoff_seconds", "")
    try:
        if not isinstance(backoff, str):
            raise ValueError()
        backoff_values = [float(value.strip()) for value in backoff.replace("，", ",").split(",")]
        if not backoff_values or any(not math.isfinite(value) for value in backoff_values):
            raise ValueError()
    except (ValueError, TypeError):
        errors.append("重试等待请填写逗号分隔的有限秒数，例如 20, 60")
        backoff_values = []
    plan = {"name": form.get("name", ""), "run_mode": form.get("run_mode", ""), "no_entry": form.get("no_entry", ""),
            "modules": {module: {"enabled": module_values.get(module)} for module in MODULE_ORDER},
            "retry": {"max_attempts": number("max_attempts", "最多尝试次数", True), "backoff_seconds": backoff_values},
            "pacing": {"gap_seconds": [number("gap_min", "链接最小间隔"), number("gap_max", "链接最大间隔")],
                       "batch_gap_seconds": [number("batch_gap_min", "批次最小间隔"), number("batch_gap_max", "批次最大间隔")],
                       "items_per_batch": number("items_per_batch", "每批数量", True),
                       "daily_limit": number("daily_limit", "每日上限", True),
                       "stop_after_consecutive_failures": number("stop_after_consecutive_failures", "连续失败停批阈值", True)}}
    if for_run and plan["run_mode"] == "auto" and auto_confirmed is not True:
        errors.append("自动运行前请勾选“我确认自动提交本次模拟更换”")
    if errors:
        raise PlanError(errors)
    return checked_plan(plan)


def precheck_rows(checks_by_id, plan):
    rows = []
    for item_id, checks in checks_by_id.items():
        for module in MODULE_ORDER:
            if not plan["modules"][module]["enabled"]:
                continue
            check = checks.get(module)
            status = _get(check, "status", "invalid")
            reasons = _get(check, "reasons", ["缺少预检结果，请重新预检"])
            rows.append({"item_id": item_id, "module": module, "status": status,
                         "values": (item_id, MODULE_LABELS[module], PRECHECK_LABELS.get(status, status), "；".join(reasons)),
                         "reason": "；".join(reasons), "files": [str(path) for path in _get(check, "files", [])]})
    return rows


def precheck_summary(checks_by_id, plan, module_states=(), unresolved=None):
    """汇总单位为链接；不合格、待人工、已完成均不能计入可运行。"""
    states = _module_index(module_states)
    unresolved = unresolved or {}
    summary = {"total": len(checks_by_id), "runnable": 0, "skipped": 0, "invalid": 0, "attention": 0, "done": 0}
    enabled = [m for m in MODULE_ORDER if plan["modules"][m]["enabled"]]
    for item_id, checks in checks_by_id.items():
        current = {m: states.get((item_id, m), {}) for m in enabled}
        if item_id in unresolved or any(current[m].get("status") == "attention" for m in enabled):
            summary["attention"] += 1
            summary["skipped"] += 1
        elif any(_get(checks.get(m), "status", "invalid") == "invalid" for m in enabled):
            summary["invalid"] += 1
        else:
            ready = [m for m in enabled if _get(checks.get(m), "status") == "ready"]
            remaining = [m for m in ready if current[m].get("status") != "done"
                         or current[m].get("fingerprint") != _get(checks[m], "fingerprint")]
            if remaining:
                summary["runnable"] += 1
            else:
                summary["skipped"] += 1
                if ready:
                    summary["done"] += 1
    return summary


def _current_count(summary, module):
    if not isinstance(summary, Mapping):
        return len(summary) if isinstance(summary, (tuple, list)) else None
    # Only recognize explicit counts or collections. A fake fingerprint/old-value
    # string does not reveal a count and must never be presented as one image.
    for key in ("count", "image_count", "material_count"):
        value = summary.get(key)
        if type(value) is int and value >= 0:
            return value
    names = ("videos",) if module == "video" else (("rows",) if module == "size_chart" else ("images", "files", "urls"))
    for key in names:
        if isinstance(summary.get(key), (list, tuple)):
            return len(summary[key])
    value = summary.get("value")
    if isinstance(value, (dict, list, tuple)):
        return _current_count(value, module)
    return None


def confirmation_text(evidence):
    lines = ["宝贝ID：" + str(evidence.get("item_id", "")), "模拟模式：不会操作真实店铺", ""]
    for row in evidence.get("modules", []):
        module = row.get("module")
        count = _current_count(row.get("current_summary"), module)
        unit = "个视频" if module == "video" else ("个素材文件" if module == "size_chart" else "张")
        new_count = row.get("material_count", len(row.get("material_files", [])))
        current = "{} {}".format(count, unit) if count is not None else "数量未知（假驱动未提供张数）"
        lines.append("{}：现有 {} → 换成 {} {}".format(MODULE_LABELS.get(module, str(module)), current, new_count, unit))
        lines.append("核对结果：" + ("一致" if row.get("verified") is True else "未通过，请跳过"))
        files = row.get("material_files", [])
        lines.append("文件：" + ("、".join(str(name) for name in files) if files else "未提供文件名"))
    lines.extend(["", "正式操作时，请同时看一眼浏览器里的编辑页；本阶段只模拟，不会打开浏览器。",
                  "“提交”保存本次模拟更换；“跳过”放弃本链接未保存的更换。"])
    return "\n".join(lines)


def attention_rows(tasks, modules, latest_items=(), unresolved=None):
    latest = _latest_index(latest_items)
    unresolved = unresolved or {}
    index = _module_index(modules)
    result = []
    for task in tasks:
        item_id = _get(task, "item_id")
        held = [index[(item_id, m)] for m in MODULE_ORDER
                if index.get((item_id, m), {}).get("status") == "attention"]
        current = latest.get(item_id, {})
        pending = unresolved.get(item_id)
        if not held and pending is None and not _pre_submit_attention(current):
            continue
        reason_rows = held or [pending or current]
        reasons = list(dict.fromkeys(str(row.get("reason", row.get("message", ""))) for row in reason_rows if row.get("reason") or row.get("message")))
        platform = list(dict.fromkeys(str(row["platform_text"]) for row in reason_rows if row.get("platform_text")))
        if not platform and current.get("platform_text"):
            platform = [str(current["platform_text"])]
        names = [row["module"] for row in held]
        if pending:
            names = [m for m in MODULE_ORDER if m in pending.get("expected_modules", {}) or m in names]
        is_pre_submit = not held and pending is None
        result.append({"item_id": item_id, "modules": names, "reason": "；".join(reasons),
                       "platform_text": "；".join(platform), "unresolved": pending is not None,
                       "pre_submit": is_pre_submit,
                       "guidance": ("提交前中止：处理现场后重新运行，无需登记结论或重置。" if is_pre_submit else
                                    "先核查上次提交结果，再登记已保存或未保存；未确认提交不能直接重置。" if pending is not None else
                                    "核查后登记结论，或将指定模块重置为待办。"),
                       "values": (item_id, "、".join(MODULE_LABELS[m] for m in names) or "链接级检查",
                                  "；".join(reasons), "；".join(platform))})
    return result


def validate_attention_action(action, item_id, reason, modules=(), outcome=None, unresolved=False):
    errors = []
    if not item_id:
        errors.append("请先选择一个链接")
    if not isinstance(reason, str) or not reason.strip():
        errors.append("请填写原因，说明核查依据或重置目的")
    if action == "resolve":
        if outcome not in ("saved", "not_saved"):
            errors.append("请选择已保存或未保存")
    elif action == "reset":
        if unresolved:
            errors.append("上次提交结果未确认，请先登记核查结论，不能直接重置")
        if not isinstance(modules, (list, tuple)) or not modules:
            errors.append("请至少选择一个要重置的模块")
        elif len(set(modules)) != len(modules) or any(m not in MODULE_ORDER for m in modules):
            errors.append("重置模块必须有效且不能重复")
    else:
        errors.append("未知人工操作")
    return errors
