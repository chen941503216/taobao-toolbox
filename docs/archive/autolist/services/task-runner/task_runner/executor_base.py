"""执行器基类：RunContext + Executor 模板（implementation-plan §7 表第 6 行）。

- AttentionRequired：验证码/风控/登录过期 → waiting_user 人工介入。
  红线：任何"绕过验证码/风控"的逻辑禁止出现在执行器里（执行计划 4.3）。
- run_step 模板：统一发 step 事件 + 检查点 + attempt 计数 + 超时。
  步骤级检查点（每个商品每步可恢复续跑）：调用方用唯一 (seq,key) 编码商品维度
  （如 seq = 商品序号 * 1000 + 步号），检查点按 seq 记录已完成步，
  重试/attention 恢复后自动跳过已完成步、从断点继续。
- 暂停语义（§6）：pause = 完成当前步 → 写检查点 → paused；resume 后继续。
- 取消语义（§6）：cancel → stopping → 协程被取消（CancelledError 上抛）→ 退出码 3。
"""

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import protocol
from .state import append_checkpoint, read_checkpoints


class AttentionRequired(Exception):
    """需要人工介入（验证码/风控/登录过期）。不重试、不绕过。"""

    def __init__(self, kind: str, detail: str = ''):
        if kind not in protocol.ATTENTION_KINDS:
            raise ValueError(f'未知 attention kind: {kind!r}（合法集 {protocol.ATTENTION_KINDS}）')
        super().__init__(detail)
        self.kind = kind
        self.detail = detail


class StepFailed(Exception):
    """步骤重试耗尽（含超时）——任务失败路径（§7：超限任务 failed）。"""

    def __init__(self, seq: int, key: str, attempts: int, cause: BaseException):
        super().__init__(f'step {seq} ({key!r}) 在 {attempts} 次尝试后失败: {cause}')
        self.seq = seq
        self.key = key
        self.attempts = attempts
        self.cause = cause


def _jsonable(value: Any) -> Any:
    """保证可 JSON 序列化；不可序列化的值降级为 {'repr': ...}（绝不因序列化崩溃丢事件）。"""
    try:
        json.dumps(value, ensure_ascii=False)
        return value
    except (TypeError, ValueError):
        return {'repr': repr(value)}


