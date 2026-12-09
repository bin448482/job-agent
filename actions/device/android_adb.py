"""实现 Android/ADB 设备发现、D0 状态查询及 D1-D3 共用传输与 facade。"""

from __future__ import annotations

import os
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from math import isfinite
from typing import Iterator, Literal, Sequence

from .interface import (
    AdbConfig,
    DeviceKey,
    DeviceError,
    DeviceInfo,
    DeviceOperationError,
    DeviceState,
    DeviceTimeoutError,
    ForegroundApp,
    ScreenSize,
)
from .trace import TraceContext


_KNOWN_STATES = {
    "device": DeviceState.READY,
    "offline": DeviceState.OFFLINE,
    "unauthorized": DeviceState.UNAUTHORIZED,
}


@dataclass(frozen=True)
class _CommandResult:
    """保存一次 ADB 主机命令的文本或二进制结果。"""

    stdout: str | bytes
    stderr: str | bytes
    returncode: int


def _adb_subprocess_kwargs() -> dict[str, int]:
    """返回启动 adb 的额外参数；Windows 上抑制控制台窗口弹出，其他平台为空。"""

    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _validate_timeout(timeout_s: float) -> None:
    """校验设备调用总超时，拒绝 bool 和非正数。"""

    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not isfinite(timeout_s)
        or timeout_s <= 0
    ):
        raise ValueError("timeout_s must be a positive number")


def _safe_error_summary(returncode: int) -> str:
    """用退出码概括 ADB 失败，避免 stderr 泄露设备标识或其他正文。"""

    return f"ADB command failed with exit code {returncode}"


def _attach_trace_state(error: DeviceError, trace: TraceContext) -> DeviceError:
    """把当前 trace 可用性附到设备错误上，再原样上抛以保持既有错误语义。"""

    error.trace_available = trace.available
    error.trace_error = trace.error
    return error


@contextmanager
def _device_operation(
    device: AndroidAdbDevice,
    operation: str,
    *,
    timeout_s: float,
    started_at: float,
    parent_operation_id: str | None = None,
) -> Iterator[str]:
    """记录公共设备调用结果，并将派发错误映射到本次调用 ID。"""

    trace = device.trace
    operation_id = trace.new_operation_id()
    trace.record(
        operation_id=operation_id,
        parent_operation_id=parent_operation_id,
        operation=operation,
        event="start",
        device_alias=device.device_alias,
        parameters={"timeout_s": timeout_s},
    )
    try:
        yield operation_id
    except DeviceError as error:
        error.operation = operation
        error.operation_id = operation_id
        error.trace_id = trace.trace_id
        error.log_path = trace.log_path
        trace.record(
            level="ERROR",
            operation_id=operation_id,
            parent_operation_id=parent_operation_id,
            operation=operation,
            event="end",
            device_alias=device.device_alias,
            status="timeout" if isinstance(error, DeviceTimeoutError) else "failed",
            duration_ms=int((time.monotonic() - started_at) * 1000),
            result_summary={"effect_may_have_occurred": error.effect_may_have_occurred},
            error_type=type(error).__name__,
            error_summary=str(error),
        )
        raise _attach_trace_state(error, trace)
    else:
        trace.record(
            operation_id=operation_id,
            parent_operation_id=parent_operation_id,
            operation=operation,
            event="end",
            device_alias=device.device_alias,
            status="ok",
            duration_ms=int((time.monotonic() - started_at) * 1000),
        )


