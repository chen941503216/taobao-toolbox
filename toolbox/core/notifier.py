"""可选 HTTPS 文本通知。消息只接受批次统计，不发送页面/尺码原文。"""
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from toolbox.compat import sanitize

HOSTS = {"wecom": "qyapi.weixin.qq.com", "dingtalk": "oapi.dingtalk.com"}
DEFAULT_NOTIFICATION = {"enabled": False, "provider": "wecom", "url": ""}


def masked_webhook(url):
    """回显时所有 query 值均遮蔽（包括短 token 和签名）。"""
    try:
        parts = urlsplit(url)
        return urlunsplit((parts.scheme, parts.netloc, parts.path,
                           urlencode([(key, "***") for key, _ in parse_qsl(parts.query)]), ""))
    except (ValueError, TypeError):
        return "***"


def checked_notification(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULT_NOTIFICATION):
        raise ValueError("通知配置字段不合格")
    config = dict(DEFAULT_NOTIFICATION, **value)
    if (type(config["enabled"]) is not bool or not isinstance(config["provider"], str)
            or config["provider"] not in HOSTS or not isinstance(config["url"], str)):
        raise ValueError("通知配置不合格")
    if config["url"] or config["enabled"]:
        try:
            parts = urlsplit(config["url"])
            valid = (parts.scheme == "https" and parts.hostname == HOSTS[config["provider"]]
                     and parts.port in (None, 443) and not parts.username and not parts.password
                     and not parts.fragment and not re.search(r"[\s\\]", config["url"]))
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Webhook 必须是所选企微/钉钉官方主机的 HTTPS 地址（443），不允许凭证或跳转主机")
    return config


def notification_text(kind, summary):
    # 白名单取值，忽略任何原始页面、方案、尺码、异常和路径字段。
    shop = str(summary.get("shop_name") or "未确认店铺")
    shop = re.sub(r"https?://\S+|(?:[A-Za-z]:[\\/]|/)[^\s，；]*", "***", shop)
    shop = re.sub(r"(?i)(cookie\s*[:=]).*", r"\1***", shop)
    shop = re.sub(r"(?i)((?:key|access_token)\s*=)[^\s&]+", r"\1***", shop)
    mode = {"auto": "自动", "confirm": "逐品确认", "dry": "演练"}.get(summary.get("mode"), "未知")
    if summary.get("driver") in ("real", "fake"):
        mode += "（{}模式）".format("真实" if summary["driver"] == "real" else "模拟")
    reason = {"intervention": "人工介入或回读存疑", "systemic": "连续系统故障熔断",
              "stopped": "用户停止或运行限制", "failed": "存在异常，请查看本地报告",
              "completed": "队列处理结束"}.get(summary.get("reason"), "请查看本地报告")
    def number(key):
        value = summary.get(key, 0)
        return max(0, int(value)) if isinstance(value, (int, float)) else 0
    return sanitize("{}\n店铺：{}；模式：{}\n总处理 {}；成功 {}；演练通过 {}；跳过/不合格 {}；失败 {}；待人工 {}\n耗时 {} 秒；停止原因：{}".format(
        "停批告警" if kind == "stopped" else "批次结束", shop, mode,
        number("total"), number("done"), number("dry"), number("skipped_invalid"),
        number("failed"), number("attention"), number("elapsed_seconds"), reason))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Webhook 重定向已拒绝")


def https_transport(url, payload, timeout):
    # 禁用环境代理及重定向，白名单校验不会被第二跳绕过。
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    request = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    with opener.open(request, timeout=timeout) as response:
        reply = json.loads(response.read(65536).decode("utf-8"))
        if reply.get("errcode", 0) != 0:
            raise ValueError("机器人拒绝通知")


class WebhookNotifier:
    def __init__(self, config=None, *, transport=None):
        self.config = checked_notification(config or {})
        self.transport = transport or https_transport

    @property
    def enabled(self):
        return self.config["enabled"]

    def send(self, kind, summary):
        """返回发送错误的固定脱敏文案，由引擎只记一条事件。"""
        if not self.enabled:
            return None
        try:
            config = checked_notification(self.config)
            payload = {"msgtype": "text", "text": {"content": notification_text(kind, summary)}}
            self.transport(config["url"], payload, 5)
        except Exception:
            return sanitize("远程通知发送失败，请检查网络及机器人配置；批次状态保留")
        return None
