"""ADB 和设备连接诊断工具。"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .checks import (
    CheckResult,
    Runner,
    _resolve_adb_executable,
    check_adb_binary,
    check_adb_devices,
    check_adb_server,
)


@dataclass(frozen=True)
class DiagnosisCheck:
    """单项诊断检查结果。"""

    name: str
    status: str  # "ok" or "failed"
    evidence: str
    reason: str | None = None


@dataclass(frozen=True)
class DiagnosisReport:
    """ADB 和设备诊断报告。"""

    operation_id: str
    checks: tuple[DiagnosisCheck, ...]
    timestamp: float


def _to_diagnosis(result: CheckResult) -> DiagnosisCheck:
    """把共享只读 ADB 检查结果映射为诊断条目。"""

    passed = result.status == "PASS"
    return DiagnosisCheck(
        name=result.id,
        status="ok" if passed else "failed",
        evidence=result.summary,
        reason=None if passed else result.remediation,
    )


def diagnose_adb(
    timeout_s: float = 5.0,
    adb_path: str | Path | None = "adb",
    *,
    runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
    project_root: str | Path | None = None,
) -> DiagnosisReport:
    """复用 doctor 只读 ADB 合同诊断二进制、server 与唯一可用设备。

    server 探测只连接既有 endpoint，不启动 ADB server；无设备、多设备、
    unauthorized/offline 或 server 不可用都以 failed 报告。
    """

    operation_id = f"adb-diag-{int(time.time() * 1000)}"
    started = time.monotonic()
    environment = os.environ if environ is None else environ
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    executable = _resolve_adb_executable(adb_path, project_root=root, environ=environment)

    binary = check_adb_binary(executable, environ=environment, runner=runner, timeout=timeout_s)
    server = check_adb_server(
        executable,
        binary_available=binary.status == "PASS",
        environ=environment,
    )
    devices = check_adb_devices(
        executable,
        server_available=server.status == "PASS",
        runner=runner,
        environ=environment,
        timeout=timeout_s,
    )

    return DiagnosisReport(
        operation_id=operation_id,
        checks=(_to_diagnosis(binary), _to_diagnosis(server), _to_diagnosis(devices)),
        timestamp=time.monotonic() - started,
    )
