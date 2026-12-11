"""实现 doctor 环境检查/修复命令与 ADB/数据库/工作流诊断命令。"""

from __future__ import annotations

import argparse
import json
import platform
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, TextIO

from config import ConfigError, Settings, load_settings
from doctor import (
    CheckResult,
    DoctorSettings,
    diagnose_adb,
    diagnose_database,
    diagnose_workflow,
    exit_code_for,
    run_checks,
    run_fixes,
)

SCHEMA_VERSION = "1"


# ---------------------------------------------------------------------------
# 环境检查/修复（check / fix）
# ---------------------------------------------------------------------------


def _status(exit_code: int) -> str:
    """把 doctor 退出码转换为顶层稳定状态。"""
    return {0: "ok", 1: "fail", 2: "config_error"}.get(exit_code, "fail")


def _report(
    command: str,
    checks: Sequence[CheckResult],
    exit_code: int,
    *,
    steps: Sequence[dict[str, object]] = (),
    workflow: str | None = None,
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
    if workflow:
        report["workflow"] = workflow
    return report


def _environment_settings(project_root: Path) -> DoctorSettings:
    """Load doctor configuration from the selected project root while retaining parse failures for reporting."""
    try:
        settings = load_settings(project_root / ".env")
        settings_error = None
    except (ConfigError, OSError, UnicodeError) as error:
        settings = Settings()
        settings_error = str(error) if isinstance(error, ConfigError) else type(error).__name__
    return DoctorSettings(
        project_root=project_root,
        adb_path=settings.adb_path,
        database_path=Path(settings.db_path),
        trace_directory=Path(settings.trace_log_dir),
        app_package=settings.boss_package,
        ime_package=settings.adb_keyboard_package,
        llm_settings=settings,
        settings_error=settings_error,
    )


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
    workflow: str | None = None,
    probe_llm: bool | None = None,
    profile_path: str | Path | None = None,
    output: TextIO | None = None,
) -> int:
    """执行检查或修复；探针 None 按 workflow 默认，False/True 为显式关闭/开启。"""
    if command not in {"check", "fix"}:
        raise ValueError(f"unsupported doctor command: {command}")
    stream = output or sys.stdout
    if workflow not in {None, "unread-messages"}:
        raise ValueError(f"unsupported doctor workflow: {workflow}")
    root = Path.cwd().resolve()
    options = settings or _environment_settings(root)
    if profile_path is not None:
        resolved_profile = Path(profile_path)
        if not resolved_profile.is_absolute():
            resolved_profile = root / resolved_profile
        options = replace(options, workflow_profile_path=resolved_profile.resolve())
    if command != "check" and (probe_llm or options.probe_llm):
        raise ValueError("--probe-llm is supported with doctor check only")
    enabled = (
        command == "check" and (workflow == "unread-messages" or options.probe_llm)
        if probe_llm is None else probe_llm
    )
    options = replace(options, probe_llm=enabled)
    if command == "fix":
        fix_report = run_fixes(options, workflow=workflow)
        checks = fix_report.checks
        exit_code = fix_report.exit_code
        report = _report(
            "doctor fix",
            checks,
            exit_code,
            steps=[step.to_dict() for step in fix_report.steps],
            workflow=workflow,
            project_root=Path(options.project_root or Path.cwd()).resolve(),
        )
    else:
        checks = run_checks(options)
        exit_code = exit_code_for(checks)
        report = _report(
            "doctor check",
            checks,
            exit_code,
            workflow=workflow,
            project_root=Path(options.project_root or Path.cwd()).resolve(),
        )
    if json_output:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True), file=stream)
    else:
        _write_text(report, stream)
    return exit_code


# ---------------------------------------------------------------------------
# ADB/数据库/工作流诊断（status / adb / database / workflow）
# ---------------------------------------------------------------------------


def _report_to_dict(report: Any) -> dict[str, Any]:
    """将诊断报告转换为可序列化的字典。"""
    if hasattr(report, "__dataclass_fields__"):
        result = {}
        for field_name in report.__dataclass_fields__:
            value = getattr(report, field_name)
            if isinstance(value, (tuple, list)):
                result[field_name] = [
                    _report_to_dict(v) if hasattr(v, "__dataclass_fields__") else v
                    for v in value
                ]
            elif hasattr(value, "__dataclass_fields__"):
                result[field_name] = _report_to_dict(value)
            else:
                result[field_name] = value
        return result
    return report


def _format_report(report: Any, format_type: str = "text") -> str:
    """格式化诊断报告输出。"""
    if format_type == "json":
        return json.dumps(_report_to_dict(report), indent=2, ensure_ascii=False)

    lines = []
    if hasattr(report, "operation_id"):
        lines.append(f"Operation ID: {report.operation_id}")
    if hasattr(report, "timestamp"):
        lines.append(f"Timestamp: {report.timestamp:.3f}s")

    if hasattr(report, "checks"):
        lines.append("\nChecks:")
        for check in report.checks:
            status_icon = "✓" if check.status == "ok" else "✗"
            lines.append(f"  {status_icon} {check.name}: {check.evidence}")
            if check.reason:
                lines.append(f"      Reason: {check.reason}")

    if hasattr(report, "is_ok"):
        lines.append(f"\nOverall: {'OK' if report.is_ok else 'FAILED'}")

    return "\n".join(lines)


def doctor_command(args: argparse.Namespace) -> int:
    """执行医生诊断命令（status/adb/database/workflow/monitor）。"""
    subcommand = getattr(args, "subcommand", "status")

    if subcommand == "monitor":
        # 只读观察运行事件日志：不加载 Settings、不写业务库、不操作设备、不调用模型。
        from doctor.monitor import run_monitor

        return run_monitor(
            operation=getattr(args, "operation", None),
            latest=bool(getattr(args, "latest", False)),
            follow=bool(getattr(args, "follow", False)),
            as_json=getattr(args, "format", "text") == "json",
            summary=bool(getattr(args, "summary", False)),
            stop_request=bool(getattr(args, "stop_request", False)),
            steps=int(getattr(args, "steps", 8) or 8),
        )

    settings = getattr(args, "settings", None) or load_settings()
    output_format = getattr(args, "format", "text")

    if subcommand == "adb":
        report = diagnose_adb(timeout_s=settings.default_timeout_s, adb_path=settings.adb_path)
        print(_format_report(report, output_format))
        return 0 if getattr(report, "checks", ()) and all(c.status == "ok" for c in report.checks) else 1

    if subcommand == "database":
        report = diagnose_database(timeout_s=settings.default_timeout_s)
        print(_format_report(report, output_format))
        return 0 if getattr(report, "is_ok", False) else 1

    if subcommand == "workflow":
        report = diagnose_workflow(timeout_s=settings.default_timeout_s)
        print(_format_report(report, output_format))
        return 0 if getattr(report, "is_ok", False) else 1

    reports = {
        "adb": diagnose_adb(timeout_s=settings.default_timeout_s, adb_path=settings.adb_path),
        "database": diagnose_database(timeout_s=settings.default_timeout_s),
        "workflow": diagnose_workflow(timeout_s=settings.default_timeout_s),
    }
    exit_code = 0
    if output_format == "json":
        print(json.dumps({k: _report_to_dict(v) for k, v in reports.items()}, indent=2, ensure_ascii=False))
    else:
        for name, report in reports.items():
            print(f"\n=== {name.upper()} ===")
            print(_format_report(report, "text"))
            if hasattr(report, "is_ok") and not report.is_ok:
                exit_code = 1
            elif hasattr(report, "checks") and not all(c.status == "ok" for c in report.checks):
                exit_code = 1
    return exit_code