@dataclass
class RunContext:
    """执行器运行上下文（§7）：emit/检查点/暂停与取消事件/inputs/resume_from_seq。

    注意：Python 3.9 的 asyncio.Event 在构造期绑定事件循环，events 必须在
    目标 loop 内创建后传入（__main__.runner_main 与测试的 async fixture 均如此）。
    """

    emit: Callable[[dict], None]
    checkpoints_path: Optional[Path] = None
    pause_event: Optional[asyncio.Event] = None
    cancel_event: Optional[asyncio.Event] = None
    resume_signal: Optional[asyncio.Event] = None
    inputs: Dict[str, Any] = field(default_factory=dict)
    resume_from_seq: int = 0
    current_seq: int = 0  # 最近执行的步骤号（error 事件定位用）
    task_id: str = ''  # job 的 task_id（W3：AI 幂等键 {task_id}:{seq} 用）
    # 执行器私有草稿区：随 ctx 生命周期保持（attention 重放/多次 run_step 间共享；
    # 跨进程重启不保持——需持久的状态必须走检查点）。
    scratch: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._checkpoints: Optional[List[dict]] = None

    # ── 检查点 ────────────────────────────────────────────────────────────
    @property
    def checkpoints(self) -> List[dict]:
        if self._checkpoints is None:
            self._checkpoints = read_checkpoints(self.checkpoints_path) if self.checkpoints_path else []
        return self._checkpoints

    def step_completed(self, seq: int) -> bool:
        """该步是否已完成（job 的 resume_from_seq 或检查点文件任一来源命中即算）。"""
        if seq <= self.resume_from_seq:
            return True
        return any(cp.get('seq') == seq for cp in self.checkpoints)

    def step_state(self, seq: int) -> Any:
        """取该步检查点里的 state（无则 None）——跨步/续跑传递中间结果。"""
        for cp in self.checkpoints:
            if cp.get('seq') == seq:
                raw = cp.get('state_json')
                if isinstance(raw, str):
                    try:
                        return json.loads(raw)
                    except ValueError:
                        return None
                return raw
        return None

    def step_detail(self, seq: int) -> Any:
        """该步 run_step 的返回值（检查点 state['detail']）；兼容裸值。"""
        state = self.step_state(seq)
        if isinstance(state, dict) and 'detail' in state:
            return state['detail']
        return state

    def checkpoint(self, seq: int, key: str, state: Any) -> None:
        """记录步骤完成检查点（{seq,key,state_json} 一行，§6）。"""
        state_json = state if isinstance(state, str) else json.dumps(_jsonable(state), ensure_ascii=False)
        rec = {'seq': seq, 'key': key, 'state_json': state_json}
        if self.checkpoints_path is not None:
            append_checkpoint(self.checkpoints_path, rec)
        if self._checkpoints is not None:
            self._checkpoints.append(rec)

    # ── 控制状态查询 / 等待 ───────────────────────────────────────────────
    def is_stopping(self) -> bool:
        """stopping 状态查询：已收到 cancel 即处于 stopping 中间态。"""
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    def is_paused(self) -> bool:
        return bool(self.pause_event is not None and self.pause_event.is_set())

    async def sleep_interruptible(self, seconds: float) -> None:
        """可中断睡眠：cancel（stopping）立即打断并抛 CancelledError；pause 不打断
        （暂停语义 = 完成当前步，§6）。无 cancel_event（单测替身）退化为普通 sleep。"""
        if self.cancel_event is None:
            await asyncio.sleep(seconds)
            return
        if self.cancel_event.is_set():
            raise asyncio.CancelledError()
        try:
            await asyncio.wait_for(self.cancel_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            return
        raise asyncio.CancelledError()  # 睡眠期间收到 cancel

    async def wait_resume_or_cancel(self) -> None:
        """paused / waiting_user 共用的可中断等待：resume 或 cancel 任一到达即返回；
        由调用方随后检查 is_stopping() 决定走向。"""
        if self.resume_signal is None or self.cancel_event is None:
            await asyncio.sleep(0)
            return
        if self.resume_signal.is_set() or self.cancel_event.is_set():
            return
        waiters = [asyncio.ensure_future(self.resume_signal.wait()),
                   asyncio.ensure_future(self.cancel_event.wait())]
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waiters:
                w.cancel()


class Executor:
    """执行器抽象：子类实现 run() 返回 result payload（dict）。"""

    async def run(self, ctx: RunContext) -> dict:
        raise NotImplementedError

    async def run_step(self, ctx: RunContext, seq: int, key: str, fn: Callable[[RunContext], Any],
                       *, timeout_s: Optional[float] = None, max_attempts: int = 1) -> Any:
        """步骤模板：暂停门 → step 事件 → 执行（可超时）→ 检查点 → step done。

        - 已完成步（resume_from_seq 或检查点命中）：直接返回检查点 state，不重执行。
        - 超时计入 attempt（§7），重试耗尽抛 StepFailed。
        - AttentionRequired / CancelledError 原样上抛（人工介入与停止不做重试兜底）。
        """
        if ctx.step_completed(seq):
            return ctx.step_detail(seq)

        # 暂停门：停在步间（当前步已 checkpoint，下一步未开始）
        if ctx.is_paused() and not ctx.is_stopping():
            ctx.emit({'type': protocol.EVT_STATUS, 'status': protocol.STATUS_PAUSED})
            await ctx.wait_resume_or_cancel()
            if not ctx.is_stopping():
                ctx.emit({'type': protocol.EVT_STATUS, 'status': protocol.STATUS_RUNNING})

        ctx.current_seq = seq
        attempts = 0
        while True:
            attempts += 1
            ctx.emit(protocol.step_event(seq, key, protocol.STEP_STATUS_RUNNING, attempt=attempts))
            try:
                if timeout_s is not None:
                    detail = await asyncio.wait_for(fn(ctx), timeout=timeout_s)
                else:
                    detail = await fn(ctx)
            except AttentionRequired:
                raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 步内异常（含 TimeoutError）→ 计入 attempt 重试
                if attempts >= max_attempts:
                    ctx.emit(protocol.step_event(seq, key, protocol.STEP_STATUS_FAILED, attempt=attempts,
                                                 detail={'error': str(exc) or type(exc).__name__}))
                    raise StepFailed(seq, key, attempts, exc)
                ctx.emit({'type': protocol.EVT_LOG, 'level': 'warn',
                          'msg': f'step {seq} ({key}) 第 {attempts} 次尝试失败: {exc}，重试'})
                continue
            detail = _jsonable(detail)
            ctx.checkpoint(seq, key, {'detail': detail, 'attempts': attempts})
            ctx.emit(protocol.step_event(seq, key, protocol.STEP_STATUS_DONE, attempt=attempts, detail=detail))
            return detail
