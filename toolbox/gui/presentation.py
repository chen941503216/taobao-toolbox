"""Tk 无关的界面投影和输入校验；不读写文件，不调用引擎。"""
import math
from datetime import datetime
import re
from collections.abc import Mapping

from toolbox.engine.driver import ATTENTION_KINDS
from toolbox.engine.plan import PlanError, checked_plan, default_plan
from toolbox.models import MODULE_LABELS, MODULE_ORDER, STATUS_LABELS, parse_expected_modules

MODE_LABELS = {"dry": "演练（不提交）", "confirm": "逐品确认", "auto": "自动"}
NO_ENTRY_LABELS = {"skip_note": "跳过并备注", "abort_item": "中止这个链接"}
SMART_DISCOUNT_LABELS = {"decline": "放弃机会（默认）", "enable": "开启（需本人同意平台协议）"}
FILTER_LABELS = {"all": "全部", "failed": "失败", "attention": "待人工", "unfinished": "未完成"}
STATUS_COLORS = {"pending": "#43546B", "no_material": "#667085", "invalid": "#B42318",
                 "done": "#067647", "failed": "#B42318", "skipped": "#667085", "attention": "#9A3412"}
PRECHECK_LABELS = {"ready": "可做", "no_material": "无素材", "invalid": "不合格"}
RESULT_LABELS = dict(STATUS_LABELS, dry="演练通过（未保存）", completed="批次结束",
                     stopped="已停止", running="运行中")
STAGE_UNKNOWN_KINDS = set(ATTENTION_KINDS)
PRE_SUBMIT_KINDS = set(ATTENTION_KINDS) | {"mandatory_fields"}
ATTENTION_HELP = (
    "登记核查结论：先核对上次提交的内容，再选择“已保存”或“未保存”。已保存会将上次提交涉及的模块记为完成；"
    "未保存会把它们退回待办。\n"
    "重置为待办：只重置所选模块，用于重新更换或强制重跑已完成模块。不会撤销已经保存的内容。"
    "上次提交结果未确认时，必须先登记核查结论。所有操作都要填写原因。\n"
    "提交前出现验证码、登录过期或账号不对：先处理现场，再重新运行，不需要登记核查结论或重置。"
    "本阶段为模拟模式，提示和保存结果均来自假驱动。"
)


EVENT_LABELS = {
    "ready": "已准备好", "closed": "服务已关闭", "run_started": "本批开始",
    "item_start": "开始处理链接", "item_skipped": "跳过链接",
    "module_start": "开始处理模块", "module_result": "模块结果",
    "waiting": "正在等待", "wait_start": "开始等待", "wait_end": "等待结束",
    "paused": "已暂停", "resumed": "已继续", "attention": "需要人工",
    "save_unknown": "保存结果待核查", "close_failed": "关闭编辑页失败",
    "batch_end": "本批结束", "run_finished": "本批结束", "batch_interrupted": "本批执行中断",
    "report_warning": "报告生成提示", "visual_report_warning": "画报生成提示",
    "confirmation": "等待逐品确认", "confirmation_closed": "逐品确认已结束",
    "callback_error": "界面通知未送达", "resolve": "已登记核查结论",
    "reset": "已重置为待办", "remove_task": "已移出任务列表",
    "selfcheck_confirmation": "等待确认自检", "browser_status": "浏览器状态",
    "shop_confirmed": "已确认店铺",
}
ACTION_LABELS = {
    "precheck": "检查素材", "open": "打开编辑页", "check_page": "检查页面",
    "read_current": "读取现有内容", "material_recheck": "重新检查素材",
    "delete": "删除旧内容", "add": "添加新素材", "verify": "核对更换内容",
    "confirm": "逐品确认", "submit": "提交更换", "confirm_saved": "确认保存结果",
    "close": "关闭编辑页", "readback": "回读核对", "recovery": "恢复未确认的提交记录",
    "startup_buffer": "首条链接启动缓冲", "item_gap": "链接间隔", "batch_gap": "批次间隔",
    "retry_backoff": "重试等待",
    "paused": "暂停等待", "resolve": "登记核查结论", "reset": "重置为待办",
    "remove_task": "移出任务列表",
}
DISPLAY_STATUS_LABELS = dict(RESULT_LABELS, paused="已暂停", waiting="等待中", unknown="结果待核查",
                             ready="可做", saved="已保存", not_saved="未保存", archived="已移出列表")


