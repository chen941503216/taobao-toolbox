"""运行状态与检查点（implementation-plan §7 表第 5 行）。

转移合法性唯一来源 = yundian_contracts.LEGAL_TRANSITIONS（本文件不重复定义转移表，§3.2.1）。
检查点：每步完成追加一行 JSONL（{seq,key,state_json}），append 即 flush+fsync；
损坏尾行（崩溃留下的半行 JSON）在读侧忽略——该步视为未完成，续跑时重新执行。
"""

import json
import os
from pathlib import Path
from typing import Dict, List, Union

from yundian_contracts import LEGAL_TRANSITIONS, TASK_STATUS

# 别名归一：镜像 contracts TS 侧 normalizeTaskStatus（packages/contracts/src/index.ts:59-82）。
# Python 镜像按 §3.4 只落常量不带函数，故此薄映射表放本文件；canonical 集合仍取自
# yundian_contracts.TASK_STATUS，别名键值与 TS 实现逐一对应，不另造状态。
_STATUS_ALIASES: Dict[str, str] = {
    'canceled': 'cancelled',
    'stopped': 'cancelled',
    'completed': 'success',
    'done': 'success',
    'pausing': 'running',
    'resuming': 'running',
}


def can_transition(a: str, b: str) -> bool:
    """表驱动合法性判定（contracts.LEGAL_TRANSITIONS 唯一来源）。"""
    return b in LEGAL_TRANSITIONS.get(a, ())


def normalize_status(raw: str) -> str:
    """归一化状态别名；canonical 直通，未知 → 'unknown'。"""
    if raw in TASK_STATUS:
        return raw
    return _STATUS_ALIASES.get(raw, 'unknown')


def append_checkpoint(path: Union[str, Path], cp: dict) -> None:
    """原子追加一行检查点：单次 write + flush + fsync（崩溃安全）。"""
    line = json.dumps(cp, ensure_ascii=False)
    with open(path, 'a', encoding='utf-8') as f:
        f.write(line)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())


def read_checkpoints(path: Union[str, Path]) -> List[dict]:
    """读回检查点列表（按文件顺序）。

    容错：空行/坏 JSON 行忽略（现实成因是崩溃截断的尾行）；无 seq 的记录忽略。
    忽略即"该步未完成"→ 续跑会重新执行该步，宁可重做不做假完成。
    """
    p = Path(path)
    if not p.exists():
        return []
    out: List[dict] = []
    with open(p, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and isinstance(obj.get('seq'), int):
                out.append(obj)
    return out
