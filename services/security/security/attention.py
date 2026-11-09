"""人工介入类型（implementation-plan §9；硬性约束 5）。

验证码/风控/登录过期 → 任务 waiting_user + needs_attention=1，只走人工介入。

红线（执行计划 4.3）：验证码/风控一律进入人工介入流程，**任何自动绕过逻辑（打码平台、
风控规避重试、伪造登录态等）禁止实现、禁止入库**——本模块不提供、也永不提供绕过接口。
"""
from typing import Any, Mapping, Optional

from yundian_contracts import ATTENTION_KINDS, ATTENTION_TASK_STATUS

AttentionKind = str  # 合同值域见 ATTENTION_KINDS
# ATTENTION_TASK_STATUS 直接重导出自合同包（'waiting_user'），不另行硬编码


def to_attention_payload(kind: AttentionKind, detail: Any) -> Mapping:
    """构造人工介入载荷（runner attention 事件消费；桥收到后置 waiting_user/needs_attention=1）。

    kind 必须是合同枚举之一，未知值抛 ValueError——绝不静默降级为普通日志。
    """
    if kind not in ATTENTION_KINDS:
        raise ValueError(f'未知的人工介入类型 {kind!r}，合同值域={ATTENTION_KINDS}')
    return {
        'kind': kind,
        'detail': detail if isinstance(detail, str) else str(detail),
        'task_status': ATTENTION_TASK_STATUS,
        'needs_attention': True,
    }


def is_attention_payload(payload: Optional[Mapping]) -> bool:
    """载荷是否为合法人工介入（供桥/runner 侧防御性校验，未知形态按非介入处理）。"""
    return (
        isinstance(payload, Mapping)
        and payload.get('kind') in ATTENTION_KINDS
        and payload.get('task_status') == ATTENTION_TASK_STATUS
        and payload.get('needs_attention') is True
    )


__all__ = [
    'AttentionKind', 'ATTENTION_KINDS', 'ATTENTION_TASK_STATUS',
    'to_attention_payload', 'is_attention_payload',
]
