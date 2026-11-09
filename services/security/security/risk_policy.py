"""四级风险策略与确认绑定（implementation-plan §9；A 级事实 original-contracts §13.4）。

风险级枚举只取合同包 yundian_contracts.RISK_LEVELS（TS 侧 packages/contracts/src/index.ts
镜像，contracts.test.ts 门禁强制一致），本模块不得另行定义枚举值（硬性约束 1）。

动作→风险级依据 original-contracts §13.4（agent_browser_policy.json，A 级）：
- open_url/read_page/search/extract_products/scroll = 免确认（browser_read）。
  注：implementation-plan §9 把 scroll 写进 browser_interact，与 A 级合同『scroll=免确认』
  冲突——按 AGENTS.md 规则以 original-contracts 为准，scroll → browser_read。
- click/press/screenshot/fill = browser_interact（按动作与上下文判定）。
- submit/upload = strong（confirm_platform_action）；发布/报名/保存线上变更同档强确认。
- pay/place_order/delete_platform_data = forbidden——original-contracts §13.4 default_rules：
  支付/下单/删除平台数据一律 forbidden，无确认路径。
未知动作 fail-closed：按 confirm_platform_action 处理（宁可多一次确认，不静默放行）。
"""
import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from yundian_contracts import RISK_LEVELS

RiskLevel = str  # 合同值域见 RISK_LEVELS；Literal 仅为注释层（3.9 兼容运行期不做强类型）

# 全部映射值都必须落在合同枚举内（导入期自检，防漂移）——顺序即合同元组顺序
_READ, _INTERACT, _CONFIRM, _FORBIDDEN = RISK_LEVELS

ACTION_RISK: dict = {
    # 禁止（支付与删除平台数据，无确认路径）
    'pay': _FORBIDDEN,
    'place_order': _FORBIDDEN,
    'delete_platform_data': _FORBIDDEN,
    # 强确认：发布/报名/保存线上变更（original-contracts §13.4 submit/upload=strong）
    'submit': _CONFIRM,
    'upload': _CONFIRM,
    'publish': _CONFIRM,
    'enroll': _CONFIRM,
    'save_platform_change': _CONFIRM,
    # 按动作与上下文判定
    'fill': _INTERACT,
    'click': _INTERACT,
    'press': _INTERACT,
    'screenshot': _INTERACT,
    # 免确认（browser_read）
    'open': _READ,
    'open_url': _READ,
    'read': _READ,
    'read_page': _READ,
    'search': _READ,
    'extract': _READ,
    'extract_products': _READ,
    'scroll': _READ,  # A 级合同：免确认（见模块 docstring 冲突注记）
}

# 域名分组（original-contracts §13.4 default_rules）：境外/未知域名上做交互动作须先确认；
# 境内分组（china_*）沿用 broad_allow。缺省 context 不升级——调用方显式传 unknown/foreign 才触发。
_ESCALATE_DOMAIN_GROUPS = frozenset({'unknown', 'foreign'})

# 新实现策略常量（合同包无此项，非合同枚举/端口/超时/环境变量，故落在本模块）：
# 强确认默认有效期 5 分钟；参数摘要变化即失效，与会话无关。
DEFAULT_CONFIRM_TTL_S = 300.0


def action_risk(action: str, context: Optional[Mapping] = None) -> RiskLevel:
    """动作+上下文 → 风险级。上下文键（可选）：domain_group（境外/未知域名上的
    browser_interact 动作升级为强确认）。未知动作 fail-closed 按强确认。"""
    level = ACTION_RISK.get(action, _CONFIRM)
    if level == _INTERACT:
        group = (context or {}).get('domain_group')
        if group in _ESCALATE_DOMAIN_GROUPS:
            return _CONFIRM
    return level


def _digest(value: Any) -> str:
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class Confirmation:
    """强确认凭据：绑定 动作 + 对象摘要 + 参数摘要 + 有效期。

    红线（执行计划 4.3）：参数（或对象、动作）任一变化即失效，必须重新确认——
    confirmation_valid 逐项比对摘要，绝不做模糊匹配或宽松放行。
    """

    action: str
    object_digest: str
    params_digest: str
    expires_at: float  # epoch 秒


def make_confirmation(action: str, obj: str, params: Any, ttl_s: float = DEFAULT_CONFIRM_TTL_S) -> Confirmation:
    return Confirmation(
        action=action,
        object_digest=_digest(obj),
        params_digest=_digest(params),
        expires_at=time.time() + ttl_s,
    )


def confirmation_valid(
    c: Optional[Confirmation],
    action: str,
    obj: str,
    params: Any,
    *,
    now: Optional[float] = None,
) -> bool:
    """确认是否对 (action, obj, params) 有效且未过期。任何不匹配 → False（须重新确认）。"""
    if c is None:
        return False
    if c.action != action:
        return False
    if c.object_digest != _digest(obj) or c.params_digest != _digest(params):
        return False
    return (time.time() if now is None else now) <= c.expires_at
