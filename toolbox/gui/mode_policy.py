"""模式与真实运行的界面规则；无需 Tk，不产生页面访问。"""
import copy
import json
from pathlib import Path

from toolbox.core.browser import BrowserSettings
from toolbox.engine.driver import ATTENTION_KINDS
from toolbox.engine.plan import PlanError
from toolbox.engine.real_gate import real_pacing_errors, AUTHORIZED_MODULES
from toolbox.models import MODULE_LABELS, MODULE_ORDER


PRE_SUBMIT_ERROR_TYPES = ATTENTION_KINDS | frozenset(("mandatory_fields",))


REAL_MODE_CONFIRMATION = (
    "真实模式会打开浏览器、操作千牛后台，并修改店铺里正在出售的链接。\n"
    "请确认你要进入真实模式；开跑前还会只读自检并要求确认店铺。"
)


def module_states(implemented, verified):
    return {name: ("unavailable" if name not in implemented else
                   "verified" if name in verified else
                   "authorized" if name in AUTHORIZED_MODULES else "dry") for name in MODULE_ORDER}


def filter_real_plan(plan, states):
    result = copy.deepcopy(plan)
    removed = []
    for name in MODULE_ORDER:
        if result["modules"][name]["enabled"] and states.get(name, "unavailable") == "unavailable":
            result["modules"][name]["enabled"] = False
            removed.append(name)
    return result, removed


def validate_mode_plan(plan, driver="fake", states=None, registry_error=""):
    if driver == "fake":
        return plan
    if driver != "real":
        raise PlanError(["请选择模拟或真实模式"])
    states = states or {}
    enabled = [name for name in MODULE_ORDER if plan["modules"][name]["enabled"]]
    missing = [name for name in enabled if states.get(name, "unavailable") == "unavailable"]
    unverified = [name for name in enabled if states.get(name) == "dry"]
    errors = []
    if missing:
        errors.append("尚未接入真实驱动：{}；请取消勾选".format("、".join(MODULE_LABELS[name] for name in missing)))
    if plan["run_mode"] != "dry":
        if registry_error:
            errors.append(registry_error + "；请由维护人员检查验证登记，或改成演练")
        if unverified:
            errors.append("{}没有提交授权或真实保存验证登记，请改用演练".format("、".join(MODULE_LABELS[name] for name in unverified)))
    errors.extend(real_pacing_errors(plan))
    if errors:
        raise PlanError(errors)
    return plan


def shop_space_text(profile):
    if not profile:
        return ""
    return "店铺空间：{} · {}".format(profile["display_name"],
        "绑定淘宝店铺：" + profile["bound_shop_name"] if profile.get("bound_shop_name") else "首次自检后绑定店铺")


def mode_identity(driver, shop_name="", profile=None):
    if driver == "real":
        shop = shop_name or "尚未确认店铺"
        space = shop_space_text(profile)
        return {"title": "淘宝链接优化工具 · 真实模式 · " + (space or shop),
                "banner": "真实模式：会修改店铺里的链接 · " + (space or shop),
                "background": "#8f1d22", "foreground": "#ffffff",
                "tasks": "当前查看：真实模式任务（与模拟任务分开）" + (" · " + space if space else "")}
    return {"title": "淘宝链接优化工具 · 模拟模式",
            "banner": "模拟模式：不会操作真实店铺", "background": "#fff2cc",
            "foreground": "#754500", "tasks": "当前查看：模拟模式任务（与真实任务分开）"}


def browser_form(connection, cdp_url=""):
    settings = BrowserSettings(connection=connection,
                               cdp_url=cdp_url.strip() if connection == "cdp" else None)
    return {"connection": settings.connection, "cdp_url": settings.cdp_url,
            "channel": settings.channel}


def selfcheck_text(evidence):
    from toolbox.gui.presentation import _current_count, MODE_LABELS, SMART_DISCOUNT_LABELS
    lines = ["真实模式开跑前自检（只读）", "店铺：" + str(evidence.get("shop_name", "未读到")),
             "第一个可运行链接的宝贝ID：" + str(evidence.get("item_id", "")),
             "本次将处理 {} 个链接；运行模式：{}".format(evidence.get("total", 0),
                  MODE_LABELS.get(evidence.get("run_mode"), "未知")), ""]
    if evidence.get("shop"):
        lines.insert(1, shop_space_text(evidence["shop"]))
    lines.append("店铺智能优惠：" + SMART_DISCOUNT_LABELS.get(evidence.get("smart_discount", "decline"), "未知"))
    for row in evidence.get("modules", []):
        name = row.get("module")
        count = _current_count(row.get("current_summary", {}), name)
        unit = "个视频" if name == "video" else ("行" if name == "size_chart" else "张")
        summary = row.get("summary") or ("现有 {} {}".format(count, unit) if count is not None else "现有内容已读取")
        lines.append("{}：{}；{}".format(MODULE_LABELS.get(name, name),
                     "入口存在" if row.get("entry", True) else "入口缺失", summary))
    lines.extend(["", "请核对店铺和宝贝ID。确认后会按方案处理真实链接。",
                  "演练也会填入页面并可能留下平台草稿、预传图片，但不会提交商品。"])
    return "\n".join(lines)


