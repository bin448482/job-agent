"""提供进程内确定性测试时钟夹具，替代测试中对生产真实 sleep 的等待。"""

from __future__ import annotations

import functools
import time
import unittest
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

_REAL_MONOTONIC = time.monotonic
_FIXED_START = 1000.0
_TestCallable = TypeVar("_TestCallable", bound=Callable[..., Any])


class FakeClock:
    """可手动推进的合成单调时钟；默认固定起点兼容既有 `_FakeClock` 语义。"""

    def __init__(self, now: float | None = None) -> None:
        """建立合成时钟；显式 now 为空时沿用固定起点 1000.0，不读取真实时间。"""

        self.now = _FIXED_START if now is None else float(now)
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """返回当前合成单调时间。"""

        return self.now

    def sleep(self, seconds: float) -> None:
        """记录请求睡眠时长，并仅把合成时间推进 max(0, seconds)，不真实等待。"""

        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)


@contextmanager
def deterministic_clock(clock: FakeClock | None = None) -> Iterator[FakeClock]:
    """把标准 `time` 模块的 monotonic/sleep 临时替换为合成时钟。

    未传入 clock 时在进入时以当前真实 `time.monotonic()` 初始化起点；退出时恢复
    进入前的函数，因此可与既有显式 `patch.object(...time...monotonic/sleep)` 嵌套。
    """

    active = FakeClock(_REAL_MONOTONIC()) if clock is None else clock
    original_monotonic, original_sleep = time.monotonic, time.sleep
    time.monotonic = active.monotonic
    time.sleep = active.sleep
    try:
        yield active
    finally:
        time.monotonic = original_monotonic
        time.sleep = original_sleep


def with_deterministic_clock(function: _TestCallable) -> _TestCallable:
    """为单个测试函数启用确定性时钟；实例方法可通过 `self.clock` 读取本次时钟。"""

    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with deterministic_clock() as clock:
            if args and hasattr(args[0], "__dict__"):
                args[0].clock = clock
            return function(*args, **kwargs)

    return wrapper  # type: ignore[return-value]


class ClockTestCase(unittest.TestCase):
    """在每个测试前建立并在测试后恢复独立的确定性时钟。"""

    clock: FakeClock

    def setUp(self) -> None:
        """进入新的确定性时钟并通过 cleanup 恢复，避免补丁污染其它测试。"""

        super().setUp()
        context = deterministic_clock()
        self._clock_context = context
        self.clock = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
