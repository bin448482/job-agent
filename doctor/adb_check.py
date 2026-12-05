"""ADB 和设备连接诊断工具。"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from typing import Any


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


def diagnose_adb(timeout_s: float = 5.0, adb_path: str = "adb") -> DiagnosisReport:
    """诊断 ADB 版本、连接、设备列表。"""

    operation_id = f"adb-diag-{int(time.time() * 1000)}"
    started = time.monotonic()
    checks: list[DiagnosisCheck] = []

    # 检查 ADB 版本
    try:
        result = subprocess.run(
            [adb_path, "version"],
            capture_output=True,
            timeout=timeout_s,
            text=True,
        )
        if result.returncode == 0:
            first_line = next(
                (line.strip() for line in result.stdout.splitlines() if line.strip()),
                "version reported",
            )
            checks.append(DiagnosisCheck("adb_host", "ok", first_line[:160]))
        else:
            checks.append(
                DiagnosisCheck("adb_host", "failed", "ADB version query failed", result.stderr[:160])
            )
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        checks.append(DiagnosisCheck("adb_host", "failed", "ADB not available", str(e)[:160]))

    # 检查设备连接
    try:
        result = subprocess.run(
            [adb_path, "devices", "-l"],
            capture_output=True,
            timeout=timeout_s,
            text=True,
        )
        if result.returncode == 0:
            lines = result.stdout.strip().splitlines()
            devices = [line for line in lines[1:] if line.strip() and not line.startswith("*")]
            if devices:
                evidence = f"{len(devices)} device(s) connected"
            else:
                evidence = "no devices connected"
            checks.append(DiagnosisCheck("adb_connection", "ok", evidence))
        else:
            checks.append(
                DiagnosisCheck("adb_connection", "failed", "ADB device query failed", result.stderr[:160])
            )
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        checks.append(DiagnosisCheck("adb_connection", "failed", "device query unavailable", str(e)[:160]))

    return DiagnosisReport(
        operation_id=operation_id,
        checks=tuple(checks),
        timestamp=time.monotonic() - started,
    )
