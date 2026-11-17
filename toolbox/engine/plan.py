"""可序列化运行方案。未知字段拒绝，避免配置拼写错误悄悄生效。"""
import copy
import json
import math
from pathlib import Path

from toolbox.models import MODULE_ORDER


class PlanError(ValueError):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("方案不合格：" + "；".join(self.errors))


def default_plan():
    return {
        "name": "全部更换", "run_mode": "confirm",
        "modules": {name: {"enabled": True} for name in MODULE_ORDER},
        "no_entry": "skip_note", "smart_discount": "decline",
        "retry": {"max_attempts": 2, "backoff_seconds": [20, 60]},
        "pacing": {"gap_seconds": [90, 150], "items_per_batch": 5,
                   "batch_gap_seconds": [120, 180], "daily_limit": 50,
                   "stop_after_consecutive_failures": 3},
    }


PRESETS = {
    "只换主图": ("images_34", "images_11"),
    "只换视频": ("video",),
    "只换详情": ("detail",),
    "只传尺码表": ("size_chart",),
    "全部更换": MODULE_ORDER,
}


def preset_plan(name):
    if name not in PRESETS:
        raise PlanError(["未知预设：{}；可选 {}".format(name, "、".join(PRESETS))])
    plan = default_plan()
    plan["name"] = name
    for module in MODULE_ORDER:
        plan["modules"][module]["enabled"] = module in PRESETS[name]
    return plan


def validate_plan(data):
    errors = []
    if not isinstance(data, dict):
        return ["方案必须是 JSON 对象"]

    def keys(obj, expected, label, optional=()):
        if not isinstance(obj, dict):
            errors.append(label + "必须是对象")
            return False
        for key in expected:
            if key not in obj and key not in optional:
                errors.append(label + "缺少字段：" + key)
        for key in obj:
            if key not in expected:
                errors.append(label + "有未知字段：" + str(key))
        return True

    keys(data, default_plan(), "方案", optional=("smart_discount",))
    if not isinstance(data.get("name"), str) or not data.get("name", "").strip():
        errors.append("方案名称不能为空")
    if data.get("run_mode") not in ("dry", "confirm", "auto"):
        errors.append("运行模式必须是 dry（演练）、confirm（逐品确认）或 auto（自动）")
    if data.get("no_entry") not in ("skip_note", "abort_item"):
        errors.append("无入口策略必须是 skip_note 或 abort_item")
    if data.get("smart_discount", "decline") not in ("decline", "enable"):
        errors.append("店铺智能优惠必须是 decline（放弃机会）或 enable（开启智能优惠）")
    modules = data.get("modules")
    if keys(modules, MODULE_ORDER, "模块设置"):
        for name in MODULE_ORDER:
            value = modules.get(name)
            if keys(value, ("enabled",), "模块 " + name):
                if type(value.get("enabled")) is not bool:
                    errors.append("模块 {} 的 enabled 必须是 true 或 false".format(name))

    def integer(obj, key, label):
        if type(obj.get(key)) is not int or obj[key] < 1:
            errors.append(label + "必须是大于等于 1 的整数")

    def seconds(value, label, pair=False):
        if not isinstance(value, list) or not value or (pair and len(value) != 2):
            errors.append(label + ("必须是 [最小秒数, 最大秒数]" if pair else "必须是非空秒数列表"))
            return
        if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in value):
            errors.append(label + "必须是有限的非负秒数，不能是布尔值")
        elif pair and value[0] > value[1]:
            errors.append(label + "最小秒数不能大于最大秒数")

    retry = data.get("retry")
    if keys(retry, ("max_attempts", "backoff_seconds"), "重试设置"):
        integer(retry, "max_attempts", "最多尝试次数")
        seconds(retry.get("backoff_seconds"), "重试等待")
    pacing = data.get("pacing")
    if keys(pacing, default_plan()["pacing"], "节奏设置"):
        for key, label in (("items_per_batch", "每批数量"), ("daily_limit", "每日上限"),
                           ("stop_after_consecutive_failures", "连续失败停批阈值")):
            integer(pacing, key, label)
        seconds(pacing.get("gap_seconds"), "链接间隔", pair=True)
        seconds(pacing.get("batch_gap_seconds"), "批次间隔", pair=True)
    return errors


def checked_plan(data):
    errors = validate_plan(data)
    if errors:
        raise PlanError(errors)
    plan = copy.deepcopy(data)
    plan.setdefault("smart_discount", "decline")
    return plan


def load_plan(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PlanError(["无法读取方案：{}".format(exc)]) from exc
    return checked_plan(data)


def save_plan(path, data):
    plan = checked_plan(data)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target
