"""离线运行资源与进程锁。"""
from .lock import LockOccupied, SingleInstanceLock

__all__ = ["LockOccupied", "SingleInstanceLock"]