def format_time(value):
    """只投影时分秒；缺失或无效时间不把原始数据漏进界面。"""
    if isinstance(value, datetime):
        return value.strftime("%H:%M:%S")
    if not isinstance(value, str) or not value:
        return ""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%H:%M:%S")
    except ValueError:
        match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?", value)
        if match and int(match[1]) < 24 and int(match[2]) < 60 and int(match[3]) < 60:
            return value[:8]
        return ""


def status_text(value):
    return DISPLAY_STATUS_LABELS.get(value, "状态待确认") if isinstance(value, str) else "状态待确认"


def action_text(value):
    return ACTION_LABELS.get(value, "其他操作") if isinstance(value, str) else "其他操作"


def _readable_message(value):
    """保留原因原文，仅转换嵌在原因中的已知内部动作/状态词。"""
    if not isinstance(value, str):
        return ""
    labels = dict(DISPLAY_STATUS_LABELS, **ACTION_LABELS)
    return re.sub(r"[A-Za-z_][A-Za-z_0-9]*", lambda match: labels.get(match[0], match[0]), value)


def batch_result_text(result):
    """以链接结果计数，不能用引擎汇总 failed 推断整批失败。"""
    counts = {}
    for row in result.get("items", []):
        status = row.get("status")
        key = "attention_unprocessed" if status == "attention" and row.get("unprocessed") else status
        counts[key] = counts.get(key, 0) + 1
    labels = {
        "done": "完成", "dry": "演练通过（未提交）", "invalid": "素材不合格未处理",
        "failed": "处理失败", "attention": "需要人工核查", "attention_unprocessed": "待人工未处理",
        "skipped": "已跳过", "no_material": "无素材未处理", "pending": "待办未完成",
    }
    parts = ["{} {} 个".format(label, counts[key]) for key, label in labels.items() if counts.get(key)]
    unknown_count = sum(count for key, count in counts.items() if key not in labels)
    if unknown_count:
        parts.append("结果待确认 {} 个".format(unknown_count))
    reason = _readable_message(result.get("reason") or result.get("stopped_reason", ""))
    if result.get("status") == "running":
        prefix = "本批尚无结束记录"
    elif result.get("status") in ("attention", "stopped"):
        reason = reason or ("需要人工核查" if result.get("status") == "attention" else "已请求停止")
        prefix = "本批中途停止（{}）".format(reason)
    else:
        prefix = "本批结束"
        if reason:
            parts.append("说明：" + reason)
    return prefix + "：" + ("；".join(parts) if parts else "没有处理链接") + "。"


def run_status_text(event):
    """返回需更新的底部状态；普通模块事件不盖掉暂停或人工提示。"""
    kind = event.get("type")
    if kind == "run_finished" and isinstance(event.get("result"), Mapping):
        return batch_result_text(event["result"])
    if kind in ("attention", "save_unknown", "close_failed"):
        reason = _readable_message(event.get("message") or event.get("reason", ""))
        label = {"attention": "需要人工处理", "save_unknown": "保存结果待核查",
                 "close_failed": "关闭编辑页失败"}[kind]
        return label + ("：" + reason if reason else "，请查看运行提示。")
    return {
        "run_started": "本批模拟运行已开始。", "paused": "已暂停，等待继续。",
        "resumed": "已继续模拟运行。", "confirmation": "等待逐品确认，请核对后提交或跳过。",
        "wait_start": "正在等待{}。".format(action_text(event.get("action"))),
        "wait_end": "等待结束，准备继续处理。", "batch_end": "本批处理已结束，正在整理报告。",
    }.get(kind)


