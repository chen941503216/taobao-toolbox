"""批次线程的系统防休眠锁；失败不影响页面事务。"""
import ctypes
import logging
import sys

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


class SleepGuard:
    def __init__(self, call=None, *, platform=None, logger=None):
        self.call = call
        self.platform = sys.platform if platform is None else platform
        self.logger = logger or logging.getLogger(__name__).warning

    def _apply(self, flags):
        try:
            call = self.call or ctypes.windll.kernel32.SetThreadExecutionState
            if not call(flags):
                raise OSError("SetThreadExecutionState returned zero")
        except Exception:
            # 系统异常可能夹带环境路径；只记录固定文案，不透传异常。
            try:
                self.logger("系统防休眠 API 调用失败；批次继续安全收尾")
            except Exception:
                pass

    def __enter__(self):
        if self.platform == "win32":
            self._apply(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self.platform == "win32":
            self._apply(ES_CONTINUOUS)
        return False
