"""Single-host request throttling. Multi-worker deployments require a shared rate limiter."""
from collections import OrderedDict
import threading
import time

_lock = threading.Lock()
_windows = OrderedDict()


def allow(client: str, limit: int = 30, seconds: int = 60) -> bool:
    # 使用单调时钟衡量窗口经过的秒数；入口和分页请求会传入同一来源地址。
    current = time.monotonic()
    with _lock:
        while _windows and next(iter(_windows.values()))[0] <= current - seconds:
            _windows.popitem(last=False)
        # 每个来源保存窗口开始时间和已用次数。在同一把锁内判断并增加，避免并发请求都看到旧次数。
        start, count = _windows.get(client, (current, 0))
        if count >= limit:
            return False
        _windows[client] = (start, count + 1)
        # 窗口表只存在当前进程内；来源数量超过上限时移除最早的记录。
        if len(_windows) > 10000:
            _windows.popitem(last=False)
        return True