def event_text(event):
    """实时事件和持久事件共用中文投影，不输出结构化结果或内部标识。"""
    kind = event.get("type")
    prefix = [format_time(event.get("time")), str(event.get("item_id") or "")]
    if kind == "run_finished" and isinstance(event.get("result"), Mapping):
        return "  ".join(part for part in prefix + [batch_result_text(event["result"])] if part)
    label = EVENT_LABELS.get(kind, "其他运行记录")
    if kind == "batch_end" and event.get("result") in ("attention", "stopped"):
        label = "本批中途停止"
    module = event.get("module")
    if module:
        name = MODULE_LABELS.get(module, "相关模块")
        if kind == "module_start":
            label = "开始处理" + name
        elif kind == "module_result":
            label = name + "的结果"
        else:
            label = name + " · " + label
    details = []
    action = event.get("action")
    if action and kind not in ("paused", "resumed"):
        details.append(action_text(action))
    raw_message = event.get("message") or event.get("reason")
    message = _readable_message(raw_message)
    # 等待事件 reason 与 action 相同；保留一份中文动作即可。
    if message and message not in details:
        details.append(message)
    result = event.get("result")
    if result and not isinstance(result, (dict, list)):
        state = status_text(result)
        # batch_end 的 failed 可能只表示部分素材不合格，不在结束前再制造“整批失败”。
        if (kind != "batch_end" and not (kind == "wait_end" and result == "completed")
                and state != label and state not in details):
            details.append(state)
    if kind == "wait_start" and isinstance(event.get("total_seconds"), (int, float)):
        details.append("{} 秒".format(_number_text(event["total_seconds"])))
    return "  ".join(part for part in prefix + [label, "；".join(details)] if part)


class EventLogFormatter:
    """短暂合并同链接预检的无素材模块；只保存待合并组，不保存全部日志。"""

    def __init__(self):
        self._pending = None
        self._modules = []

    def flush(self):
        if self._pending is None:
            return []
        event = self._pending
        text = "  ".join(part for part in (
            format_time(event.get("time")), str(event.get("item_id") or ""),
            "无素材跳过：" + "、".join(self._modules)) if part)
        self._pending = None
        self._modules = []
        return [text]

    def feed(self, event):
        kind = event.get("type")
        lines = []
        is_empty = kind == "module_result" and event.get("result") == "no_material"
        same_item = self._pending is not None and all(
            event.get(key) == self._pending.get(key) for key in ("run_id", "item_id"))
        # 不合格项可能夹在无素材项中间；等预检结束再输出合并行。
        precheck_result = kind == "module_result" and event.get("action") == "precheck"
        if self._pending is not None and (not same_item or not (is_empty or precheck_result)):
            lines.extend(self.flush())
        if is_empty:
            if self._pending is None:
                self._pending = dict(event)
            label = MODULE_LABELS.get(event.get("module"), "相关模块")
            if label not in self._modules:
                self._modules.append(label)
        elif kind != "waiting":  # 倒计时由专用控件更新，不刷日志。
            lines.append(event_text(event))
        return lines


def recent_event_lines(events):
    """输入为只读详情的倒序事件；合并后仍按最新记录在前呈现。"""
    formatter = EventLogFormatter()
    lines = []
    for event in reversed(events):
        lines.extend(formatter.feed(event))
    lines.extend(formatter.flush())
    return list(reversed(lines))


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
    return (isinstance(latest, Mapping) and latest.get("status") == "attention"
            and latest.get("submission_started") is False
            and latest.get("error_type") in PRE_SUBMIT_KINDS)


def _unknown_stage_attention(latest):
    return (isinstance(latest, Mapping) and latest.get("status") == "attention"
            and latest.get("submission_started") is None
            and latest.get("error_type") in STAGE_UNKNOWN_KINDS)


def _display_module_status(record, ignored_run_ids):
    status = record.get("status", "pending")
    if ignored_run_ids and status == "done" and record.get("source_run_id") in ignored_run_ids:
        return "pending"
    return status


def task_row(task, modules, latest=None, *, stage_unknown=None, ignored_run_ids=()):
    """返回 Treeview 所需文字和行颜色标签；七个模块始终按固定顺序。"""
    item_id = _get(task, "item_id")
    index = _module_index(modules)
    latest = latest or {}
    ignored = frozenset(ignored_run_ids or ())
    states = {module: _display_module_status(index.get((item_id, module), index.get(("", module), {})), ignored)
              for module in MODULE_ORDER}
    latest_unknown = _unknown_stage_attention(latest) if stage_unknown is None else bool(stage_unknown)
    if "attention" in states.values() or _pre_submit_attention(latest) or latest_unknown:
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
    if ignored and latest.get("run_id") in ignored:
        result = "历史模拟（真实待跑）· " + result
    return {"item_id": item_id, "statuses": states, "tag": tag,
            "values": (item_id, _get(task, "note", "")) + tuple(STATUS_LABELS.get(states[m], states[m]) for m in MODULE_ORDER) + (result,)}