def is_pre_submit_attention(event):
    if not isinstance(event, dict):
        return False
    if event.get("type") not in (None, "", "attention"):
        return False
    if event.get("submission_started") is not False:
        return False
    if event.get("action") == "selfcheck":
        return True
    kind = event.get("error_type") or event.get("kind") or ""
    reason = str(event.get("message") or event.get("reason") or "")
    return (
        kind in PRE_SUBMIT_ERROR_TYPES
        or any(word in reason for word in ("验证码", "滑块", "风控", "登录失效", "登录过期", "扫码", "店铺", "账号"))
    )


def attention_message(event, driver="fake"):
    reason = str(event.get("message") or event.get("reason") or "请查看运行日志")
    pre_submit = is_pre_submit_attention(event)
    if driver != "real":
        if pre_submit:
            return "需要核查：{}\n本次为模拟练习（提交前中止），请按场景处理后重新预检运行。".format(reason)
        return "需要核查：{}\n本次为模拟练习，但该链接已进入提交阶段或提交状态未明，请勿直接重跑，先到“待人工”核对并登记已保存或未保存。".format(reason)
    kind = event.get("error_type") or event.get("kind") or ""
    tail = ("然后回到这里重新预检并运行。" if pre_submit else
            "注意：该链接已进入提交阶段或提交状态未明，请勿直接重跑，先到“待人工”核对千牛线上结果并登记已保存或未保存。")
    if kind in ("captcha", "slider") or any(word in reason for word in ("验证码", "滑块", "风控")):
        help_text = "请到浏览器窗口里完成验证，" + tail
    elif kind == "login_expired" or any(word in reason for word in ("登录失效", "登录过期", "扫码")):
        help_text = "请在弹出的浏览器里扫码登录，" + tail
    elif kind == "account_mismatch" or "店铺" in reason or "账号" in reason:
        expected = event.get("expected_shop_name")
        current = event.get("current_shop_name")
        help_text = "请核对浏览器中的店铺，切回预期店铺后" + ("重新预检并运行。" if pre_submit else tail)
        if expected is not None and current is not None:
            help_text = "预期店铺：{}；当前店铺：{}。".format(expected or "未提供", current or "未读到") + help_text
    elif event.get("action") == "selfcheck" and pre_submit:
        help_text = "自检未通过，本批未开始，也没有提交商品。请处理上面的原因后重新预检并运行。"
    elif kind == "mandatory_fields" and pre_submit:
        help_text = "该链接在提交前因平台必填项或协议条件未满足而中止，线上商品尚未提交改动；请先在千牛补齐必填属性或完成相应设置，再回到这里重新预检并运行。"
    elif pre_submit:
        help_text = "该链接尚未点提交，请先处理上方提示的情况后重新预检并运行。"
    else:
        help_text = "提交后结果不明或提交状态未明时请等待回读；仍待人工时，请勿直接重跑，先到“待人工”核对并登记已保存或未保存。"
    return "需要核查：{}\n{}".format(reason, help_text)


def load_confirmation_chart(material_dir, expected_fingerprint=None, item_id=None):
    """从本地审核文件读取；实际确认须与引擎的本次素材指纹一致。"""
    if expected_fingerprint is not None:
        from toolbox.materials.precheck import precheck_module
        from toolbox.models import Task
        if not isinstance(expected_fingerprint, str) or not expected_fingerprint:
            raise ValueError("本次素材指纹缺失，请跳过并重新预检")
        checked = precheck_module(Task(item_id, Path(material_dir)), "size_chart")
        if checked.status != "ready":
            raise ValueError("尺码表不能用于本次确认：" + "；".join(checked.reasons))
        if checked.fingerprint != expected_fingerprint:
            raise ValueError("尺码表在上传后已变化，请跳过并重新预检")
        # 显示同一次预检读取的 payload，不再二次打开可能已变动的 JSON。
        data = checked.payload
    else:
        path = Path(material_dir) / "尺码表.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("approved") is not True:
            raise ValueError("尺码表没有有效审核结果，请跳过并重新审核")
    headers, rows = data.get("headers"), data.get("rows")
    if not isinstance(headers, list) or not isinstance(rows, list):
        raise ValueError("尺码表没有有效审核结果，请跳过并重新审核")
    if not headers or not rows or any(not isinstance(row, list) or len(row) != len(headers) for row in rows):
        raise ValueError("尺码表格式不完整，请跳过并重新审核")
    return "将写入的完整商品尺寸表：\n" + "\n".join(
        " | ".join(str(cell) for cell in row) for row in [headers] + rows)
