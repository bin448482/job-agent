"""实现 doctor check/fix 命令及其稳定文本、JSON 输出。"""

from __future__ import annotations

import json
import platform
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from doctor import CheckResult, DoctorSettings, exit_code_for, run_checks, run_fixes

SCHEMA_VERSION = "1"


def _status(exit_code: int) -> str:
    """把 doctor 退出码转换为顶层稳定状态。"""
    return {0: "ok", 1: "fail", 2: "config_error"}.get(exit_code, "fail")


def _report(
    command: str,
    checks: Sequence[CheckResult],
    exit_code: int,
    *,
    steps: Sequence[dict[str, object]] = (),
    project_root: Path,
) -> dict[str, object]:
    """创建文本和 JSON 共用的 doctor 结果对象。"""
    report: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "command": command,
        "status": _status(exit_code),
        "exit_code": exit_code,
        "project_root": str(project_root),
        "platform": platform.system().lower() or sys.platform,
        "checks": [result.to_dict() for result in checks],
    }
    if steps:
        report["steps"] = list(steps)
    return report


def _write_text(report: dict[str, object], output: TextIO) -> None:
    """输出人类可读检查结果，且使用 JSON 同一份汇总数据。"""
    command = report["command"]
    print(f"{command}: {str(report['status']).upper()} (exit code {report['exit_code']})", file=output)
    for step in report.get("steps", []):
        print(f"[{step['status']}] {step['id']}: {step['summary']}", file=output)
    for check in report["checks"]:
        status = check["status"]
        line = f"[{status}] {check['id']}: {check['summary']}"
        print(line, file=output)
        if check.get("remediation"):
            print(f"  remediation: {check['remediation']}", file=output)
    print(f"exit_code={report['exit_code']}", file=output)


def run_doctor(
    command: str,
    *,
    json_output: bool = False,
    settings: DoctorSettings | None = None,
    output: TextIO | None = None,
) -> int:
    """执行 doctor check 或 fix，并将结果写入指定输出流。"""
    if command not in {"check", "fix"}:
        raise ValueError(f"unsupported doctor command: {command}")
    stream = output or sys.stdout
    options = settings or DoctorSettings(project_root=Path.cwd().resolve())
    if command == "fix":
        fix_report = run_fixes(options)
        checks = fix_report.checks
        exit_code = fix_report.exit_code
        report = _report(
            "doctor fix",
            checks,
            exit_code,
            steps=[step.to_dict() for step in fix_report.steps],
            project_root=Path(options.project_root or Path.cwd()).resolve(),
        )
    else:
        checks = run_checks(options)
        exit_code = exit_code_for(checks)
        report = _report(
            "doctor check",
            checks,
            exit_code,
            project_root=Path(options.project_root or Path.cwd()).resolve(),
        )
    if json_output:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True), file=stream)
    else:
        _write_text(report, stream)
    return exit_code

\n