def filter_tasks(tasks, modules, latest_items=(), mode="all", unresolved=None, unknown_stage=None, *, ignored_run_ids=()):
    if mode not in FILTER_LABELS:
        raise ValueError("未知筛选条件：" + str(mode))
    latest = _latest_index(latest_items)
    unresolved = unresolved or {}
    unknown_stage_explicit = unknown_stage is not None
    unknown_stage_map = unknown_stage or {}
    output = []
    for task in tasks:
        item_id = _get(task, "item_id")
        current_latest = latest.get(item_id, {})
        is_unknown_stage = (item_id in unknown_stage_map) if unknown_stage_explicit else _unknown_stage_attention(current_latest)
        row = task_row(task, modules, current_latest, stage_unknown=is_unknown_stage, ignored_run_ids=ignored_run_ids)
        states = row["statuses"].values()
        held = (item_id in unresolved or is_unknown_stage or "attention" in states
                or _pre_submit_attention(current_latest))
        failed = any(s in ("failed", "invalid") for s in states) or latest.get(item_id, {}).get("status") in ("failed", "invalid")
        unfinished = held or any(s not in ("done", "no_material", "skipped") for s in states)
        if mode == "all" or {"failed": failed, "attention": held, "unfinished": unfinished}.get(mode):
            output.append(task)
    return output


def _folder_name(path):
    """同一份导入记录在 Windows/macOS 查看时都只显示末级目录名。"""
    return str(path).rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1]


def import_result_text(result):
    """合并扫描返回的目录列表和原因；保留表格行号等独立错误。"""
    count = result.get("imported", result.get("count", len(result.get("tasks", []))))
    folders = {str(path): [] for path in result.get("unrecognized", [])}
    other_errors = []
    for value in result.get("errors", []):
        error = str(value)
        # 这个固定前缀来自 scan_root；不按文件夹短名匹配，以免同名误合并。
        if error.startswith("目录 ") and " 无法识别：" in error:
            path, reason = error[3:].rsplit(" 无法识别：", 1)
            reasons = folders.setdefault(path, [])
            if reason not in reasons:
                reasons.append(reason)
        elif " 重复，相关任务均未导入：" in error and error.startswith("宝贝ID "):
            reason, paths = error.split("，相关任务均未导入：", 1)
            names = "、".join(_folder_name(path) for path in paths.split("、"))
            other_errors.append("{}：{}。请为每个宝贝ID只保留一个素材文件夹后重新导入。".format(names, reason))
        elif " 行素材目录不存在：" in error and error.startswith("第 "):
            reason, path = error.split("：", 1)
            other_errors.append("{}：{}。请修正这一行的素材目录后重新导入。".format(_folder_name(path), reason))
        elif error.startswith("素材根目录不存在或不是目录："):
            other_errors.append("{}：素材根目录不存在或不是目录。请重新选择素材根目录。".format(_folder_name(error.split("：", 1)[1])))
        else:
            other_errors.append(error)
    heading = "已登记 {} 个任务；{} 个文件夹没识别。".format(count, len(folders))
    if other_errors:
        heading += "另有 {} 项导入问题。".format(len(other_errors))
    lines = [heading]
    for path, reasons in folders.items():
        reason = "；".join(reasons) if reasons else "文件夹名称无法识别"
        lines.append("{}：{}。请把文件夹改名为 宝贝ID_备注（使用商品链接中的纯数字宝贝ID），再重新扫描。".format(_folder_name(path), reason))
    lines.extend(other_errors)
    return "\n".join(lines)


PACING_WARNING = "低于默认节奏，在真实店铺运行容易触发验证"
PACING_FIELDS = ("gap_min", "gap_max", "batch_gap_min", "batch_gap_max")


