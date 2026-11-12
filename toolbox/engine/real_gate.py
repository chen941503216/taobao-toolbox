"""真实页面放行登记；只能由审核人在完成真实验证后修改仓库登记。"""
import json
from pathlib import Path

from toolbox.models import MODULE_LABELS, MODULE_ORDER


REGISTRY_PATH = Path(__file__).resolve().parents[1] / "drivers" / "verified_modules.json"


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
    problems = []
    if missing:
        problems.append("真实驱动尚未实现这些模块：{}；尚未接入真实页面".format(
            "、".join("{}({})".format(MODULE_LABELS[name], name) for name in missing)))
    if plan["run_mode"] != "dry":
        verified = verified_modules(registry_path)
        unverified = [name for name in enabled if name not in verified]
        if unverified:
            problems.append("以下模块尚未在真实页面验证，只允许演练模式 dry：{}".format(
                "、".join("{}({})".format(MODULE_LABELS[name], name) for name in unverified)))
    if problems:
        raise ValueError("；".join(problems))