def _run_adb(
    config: AdbConfig,
    args: Sequence[str],
    *,
    timeout_s: float,
    trace: TraceContext,
    parent_operation_id: str,
    serial: str | None = None,
    text: bool = True,
    may_have_side_effects: bool = False,
) -> _CommandResult:
    """执行无 shell 的文本或二进制 ADB 命令并关联父操作及副作用状态。"""

    _validate_timeout(timeout_s)
    command_operation_id = trace.new_operation_id()
    alias = trace.device_alias(serial) if serial else None
    trace.record(
        operation_id=command_operation_id,
        parent_operation_id=parent_operation_id,
        device_alias=alias,
        operation="adb_command",
        event="start",
        parameters={"argv0": "adb", "argument_count": len(args), "binary": not text},
    )
    started = time.monotonic()
    try:
        completed = subprocess.run(
            [config.adb_path, *args],
            shell=False,
            capture_output=True,
            text=text,
            timeout=timeout_s,
            check=False,
            **_adb_subprocess_kwargs(),
        )
    except FileNotFoundError as exc:
        error = DeviceOperationError(
            operation="adb_command",
            reason="adb_unavailable",
            trace_id=trace.trace_id,
            operation_id=parent_operation_id,
            log_path=trace.log_path,
            message="ADB executable was not found",
        )
        trace.record(
            level="ERROR",
            operation_id=command_operation_id,
            parent_operation_id=parent_operation_id,
            device_alias=alias,
            operation="adb_command",
            event="end",
            status="failed",
            duration_ms=int((time.monotonic() - started) * 1000),
            error_type=type(error).__name__,
            error_summary=str(error),
        )
        raise error from exc
    except subprocess.TimeoutExpired as exc:
        error = DeviceTimeoutError(
            operation="adb_command",
            reason="timeout",
            trace_id=trace.trace_id,
            operation_id=parent_operation_id,
            log_path=trace.log_path,
            effect_may_have_occurred=may_have_side_effects,
            message="ADB command timed out",
        )
        trace.record(
            level="ERROR",
            operation_id=command_operation_id,
            parent_operation_id=parent_operation_id,
            device_alias=alias,
            operation="adb_command",
            event="end",
            status="timeout",
            duration_ms=int((time.monotonic() - started) * 1000),
            error_type=type(error).__name__,
            error_summary=str(error),
        )
        raise error from exc
    except OSError as exc:
        error = DeviceOperationError(
            operation="adb_command",
            reason="adb_unavailable",
            trace_id=trace.trace_id,
            operation_id=parent_operation_id,
            log_path=trace.log_path,
            message="ADB could not be executed",
        )
        trace.record(
            level="ERROR",
            operation_id=command_operation_id,
            parent_operation_id=parent_operation_id,
            device_alias=alias,
            operation="adb_command",
            event="end",
            status="failed",
            duration_ms=int((time.monotonic() - started) * 1000),
            error_type=type(error).__name__,
            error_summary=str(error),
        )
        raise error from exc

    if completed.returncode != 0:
        error = DeviceOperationError(
            operation="adb_command",
            reason="command_failed",
            trace_id=trace.trace_id,
            operation_id=parent_operation_id,
            log_path=trace.log_path,
            effect_may_have_occurred=may_have_side_effects,
            message=_safe_error_summary(completed.returncode),
        )
        trace.record(
            level="ERROR",
            operation_id=command_operation_id,
            parent_operation_id=parent_operation_id,
            device_alias=alias,
            operation="adb_command",
            event="end",
            status="failed",
            duration_ms=int((time.monotonic() - started) * 1000),
            error_type=type(error).__name__,
            error_summary=str(error),
            exit_code=completed.returncode,
        )
        raise error

    trace.record(
        operation_id=command_operation_id,
        parent_operation_id=parent_operation_id,
        device_alias=alias,
        operation="adb_command",
        event="end",
        status="ok",
        duration_ms=int((time.monotonic() - started) * 1000),
        result_summary={"stdout_length": len(completed.stdout), "stderr_length": len(completed.stderr)},
        exit_code=completed.returncode,
    )
    return _CommandResult(completed.stdout, completed.stderr, completed.returncode)


