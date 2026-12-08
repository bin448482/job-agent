"""实现绑定 Android 设备的应用启动、触控和基础按键动作。"""

from __future__ import annotations

import re
import time
from typing import Any

from .android_adb import _device_operation, _validate_timeout
from .interface import DeviceKey, DeviceOperationError


_PACKAGE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+$")
_LAUNCH_FAILURE_MARKERS = (
    "no activities found",
    "monkey aborted",
    "unable to resolve",
    "activity not started",
    "error type 3",
    "exception",
)


def _validate_coordinate(value: int, name: str) -> None:
    """校验屏幕坐标，拒绝 bool 和负数，避免在发出动作后才发现参数错误。"""

    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def _validate_duration(duration_ms: int) -> None:
    """校验滑动持续时间，要求正整数且不把 bool 当作整数。"""

    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms <= 0:
        raise ValueError("duration_ms must be a positive integer")


def _validate_package(package: str) -> None:
    """校验 Android 包名的参数边界，拒绝空白和 shell 控制字符。"""

    if not isinstance(package, str) or not _PACKAGE_NAME.fullmatch(package):
        raise ValueError("package must be a valid Android package name")


def _launch_error(device: Any, reason: str) -> DeviceOperationError:
    """构造启动命令已派发但明确被设备拒绝时的结构化错误。"""

    trace = getattr(device, "trace", None)
    return DeviceOperationError(
        operation="launch_app",
        reason=reason,
        trace_id=getattr(trace, "trace_id", None),
        log_path=getattr(trace, "log_path", None),
        effect_may_have_occurred=True,
        message="application launch was rejected by the device",
    )


def launch_app(
    device: Any, package: str, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
) -> None:
    """启动指定 Android 包；明确找不到活动或失败时抛出设备错误。"""

    _validate_package(package)
    _validate_timeout(timeout_s)
    started_at = time.monotonic()
    with _device_operation(
        device, "launch_app", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        output = device._run_device_command(
            "launch_app",
            [
                "shell",
                "monkey",
                "-p",
                package,
                "-c",
                "android.intent.category.LAUNCHER",
                "1",
            ],
            timeout_s=timeout_s,
            started_at=started_at,
            parent_operation_id=operation_id,
            output="text",
            may_have_side_effects=True,
        )
        if isinstance(output, str):
            lowered = output.casefold()
            if any(marker in lowered for marker in _LAUNCH_FAILURE_MARKERS):
                reason = "target_missing" if any(
                    marker in lowered
                    for marker in ("no activities found", "unable to resolve", "error type 3")
                ) else "command_failed"
                raise _launch_error(device, reason)


def tap(
    device: Any, x: int, y: int, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
) -> None:
    """点击当前设备坐标；坐标非法时在派发前抛出 ValueError。"""

    _validate_coordinate(x, "x")
    _validate_coordinate(y, "y")
    _validate_timeout(timeout_s)
    started_at = time.monotonic()
    with _device_operation(
        device, "tap", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        device._run_device_command(
            "tap",
            ["shell", "input", "tap", str(x), str(y)],
            timeout_s=timeout_s,
            started_at=started_at,
            parent_operation_id=operation_id,
            output="text",
            may_have_side_effects=True,
        )


def swipe(
    device: Any,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    duration_ms: int,
    *,
    timeout_s: float = 5.0,
    parent_operation_id: str | None = None,
) -> None:
    """沿指定坐标路径滑动；不缩短持续时间或自动重试。"""

    for value, name in ((x1, "x1"), (y1, "y1"), (x2, "x2"), (y2, "y2")):
        _validate_coordinate(value, name)
    _validate_duration(duration_ms)
    _validate_timeout(timeout_s)
    started_at = time.monotonic()
    with _device_operation(
        device, "swipe", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        device._run_device_command(
            "swipe",
            ["shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms)],
            timeout_s=timeout_s,
            started_at=started_at,
            parent_operation_id=operation_id,
            minimum_runtime_s=duration_ms / 1000,
            output="text",
            may_have_side_effects=True,
        )


def long_press(
    device: Any,
    x: int,
    y: int,
    duration_ms: int,
    *,
    timeout_s: float = 5.0,
    parent_operation_id: str | None = None,
) -> None:
    """在指定坐标原地按住指定时长；用同点滑动实现，不缩短时长或自动重试。"""

    _validate_coordinate(x, "x")
    _validate_coordinate(y, "y")
    _validate_duration(duration_ms)
    _validate_timeout(timeout_s)
    started_at = time.monotonic()
    with _device_operation(
        device, "long_press", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        device._run_device_command(
            "long_press",
            # 同点滑动是系统输入层可表达“按住”的最小原语；起点终点相同即原地长按。
            ["shell", "input", "swipe", str(x), str(y), str(x), str(y), str(duration_ms)],
            timeout_s=timeout_s,
            started_at=started_at,
            parent_operation_id=operation_id,
            minimum_runtime_s=duration_ms / 1000,
            output="text",
            may_have_side_effects=True,
        )


def press_key(
    device: Any, key: DeviceKey, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
) -> None:
    """发送 BACK、HOME 或 ENTER 基础按键，不扩展未定义按键。"""

    if not isinstance(key, DeviceKey):
        raise ValueError("key must be a supported DeviceKey")
    _validate_timeout(timeout_s)
    started_at = time.monotonic()
    with _device_operation(
        device, "press_key", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        device._run_device_command(
            "press_key",
            ["shell", "input", "keyevent", key.value],
            timeout_s=timeout_s,
            started_at=started_at,
            parent_operation_id=operation_id,
            output="text",
            may_have_side_effects=True,
        )
