"""stdio JSONL 协议（implementation-plan §6）——runner ↔ 桥的唯一通道。

runner → 桥：stdout 每行一个 JSON 事件（emit()）；
桥 → runner：stdin 每行一个 JSON 命令（parse_command()）。
退出码契约：0=成功（已发 result）；3=已取消；4=失败（已发 error）；
9/被信号杀死/未发任何终结事件 = 崩溃（桥侧 mark_crash：failed+crash=1+reconcile_pending=1，
runner 不自救、绝不伪造终结事件）。
"""

import json
import sys
from typing import IO, Optional

from yundian_contracts import ATTENTION_KINDS  # 唯一来源（硬性约束 1）；包 __init__ 已 bootstrap sys.path

# ── runner → 桥 事件类型（§6 逐字） ─────────────────────────────────────────
EVT_STARTED = 'started'
EVT_STEP = 'step'
EVT_STATUS = 'status'
EVT_LOG = 'log'
EVT_ATTENTION = 'attention'
EVT_RESULT = 'result'
EVT_ERROR = 'error'

# ── 桥 → runner 命令（§6） ─────────────────────────────────────────────────
CMD_PAUSE = 'pause'
CMD_RESUME = 'resume'
CMD_CANCEL = 'cancel'
COMMANDS = (CMD_PAUSE, CMD_RESUME, CMD_CANCEL)

# ── step 事件 status 取值（§6：running|done|failed） ──────────────────────
STEP_STATUS_RUNNING = 'running'
STEP_STATUS_DONE = 'done'
STEP_STATUS_FAILED = 'failed'
STEP_STATUSES = (STEP_STATUS_RUNNING, STEP_STATUS_DONE, STEP_STATUS_FAILED)

# ── status 事件取值（§6：paused|stopping|running|waiting_user） ────────────
STATUS_RUNNING = 'running'
STATUS_PAUSED = 'paused'
STATUS_STOPPING = 'stopping'
STATUS_WAITING_USER = 'waiting_user'

# ── attention 事件 kind（§6：captcha|risk_control|login_expired） ──────────
# 验证码/风控/登录过期 → waiting_user 人工介入，绝不规划绕过（执行计划 4.3）。
# 值直接重导出自 yundian_contracts.ATTENTION_KINDS，与 services/security 同源。

LOG_LEVELS = ('info', 'warn', 'error')

# ── 退出码契约（§6） ───────────────────────────────────────────────────────
EXIT_SUCCESS = 0    # 已发 result
EXIT_CANCELLED = 3  # 已取消（经 stopping）
EXIT_FAILED = 4     # 已发 error


def emit(evt: dict, stream: Optional[IO[str]] = None) -> None:
    """stdout 单行 JSON，立即 flush（§6）。"""
    stream = sys.stdout if stream is None else stream
    stream.write(json.dumps(evt, ensure_ascii=False))
    stream.write('\n')
    stream.flush()


def parse_command(line: str) -> Optional[str]:
    """解析桥下发的 stdin 命令行；返回 'pause'|'resume'|'cancel'，其余（空行/坏 JSON/未知 cmd）→ None。"""
    line = line.strip()
    if not line:
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    cmd = obj.get('cmd')
    if cmd in COMMANDS:
        return cmd
    return None


def step_event(seq: int, key: str, status: str, attempt: int = 1, detail: Optional[dict] = None) -> dict:
    """step 事件构造（统一收口防字段漂移；attempt 计数为 §7 run_step 的模板职责）。"""
    return {
        'type': EVT_STEP,
        'seq': seq,
        'key': key,
        'status': status,
        'attempt': attempt,
        'detail': detail if detail is not None else {},
    }