def pacing_warnings(form):
    """编辑时只提醒低于默认的间隔；不代替方案校验或改变模拟运行。"""
    pacing = default_plan()["pacing"]
    thresholds = dict(zip(PACING_FIELDS, pacing["gap_seconds"] + pacing["batch_gap_seconds"]))
    warnings = {}
    for key, threshold in thresholds.items():
        try:
            value = float(form.get(key, ""))
        except (ValueError, TypeError, OverflowError):
            continue
        if math.isfinite(value) and value < threshold:
            warnings[key] = PACING_WARNING
    return warnings


def _number_text(number):
    return str(int(number)) if float(number).is_integer() else str(number)


def plan_to_form(plan):
    plan = checked_plan(plan)
    pacing = plan["pacing"]
    return {"name": plan["name"], "run_mode": plan["run_mode"], "no_entry": plan["no_entry"],
            "smart_discount": plan["smart_discount"],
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
            "smart_discount": form.get("smart_discount", "decline"),
            "modules": {module: {"enabled": module_values.get(module)} for module in MODULE_ORDER},
            "retry": {"max_attempts": number("max_attempts", "最多尝试次数", True), "backoff_seconds": backoff_values},
            "pacing": {"gap_seconds": [number("gap_min", "链接最小间隔"), number("gap_max", "链接最大间隔")],
                       "batch_gap_seconds": [number("batch_gap_min", "批次最小间隔"), number("batch_gap_max", "批次最大间隔")],
                       "items_per_batch": number("items_per_batch", "每批数量", True),
                       "daily_limit": number("daily_limit", "每日上限", True),
                       "stop_after_consecutive_failures": number("stop_after_consecutive_failures", "连续失败停批阈值", True)}}
    if for_run and plan["run_mode"] == "auto" and auto_confirmed is not True:
        errors.append("自动运行前请勾选“我确认使用自动模式”")
    if errors:
        raise PlanError(errors)
    return checked_plan(plan)


PRECHECK_FILTER_LABELS = {
    "all": "全部", "invalid": "只看不合格", "skipped": "只看会跳过", "runnable": "只看可以跑",
}


def _precheck_invalid_reason(rows):
    """给出阻止整链接运行的模块、原始原因和可执行的下一步。"""
    messages = []
    for row in rows:
        if row.get("status") != "invalid":
            continue
        module = row.get("module")
        label = MODULE_LABELS.get(module, "该模块")
        reason = "；".join(str(value) for value in row.get("reasons", [])) or "缺少有效预检结果"
        if module == "size_chart":
            unreviewed = any(text in reason for text in ("没有审核结果", "尚未审核", "未审核通过"))
            title = label + ("还没审核" if unreviewed else "不合格")
            # 原因全文保留在模块子行，父行优先露出下一步操作。
            detail = "" if unreviewed else reason + "；"
            messages.append("{}：{}先到任务页审核尺码表，或在方案里取消勾选{}".format(title, detail, label))
        else:
            messages.append("{}不合格：{}；请按原因修正该模块素材后重新预检，或在方案里取消勾选{}".format(label, reason, label))
    return "；".join(messages) or "缺少不合格模块明细，请重新预检"


def precheck_groups(result, mode="all"):
    """将服务预检结果投影为两层树；筛选仅影响展示，不更改运行范围。"""
    if mode not in PRECHECK_FILTER_LABELS:
        raise ValueError("请选择有效的预检筛选条件")
    notes = {identity[0]: identity[2] for identity in result.get("identities", [])}
    enabled = result.get("plan", {}).get("modules")
    rows_by_id = {}
    for row in result.get("rows", []):
        if enabled is not None and not enabled.get(row.get("module"), {}).get("enabled"):
            continue
        rows_by_id.setdefault(row["item_id"], []).append(row)
    labels = {"runnable": "可以跑", "skipped": "会跳过", "invalid": "不合格"}
    groups = []
    for item in result.get("items", []):
        status = item["status"]
        if mode != "all" and status != mode:
            continue
        rows = rows_by_id.get(item["item_id"], [])
        reason = _precheck_invalid_reason(rows) if status == "invalid" else item.get("reason", "")
        children = []
        for row in rows:
            detail = "；".join(str(value) for value in row.get("reasons", []))
            files = [str(path).replace("\\", "/").rsplit("/", 1)[-1] for path in row.get("files", [])]
            if files:
                detail += ("；" if detail else "") + "文件：" + "、".join(files)
            children.append({"module": row["module"], "text": MODULE_LABELS.get(row["module"], "模块"),
                             "values": ("", PRECHECK_LABELS.get(row["status"], "结果待确认"), detail),
                             "tag": "done" if row["status"] == "ready" else row["status"]})
        groups.append({"item_id": item["item_id"], "text": item["item_id"], "status": status,
                       "values": (notes.get(item["item_id"], ""), labels.get(status, "结果待确认"), reason),
                       "open": status in ("invalid", "skipped"),
                       "tag": "done" if status == "runnable" else status, "children": children})
    return groups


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


