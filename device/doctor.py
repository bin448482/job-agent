"""提供 D0 的只读主机 ADB 和连接诊断。"""

from __future__ import annotations

import time
from dataclasses import dataclass

from .android_adb import _run_adb, _validate_timeout, list_devices
from .interface import AdbConfig, Device, DeviceError
from .trace import TraceContext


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
