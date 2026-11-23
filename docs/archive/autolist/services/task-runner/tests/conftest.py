"""测试共用 fixture（精简版：只留 fake_ctx）。"""
import asyncio

import pytest


@pytest.fixture
async def fake_ctx(tmp_path):
    """进程内 RunContext（事件捕获）。async fixture：asyncio.Event 须在运行中的 loop 内创建（3.9 语义）。"""
    from task_runner.executor_base import RunContext
    events = []
    ctx = RunContext(
        emit=events.append,
        checkpoints_path=tmp_path / 'checkpoints.jsonl',
        pause_event=asyncio.Event(),
        cancel_event=asyncio.Event(),
        resume_signal=asyncio.Event(),
        inputs={},
        resume_from_seq=0,
    )
    ctx.events = events
    return ctx