def precheck_summary(checks_by_id, plan, module_states=(), unresolved=None, *, ignored_run_ids=()):
    """汇总单位为链接；不合格、待人工、已完成均不能计入可运行。"""
    states = _module_index(module_states)
    unresolved = unresolved or {}
    ignored = frozenset(ignored_run_ids or ())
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
            remaining = [m for m in ready if _display_module_status(current[m], ignored) != "done"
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
    real = evidence.get("driver") == "real"
    identity = ("真实模式 · 店铺：" + str(evidence.get("shop_name") or "未读到店铺名")) if real else "模拟模式：不会操作真实店铺"
    lines = ["宝贝ID：" + str(evidence.get("item_id", "")), identity, ""]
    lines.append("店铺智能优惠：" + SMART_DISCOUNT_LABELS.get(evidence.get("smart_discount", "decline"), "未知，请跳过"))
    if evidence.get("smart_discount") == "enable":
        lines.append("开启需本人在千牛查看并同意平台活动协议；软件只核验已选状态。")
    for row in evidence.get("modules", []):
        module = row.get("module")
        count = _current_count(row.get("current_summary"), module)
        unit = "个视频" if module == "video" else (("行" if real else "个素材文件") if module == "size_chart" else "张")
        new_count = row.get("material_count", len(row.get("material_files", [])))
        current = "{} {}".format(count, unit) if count is not None else ("数量未知，请看浏览器" if real else "数量未知（假驱动未提供张数）")
        if real and module == "size_chart":
            lines.append("{}：现有 {} → 换成下方完整表格".format(MODULE_LABELS[module], current))
        else:
            lines.append("{}：现有 {} → 换成 {} {}".format(MODULE_LABELS.get(module, str(module)), current, new_count, unit))
        lines.append("核对结果：" + ("一致" if row.get("verified") is True else "未通过，请跳过"))
        files = row.get("material_files", [])
        lines.append("文件：" + ("、".join(str(name) for name in files) if files else "未提供文件名"))
    if real:
        lines.extend(["", "请同时看一眼浏览器里的编辑页。",
                      "“提交”会保存到真实店铺链接；“跳过”放弃本链接未提交的更换。"])
    else:
        lines.extend(["", "正式操作时，请同时看一眼浏览器里的编辑页；本阶段只模拟，不会打开浏览器。",
                      "“提交”保存本次模拟更换；“跳过”放弃本链接未保存的更换。"])
    return "\n".join(lines)


def _expected_module_names(pending):
    raw = (pending or {}).get("expected_modules") if isinstance(pending, Mapping) else None
    if isinstance(raw, Mapping):
        return set(raw)
    if isinstance(raw, (list, tuple, set)):
        found = set()
        for entry in raw:
            if isinstance(entry, Mapping) and entry.get("module"):
                found.add(entry["module"])
            elif isinstance(entry, str):
                found.add(entry)
        return found
    return set()


def attention_rows(tasks, modules, latest_items=(), unresolved=None, resolve_targets=None, unknown_stage=None):
    latest = _latest_index(latest_items)
    unresolved = unresolved or {}
    resolve_targets = resolve_targets or {}
    unknown_stage_explicit = unknown_stage is not None
    unknown_stage_map = unknown_stage or {}
    index = _module_index(modules)
    result = []
    for task in tasks:
        item_id = _get(task, "item_id")
        held = [index[(item_id, m)] for m in MODULE_ORDER
                if index.get((item_id, m), {}).get("status") == "attention"]
        current = latest.get(item_id, {})
        pending = unresolved.get(item_id)
        unknown_entry = unknown_stage_map.get(item_id)
        target = resolve_targets.get(item_id)
        target_stage_unknown = bool(isinstance(target, Mapping) and target.get("stage_unknown"))
        pre_submit_latest = _pre_submit_attention(current)
        if unknown_stage_explicit:
            unknown_latest = bool(unknown_entry is not None or target_stage_unknown)
        else:
            unknown_latest = bool(target_stage_unknown or _unknown_stage_attention(current))
        if not held and pending is None and not pre_submit_latest and not unknown_latest:
            continue
        reason_rows = held or [pending or unknown_entry or current]
        reasons = list(dict.fromkeys(str(row.get("reason", row.get("message", ""))) for row in reason_rows if row.get("reason") or row.get("message")))
        platform = list(dict.fromkeys(str(row["platform_text"]) for row in reason_rows if row.get("platform_text")))
        if not platform and current.get("platform_text"):
            platform = [str(current["platform_text"])]
        names = [row["module"] for row in held]
        if isinstance(target, Mapping):
            expected_mods = set(target.get("module_names") or ())
            target_modules = [m for m in MODULE_ORDER if m in expected_mods]
            can_save = False if unknown_latest else bool(target.get("can_save") and target_modules)
            source_run_id = target.get("run_id")
        else:
            parsed_mods, all_valid = parse_expected_modules(
                (pending or {}).get("expected_modules") if isinstance(pending, Mapping) else None
            )
            expected_mods = {m["module"] for m in parsed_mods}
            target_modules = [m for m in MODULE_ORDER if m in expected_mods] if expected_mods else list(names)
            can_save = False if unknown_latest else bool(pending is not None and all_valid and expected_mods)
            source_run_id = (
                pending.get("run_id") if pending is not None else
                unknown_entry.get("run_id") if isinstance(unknown_entry, Mapping) else
                current.get("run_id")
            )
        if expected_mods:
            names = [m for m in MODULE_ORDER if m in expected_mods or m in names]
        is_pre_submit = not held and pending is None and not unknown_latest and pre_submit_latest
        is_stage_unknown = pending is None and not is_pre_submit and unknown_latest
        if is_pre_submit:
            if current.get("error_type") == "mandatory_fields":
                guidance = "提交前必填项未满足：先在千牛补齐必填属性或完成协议设置，再重新预检运行，无需登记结论或重置。"
            else:
                guidance = "提交前中止：处理现场后重新运行，无需登记结论或重置。"
        elif is_stage_unknown:
            guidance = "提交阶段未明（历史告警缺少阶段标记）：请先到千牛核对当前线上状态，确认后再处理，请勿直接重跑或直接重置。"
        elif pending is not None:
            guidance = "先核查上次提交结果，再登记已保存或未保存；未确认提交不能直接重置。"
        else:
            guidance = "核查后登记结论，或将指定模块重置为待办。"
        result.append({"item_id": item_id, "modules": names,
                       "expected_modules": target_modules,
                       "can_save": can_save,
                       "reason": "；".join(reasons),
                       "platform_text": "；".join(platform), "unresolved": pending is not None,
                       "pre_submit": is_pre_submit,
                       "stage_unknown": is_stage_unknown,
                       "error_type": current.get("error_type", ""),
                       "source_run_id": source_run_id,
                       "guidance": guidance,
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


def estimate_run_seconds(n, pacing, per_item_range, driver, *, daily_remaining=None):
    """Estimate the runnable prefix. A batch gap replaces the corresponding item gap."""
    effective = max(0, n if daily_remaining is None else min(n, daily_remaining))
    waits = max(0, effective - 1)
    batches = waits // pacing["items_per_batch"]
    items = waits - batches
    startup = 3 if effective and driver == "real" else 0
    seconds = [startup + effective * work + items * gap + batches * batch
               for work, gap, batch in zip(per_item_range, pacing["gap_seconds"], pacing["batch_gap_seconds"])]
    return {"seconds": seconds, "effective_count": effective, "truncated": n > effective,
            "estimated": True, "item_waits": items, "batch_waits": batches, "startup_buffer": startup,
            "per_item_range": list(per_item_range)}
