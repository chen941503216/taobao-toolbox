"""安全与权限（纯 Python、零第三方依赖，implementation-plan §9）。

公开符号：
- 风险策略：action_risk / Confirmation / make_confirmation / confirmation_valid
- 出站防护：is_host_allowed / assert_url_allowed（+ 异常类型）
- 凭证存储：CredentialStore(Protocol) / DPAPIStore(Windows，未验证) / DevPlaintextStore(开发)
- 日志脱敏：sanitize / PATTERNS
- 人工介入：to_attention_payload / is_attention_payload / ATTENTION_KINDS / ATTENTION_TASK_STATUS

枚举与合同常量一律取自 yundian_contracts（packages/contracts），
本包不做 sys.path bootstrap（防循环，implementation-plan §2.1）——
测试期由 services/conftest.py 注入，运行期由桥/runner 入口注入；
标准库以外唯一依赖即 yundian_contracts（与桥/runner 共享注入路径，无第三方依赖）。
"""
from security.attention import (
    ATTENTION_KINDS, ATTENTION_TASK_STATUS, AttentionKind, is_attention_payload, to_attention_payload,
)
from security.credential_store import CredentialStore, DPAPIStore, DevPlaintextStore
from security.log_sanitizer import PATTERNS, sanitize
from security.outbound_guard import (
    ALLOWED_SCHEMES, BLOCKED_HOSTNAMES, BlockedHostError, NetworkDisabledInDryRun,
    OutboundGuardError, UnsafeSchemeError, assert_url_allowed, is_host_allowed,
)
from security.risk_policy import (
    ACTION_RISK, DEFAULT_CONFIRM_TTL_S, Confirmation, RiskLevel, action_risk, confirmation_valid,
    make_confirmation,
)

__all__ = [
    'ACTION_RISK', 'ALLOWED_SCHEMES', 'ATTENTION_KINDS', 'ATTENTION_TASK_STATUS', 'AttentionKind',
    'BLOCKED_HOSTNAMES', 'BlockedHostError', 'Confirmation', 'CredentialStore',
    'DEFAULT_CONFIRM_TTL_S', 'DPAPIStore', 'DevPlaintextStore', 'NetworkDisabledInDryRun',
    'OutboundGuardError', 'PATTERNS', 'RiskLevel', 'UnsafeSchemeError', 'action_risk',
    'assert_url_allowed', 'confirmation_valid', 'is_attention_payload', 'is_host_allowed',
    'make_confirmation', 'sanitize', 'to_attention_payload',
]