def _parse_devices_output(output: str) -> list[DeviceInfo]:
    """解析 `adb devices` 输出并保留未知但结构正确的状态。"""

    devices: list[DeviceInfo] = []
    header_seen = False
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.lower().startswith("list of devices attached"):
            header_seen = True
            continue
        fields = line.split(None, 2)
        if len(fields) < 2 or not fields[0]:
            raise ValueError("invalid adb devices output")
        state = _KNOWN_STATES.get(fields[1], DeviceState.UNKNOWN)
        devices.append(DeviceInfo(serial=fields[0], state=state))
    if not header_seen:
        raise ValueError("adb devices header is missing")
    return devices


def list_devices(
    *,
    config: AdbConfig | None = None,
    trace: TraceContext | None = None,
    timeout_s: float = 5.0,
) -> list[DeviceInfo]:
    """发现本机 ADB 设备；无设备返回空列表，解析失败抛结构化错误。"""

    _validate_timeout(timeout_s)
    actual_config = config or AdbConfig()
    actual_trace = trace or TraceContext.create()
    operation_id = actual_trace.new_operation_id()
    started = time.monotonic()
    actual_trace.record(
        operation_id=operation_id,
        operation="list_devices",
        event="start",
        parameters={"timeout_s": timeout_s},
    )
    try:
        result = _run_adb(
            actual_config,
            ["devices", "-l"],
            timeout_s=timeout_s,
            trace=actual_trace,
            parent_operation_id=operation_id,
        )
        try:
            devices = _parse_devices_output(result.stdout)
        except ValueError as exc:
            raise DeviceOperationError(
                operation="list_devices",
                reason="invalid_output",
                trace_id=actual_trace.trace_id,
                operation_id=operation_id,
                log_path=actual_trace.log_path,
                message="ADB device list could not be parsed",
            ) from exc
    except DeviceError as error:
        actual_trace.record(
            level="ERROR",
            operation_id=operation_id,
            operation="list_devices",
            event="end",
            status="failed",
            duration_ms=int((time.monotonic() - started) * 1000),
            error_type=type(error).__name__,
            error_summary=str(error),
        )
        raise _attach_trace_state(error, actual_trace)

    actual_trace.record(
        operation_id=operation_id,
        operation="list_devices",
        event="end",
        status="ok",
        duration_ms=int((time.monotonic() - started) * 1000),
        result_summary={"device_count": len(devices), "states": [device.state.value for device in devices]},
    )
    return devices


