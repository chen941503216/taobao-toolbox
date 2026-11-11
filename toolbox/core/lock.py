"""内核持有的跨进程锁；进程崩溃自动释放，不依赖 PID 存活猜测。"""
import json
import os
import socket
from datetime import datetime, timezone
from pathlib import Path


class LockOccupied(RuntimeError):
    pass


class SingleInstanceLock:
    def __init__(self, path):
        self.path = Path(path)
        self._file = None
        self.recovered_stale = False
        self.owner = None

    def acquire(self):
        if self._file is not None:
            raise LockOccupied("当前实例已经持有运行锁")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        # Windows 字节区间锁需要有一个字节；追加模式避免改写其他持有者。
        if self.path.stat().st_size == 0:
            handle.write(b" ")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            try:
                # Windows 被锁的字节不可读；身份元数据放在锁字节之后。
                handle.seek(1)
                raw = handle.read().decode("utf-8", errors="replace").strip()
                try:
                    owner = json.loads(raw)
                    detail = "进程 {pid}，机器 {host}，开始时间 {started_at}".format(**owner)
                except (ValueError, KeyError, TypeError):
                    detail = "持有者信息暂不可读"
            finally:
                handle.close()
            raise LockOccupied("已有运行占用锁：{}（{}）".format(detail, self.path)) from exc
        try:
            handle.seek(1)
            self.recovered_stale = bool(handle.read().strip())
            self.owner = {"pid": os.getpid(), "host": socket.gethostname(),
                          "started_at": datetime.now(timezone.utc).isoformat()}
            handle.seek(1)
            handle.truncate()
            handle.write(json.dumps(self.owner, ensure_ascii=False).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
            self._file = handle
            return self
        except BaseException:
            handle.close()
            raise

    def release(self):
        handle = self._file
        if handle is None:
            return
        try:
            # 不 unlink：删除正在使用的 inode 会让第三个进程绕过锁。
            handle.seek(1)
            handle.truncate()
            handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
            self._file = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
