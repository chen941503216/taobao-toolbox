"""真实页面放行：图片可逐品人工确认；自动提交仍须真实验证登记。"""
import json
from pathlib import Path

from toolbox.models import MODULE_LABELS, MODULE_ORDER
from toolbox.engine.plan import default_plan


REGISTRY_PATH = Path(__file__).resolve().parents[1] / "drivers" / "verified_modules.json"
# 用户授权以逐品确认完成首次图片保存验证；不写入虚假的 verified 证据。
MANUAL_CONFIRM_MODULES = frozenset(("images_34", "images_11", "long_image", "detail"))


def real_pacing_errors(plan):
    """真实页面访问的节奏下限；界面与引擎共用，不允许命令行绕过。"""
    defaults = default_plan()["pacing"]
    problems = []
    for key, label in (("gap_seconds", "链接间隔"), ("batch_gap_seconds", "批次间隔")):
        minimum = defaults[key][0]
        if plan["pacing"][key][0] < minimum:
            problems.append("真实模式的{}最小值不能低于默认值 {} 秒，请恢复默认节奏".format(label, minimum))
    return problems


def verified_modules(path=None):
    """读取严格登记。缺失、损坏、未知模块或不完整证据均拒绝，不能默认为已验证。"""
    target = Path(path) if path is not None else REGISTRY_PATH
    try:
        records = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("真实页面验证登记不可读取，请由审核人检查：{}".format(target)) from exc
    if not isinstance(records, dict) or set(records) - set(MODULE_ORDER):
        raise ValueError("真实页面验证登记必须是以有效模块名为键的对象")
    for module, record in records.items():
        if (not isinstance(record, dict) or record.get("verified") is not True
                or not isinstance(record.get("evidence"), str) or not record["evidence"].strip()
                or not isinstance(record.get("verified_at"), str) or not record["verified_at"].strip()):
            raise ValueError("真实页面验证登记不完整：{}；须记录 verified=true、evidence、verified_at".format(module))
    return frozenset(records)


def guard_driver_plan(driver, plan, registry_path=None):
    """在任何页面调用之前检查整个方案；无素材或已完成也不能绕过放行。"""
    if getattr(driver, "is_fake", False):
        return
    enabled = [name for name in MODULE_ORDER if plan["modules"][name]["enabled"]]
    implemented = getattr(driver, "implemented_modules", frozenset())
    missing = [name for name in enabled if name not in implemented]
    problems = real_pacing_errors(plan)
    if missing:
        problems.append("真实驱动尚未实现这些模块：{}；尚未接入真实页面".format(
            "、".join("{}({})".format(MODULE_LABELS[name], name) for name in missing)))
    if plan["run_mode"] != "dry":
        verified = verified_modules(registry_path)
        unverified = [name for name in enabled if name not in verified
                      and not (plan["run_mode"] == "confirm" and name in MANUAL_CONFIRM_MODULES)]
        if unverified:
            problems.append("以下模块尚未在真实页面验证；未登记图片请使用逐品确认或演练，其他模块只允许演练：{}".format(
                "、".join("{}({})".format(MODULE_LABELS[name], name) for name in unverified)))
    if problems:
        raise ValueError("；".join(problems))