class AndroidAdbDevice:
    """绑定一个显式 ADB serial，并逐阶段提供设备公共操作。"""

    def __init__(
        self,
        serial: str,
        *,
        config: AdbConfig | None = None,
        trace: TraceContext | None = None,
    ) -> None:
        """保存绑定关系，不在构造时启动应用或访问设备。"""

        if not isinstance(serial, str) or not serial.strip():
            raise ValueError("serial must be a non-empty string")
        self.serial = serial
        self.config = config or AdbConfig()
        self.trace = trace or TraceContext.create()
        self.device_alias = self.trace.device_alias(serial)

    def get_state(self, *, timeout_s: float = 5.0) -> DeviceState:
        """查询设备清单并按绑定 serial 返回状态，缺失时返回 disconnected。"""

        _validate_timeout(timeout_s)
        operation_id = self.trace.new_operation_id()
        started = time.monotonic()
        self.trace.record(
            operation_id=operation_id,
            operation="get_state",
            event="start",
            device_alias=self.device_alias,
            parameters={"timeout_s": timeout_s},
        )
        try:
            devices = list_devices(config=self.config, trace=self.trace, timeout_s=timeout_s)
            state = next((device.state for device in devices if device.serial == self.serial), DeviceState.DISCONNECTED)
        except DeviceError as error:
            error.operation = "get_state"
            error.operation_id = operation_id
            error.log_path = self.trace.log_path
            self.trace.record(
                level="ERROR",
                operation_id=operation_id,
                operation="get_state",
                event="end",
                device_alias=self.device_alias,
                status="failed",
                duration_ms=int((time.monotonic() - started) * 1000),
                error_type=type(error).__name__,
                error_summary=str(error),
            )
            raise _attach_trace_state(error, self.trace)
        self.trace.record(
            operation_id=operation_id,
            operation="get_state",
            event="end",
            device_alias=self.device_alias,
            status="ok",
            duration_ms=int((time.monotonic() - started) * 1000),
            result_summary={"state": state.value},
        )
        return state

    def _run_device_command(
        self,
        operation: str,
        args: Sequence[str],
        *,
        timeout_s: float,
        started_at: float | None = None,
        parent_operation_id: str | None = None,
        minimum_runtime_s: float = 0.0,
        output: Literal["text", "bytes"] = "text",
        may_have_side_effects: bool = False,
    ) -> str | bytes:
        """执行一条绑定目标命令；args 是 argv 尾部，返回文本或原始字节并保留追踪与超时语义。"""

        if not isinstance(operation, str) or not operation.strip():
            raise ValueError("operation must be a non-empty string")
        if (
            isinstance(args, (str, bytes))
            or not isinstance(args, Sequence)
            or any(not isinstance(argument, str) for argument in args)
        ):
            raise ValueError("args must be a sequence of strings")
        if output not in ("text", "bytes"):
            raise ValueError("output must be 'text' or 'bytes'")
        if not isinstance(may_have_side_effects, bool):
            raise ValueError("may_have_side_effects must be a bool")
        _validate_timeout(timeout_s)
        if (
            isinstance(minimum_runtime_s, bool)
            or not isinstance(minimum_runtime_s, (int, float))
            or not isfinite(minimum_runtime_s)
            or minimum_runtime_s < 0
        ):
            raise ValueError("minimum_runtime_s must be a non-negative finite number")
        if started_at is not None and (
            isinstance(started_at, bool)
            or not isinstance(started_at, (int, float))
            or not isfinite(started_at)
        ):
            raise ValueError("started_at must be a finite monotonic timestamp")
        operation_id = self.trace.new_operation_id()
        started = time.monotonic()
        budget_started_at = started if started_at is None else started_at
        if budget_started_at > started:
            raise ValueError("started_at must not be in the future")
        remaining_timeout_s = timeout_s - (started - budget_started_at)
        self.trace.record(
            operation_id=operation_id,
            parent_operation_id=parent_operation_id,
            operation=operation,
            event="start",
            device_alias=self.device_alias,
            parameters={
                "timeout_s": timeout_s,
                "remaining_timeout_s": max(0.0, remaining_timeout_s),
                "minimum_runtime_s": minimum_runtime_s,
                "output": output,
                "may_have_side_effects": may_have_side_effects,
            },
        )
        if remaining_timeout_s <= 0 or minimum_runtime_s > remaining_timeout_s:
            error = DeviceTimeoutError(
                operation=operation,
                reason="timeout",
                trace_id=self.trace.trace_id,
                operation_id=operation_id,
                log_path=self.trace.log_path,
                effect_may_have_occurred=False,
                message="ADB command exceeded its remaining timeout budget before dispatch",
                trace_available=self.trace.available,
                trace_error=self.trace.error,
            )
            self.trace.record(
                level="ERROR",
                operation_id=operation_id,
                parent_operation_id=parent_operation_id,
                operation=operation,
                event="end",
                device_alias=self.device_alias,
                status="timeout",
                duration_ms=int((started - budget_started_at) * 1000),
                result_summary={"effect_may_have_occurred": False},
                error_type=type(error).__name__,
                error_summary=str(error),
            )
            raise error
        try:
            result = _run_adb(
                self.config,
                ["-s", self.serial, *args],
                timeout_s=remaining_timeout_s,
                trace=self.trace,
                parent_operation_id=operation_id,
                serial=self.serial,
                text=output == "text",
                may_have_side_effects=may_have_side_effects,
            )
        except DeviceError as error:
            error.operation = operation
            error.operation_id = operation_id
            error.log_path = self.trace.log_path
            self.trace.record(
                level="ERROR",
                operation_id=operation_id,
                parent_operation_id=parent_operation_id,
                operation=operation,
                event="end",
                device_alias=self.device_alias,
                status="timeout" if isinstance(error, DeviceTimeoutError) else "failed",
                duration_ms=int((time.monotonic() - started) * 1000),
                result_summary={"effect_may_have_occurred": error.effect_may_have_occurred},
                error_type=type(error).__name__,
                error_summary=str(error),
            )
            raise _attach_trace_state(error, self.trace)

        self.trace.record(
            operation_id=operation_id,
            parent_operation_id=parent_operation_id,
            operation=operation,
            event="end",
            device_alias=self.device_alias,
            status="ok",
            duration_ms=int((time.monotonic() - started) * 1000),
            result_summary={"output_length": len(result.stdout)},
        )
        return result.stdout

    def get_foreground_app(
        self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> ForegroundApp:
        """委托 D1 前台应用读取实现。"""

        from .read import get_foreground_app

        return get_foreground_app(self, timeout_s=timeout_s, parent_operation_id=parent_operation_id)

    def get_screen_size(
        self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> ScreenSize:
        """委托 D1 屏幕尺寸读取实现。"""

        from .read import get_screen_size

        return get_screen_size(self, timeout_s=timeout_s, parent_operation_id=parent_operation_id)

    def dump_ui(self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None) -> str:
        """委托 D1 UI 层级读取实现。"""

        from .read import dump_ui

        return dump_ui(self, timeout_s=timeout_s, parent_operation_id=parent_operation_id)

    def screenshot(self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None) -> bytes:
        """委托 D1 二进制截图读取实现。"""

        from .read import screenshot

        return screenshot(self, timeout_s=timeout_s, parent_operation_id=parent_operation_id)

    def launch_app(
        self, package: str, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """委托 D2 应用启动实现。"""

        from .actions import launch_app

        return launch_app(self, package, timeout_s=timeout_s, parent_operation_id=parent_operation_id)

    def tap(
        self, x: int, y: int, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """委托 D2 坐标点击实现。"""

        from .actions import tap

        return tap(self, x, y, timeout_s=timeout_s, parent_operation_id=parent_operation_id)

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """委托 D2 滑动实现。"""

        from .actions import swipe

        return swipe(
            self, x1, y1, x2, y2, duration_ms, timeout_s=timeout_s,
            parent_operation_id=parent_operation_id,
        )

    def long_press(
        self,
        x: int,
        y: int,
        duration_ms: int,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """委托 D2 原地长按实现。"""

        from .actions import long_press

        return long_press(
            self, x, y, duration_ms, timeout_s=timeout_s,
            parent_operation_id=parent_operation_id,
        )

    def press_key(
        self, key: DeviceKey, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """委托 D2 基础按键实现。"""

        from .actions import press_key

        return press_key(self, key, timeout_s=timeout_s, parent_operation_id=parent_operation_id)

    def input_text(
        self,
        text: str,
        *,
        method: str = "adb_input",
        keyboard_package: str | None = None,
        replace_existing: bool = False,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """委托 D3 文本输入实现。"""

        from .text_input import ADB_KEYBOARD_PACKAGE, input_text

        return input_text(
            self,
            text,
            method=method,
            keyboard_package=keyboard_package or ADB_KEYBOARD_PACKAGE,
            replace_existing=replace_existing,
            timeout_s=timeout_s,
            parent_operation_id=parent_operation_id,
        )

    def prepare_text_input(
        self,
        keyboard_package: str,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> object:
        """准备指定输入法并返回可供恢复的状态。"""

        from .text_input import prepare_input_method

        return prepare_input_method(
            self, keyboard_package, timeout_s=timeout_s,
            parent_operation_id=parent_operation_id,
        )

    def restore_text_input(
        self,
        session: object,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """恢复 prepare_text_input 返回的原输入法状态。"""

        from .text_input import restore_input_method

        return restore_input_method(
            self, session, timeout_s=timeout_s,
            parent_operation_id=parent_operation_id,
        )
