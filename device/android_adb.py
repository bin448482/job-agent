"""实现 D0 的 Android/ADB 设备发现、显式绑定和状态查询。"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from math import isfinite
from typing import Sequence

from .interface import (
    AdbConfig,
    DeviceError,
    DeviceInfo,
    DeviceOperationError,
    DeviceState,
    DeviceTimeoutError,
)
from .trace import TraceContext


_KNOWN_STATES = {
    "device": DeviceState.READY,
    "offline": DeviceState.OFFLINE,
    "unauthorized": DeviceState.UNAUTHORIZED,
}


@dataclass(frozen=True)
class _CommandResult:
    """保存一次 ADB 主机命令的文本结果。"""

    stdout: str
    stderr: str
    returncode: int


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


def _run_adb(
    config: AdbConfig,
    args: Sequence[str],
    *,
    timeout_s: float,
    trace: TraceContext,
    parent_operation_id: str,
    serial: str | None = None,
    text: bool = True,
) -> _CommandResult:
    """执行一条无 shell 的 ADB 命令并将子操作关联到父操作。"""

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
        raise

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
    """绑定一个显式 ADB serial，并提供 D0 的只读状态查询。"""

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
            raise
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
