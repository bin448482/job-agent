"""提供只读设备诊断、局部 ADB 路径调整和能力复验。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
import os
from typing import TYPE_CHECKING

from .android_adb import _run_adb, _validate_timeout, list_devices
from .interface import AdbConfig, Device, DeviceError, DeviceState
from .trace import TraceContext

if TYPE_CHECKING:
    from .android_adb import AndroidAdbDevice


@dataclass(frozen=True)
class DiagnosisCheck:
    """描述一项主机或连接检查的脱敏结果。"""

    name: str
    status: str
    evidence: str
    reason: str | None = None


@dataclass(frozen=True)
class DiagnosisReport:
    """汇总一次只读 doctor 诊断及其 trace 关联信息。"""

    trace_id: str
    operation_id: str
    log_path: str
    related_operation_id: str | None
    checks: tuple[DiagnosisCheck, ...]


@dataclass(frozen=True)
class Adjustment:
    """指定本机已有 ADB 路径；不接受任意命令或脚本。"""

    kind: str
    adb_path: str


@dataclass(frozen=True)
class AdjustmentResult:
    """返回局部配置调整结果；applied 不表示设备已复验通过。"""

    status: str
    changed: bool
    config: AdbConfig
    evidence: str
    trace_id: str
    operation_id: str
    log_path: str


@dataclass(frozen=True)
class VerificationResult:
    """描述只读能力的实际检查结果与 trace 关联。"""

    status: str
    operation: str
    evidence: str
    trace_id: str
    operation_id: str
    log_path: str


def apply_adjustment(
    adjustment: Adjustment,
    *,
    config: AdbConfig,
    trace: TraceContext,
    failed_operation_id: str | None = None,
) -> AdjustmentResult:
    """选择已有可执行 ADB 文件，返回新配置；不运行文件、不改全局环境。"""

    if not isinstance(adjustment, Adjustment):
        raise ValueError("adjustment must be an Adjustment")
    operation_id = trace.new_operation_id()
    trace.record(operation_id=operation_id, operation="apply_adjustment", event="start",
                 related_operation_id=failed_operation_id, parameters={"kind": adjustment.kind})
    selected = config
    status = "needs_user_action"
    evidence = "Adjustment is not implemented"
    if adjustment.kind == "set_adb_path":
        if not isinstance(adjustment.adb_path, str) or not adjustment.adb_path.strip():
            status, evidence = "failed", "ADB path must be a non-empty file path"
        else:
            path = Path(adjustment.adb_path)
            if path.is_file() and os.access(path, os.X_OK):
                selected = AdbConfig(str(path.resolve()))
                status, evidence = "applied", "Local ADB configuration selected; verification required"
            else:
                status, evidence = "failed", "ADB path is not an existing executable file"
    changed = selected != config
    trace.record(operation_id=operation_id, operation="apply_adjustment", event="end",
                 related_operation_id=failed_operation_id, status=status,
                 result_summary={"changed": changed, "evidence": evidence})
    return AdjustmentResult(status, changed, selected, evidence, trace.trace_id, operation_id, trace.log_path)


def verify(device: AndroidAdbDevice, operation: str, *, timeout_s: float = 5.0) -> VerificationResult:
    """只调用具名读取能力；动作报告 unverified，绝不重放输入或导航。"""

    _validate_timeout(timeout_s)
    read_operations = {"get_state", "get_foreground_app", "get_screen_size", "dump_ui", "screenshot"}
    action_operations = {"launch_app", "tap", "swipe", "press_key", "input_text"}
    if not isinstance(operation, str) or operation not in read_operations | action_operations:
        raise ValueError("operation must name a device capability")
    trace = device.trace
    operation_id = trace.new_operation_id()
    trace.record(operation_id=operation_id, operation="verify", event="start", parameters={"operation": operation})
    status, evidence = "unverified", "Action requires a separate observed device test"
    try:
        if operation in read_operations:
            result = getattr(device, operation)(timeout_s=timeout_s)
            status, evidence = "passed", "Read capability completed"
            if operation == "get_state":
                status = "passed" if result is DeviceState.READY else "failed"
                evidence = f"Bound target state: {result.value}"
            elif operation == "get_foreground_app" and result.package is None:
                status, evidence = "unverified", "No foreground application reported"
    except DeviceError as error:
        status, evidence = "failed", f"Read capability failed: {error.reason}"
        trace.record(operation_id=operation_id, operation="verify", event="error",
                     related_operation_id=error.operation_id, status="failed", error_type=type(error).__name__)
    trace.record(operation_id=operation_id, operation="verify", event="end", status=status,
                 result_summary={"operation": operation, "evidence": evidence})
    return VerificationResult(status, operation, evidence, trace.trace_id, operation_id, trace.log_path)


def diagnose(
    *,
    config: AdbConfig,
    trace: TraceContext,
    device: Device | None = None,
    operation: str | None = None,
    failed_operation_id: str | None = None,
    timeout_s: float = 5.0,
) -> DiagnosisReport:
    """只读检查 ADB 版本、设备清单及可选绑定目标状态。"""

    _validate_timeout(timeout_s)
    operation_id = trace.new_operation_id()
    started = time.monotonic()
    trace.record(
        operation_id=operation_id,
        operation="diagnose",
        event="start",
        related_operation_id=failed_operation_id,
        parameters={"operation": operation, "timeout_s": timeout_s},
    )
    checks: list[DiagnosisCheck] = []
    try:
        try:
            version = _run_adb(
                config,
                ["version"],
                timeout_s=timeout_s,
                trace=trace,
                parent_operation_id=operation_id,
            )
            first_line = next((line.strip() for line in version.stdout.splitlines() if line.strip()), "version reported")
            checks.append(DiagnosisCheck("adb_host", "ok", first_line[:160]))
        except DeviceError as error:
            checks.append(DiagnosisCheck("adb_host", "failed", "ADB version query failed", error.reason))

        try:
            devices = list_devices(config=config, trace=trace, timeout_s=timeout_s)
            if devices:
                states = ", ".join(f"{item.state.value}={sum(d.state == item.state for d in devices)}" for item in devices)
                evidence = f"{len(devices)} device(s): {states}"
            else:
                evidence = "no devices connected"
            checks.append(DiagnosisCheck("adb_connection", "ok", evidence))
        except DeviceError as error:
            checks.append(DiagnosisCheck("adb_connection", "failed", "ADB device query failed", error.reason))

        if device is not None:
            try:
                state = device.get_state(timeout_s=timeout_s)
                checks.append(DiagnosisCheck("bound_device", "ok", f"bound target state: {state.value}"))
            except DeviceError as error:
                checks.append(DiagnosisCheck("bound_device", "failed", "bound target query failed", error.reason))
    finally:
        trace.record(
            operation_id=operation_id,
            operation="diagnose",
            event="end",
            related_operation_id=failed_operation_id,
            status="ok",
            duration_ms=int((time.monotonic() - started) * 1000),
            result_summary={"check_count": len(checks)},
        )

    return DiagnosisReport(
        trace_id=trace.trace_id,
        operation_id=operation_id,
        log_path=trace.log_path,
        related_operation_id=failed_operation_id,
        checks=tuple(checks),
    )
