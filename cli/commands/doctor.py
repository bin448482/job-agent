"""医生诊断命令：检查 ADB、数据库、工作流状态。"""

import argparse
import json
import sys
from typing import Any

from config import load_settings

try:
    from doctor import diagnose_adb, diagnose_database, diagnose_workflow
except ImportError:
    # 如果 doctor 模块不可用，使用本地占位符
    diagnose_adb = None
    diagnose_database = None
    diagnose_workflow = None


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

    # 默认文本格式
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
    """执行医生诊断命令。

    支持的子命令：
      - status: 完整诊断报告
      - adb: 仅诊断 ADB 和设备连接
      - database: 仅诊断数据库
      - workflow: 仅诊断工作流
    """
    subcommand = getattr(args, "subcommand", "status")
    settings = getattr(args, "settings", None) or load_settings()
    output_format = getattr(args, "format", "text")

    if subcommand == "adb":
        if diagnose_adb is None:
            print("Error: doctor module not available", file=sys.stderr)
            return 1
        report = diagnose_adb(timeout_s=settings.default_timeout_s, adb_path=settings.adb_path)
        print(_format_report(report, output_format))
        return 0 if getattr(report, "checks", ()) and all(c.status == "ok" for c in report.checks) else 1

    elif subcommand == "database":
        if diagnose_database is None:
            print("Error: doctor module not available", file=sys.stderr)
            return 1
        report = diagnose_database(timeout_s=settings.default_timeout_s)
        print(_format_report(report, output_format))
        return 0 if getattr(report, "is_ok", False) else 1

    elif subcommand == "workflow":
        if diagnose_workflow is None:
            print("Error: doctor module not available", file=sys.stderr)
            return 1
        report = diagnose_workflow(timeout_s=settings.default_timeout_s)
        print(_format_report(report, output_format))
        return 0 if getattr(report, "is_ok", False) else 1

    else:  # status (default)
        reports = {}
        exit_code = 0

        if diagnose_adb:
            reports["adb"] = diagnose_adb(timeout_s=settings.default_timeout_s, adb_path=settings.adb_path)
        if diagnose_database:
            reports["database"] = diagnose_database(timeout_s=settings.default_timeout_s)
        if diagnose_workflow:
            reports["workflow"] = diagnose_workflow(timeout_s=settings.default_timeout_s)

        if output_format == "json":
            print(json.dumps({k: _report_to_dict(v) for k, v in reports.items()}, indent=2, ensure_ascii=False))
        else:
            for name, report in reports.items():
                print(f"\n=== {name.upper()} ===")
                print(_format_report(report, "text"))
                if name == "database" or name == "adb":
                    if hasattr(report, "is_ok") and not report.is_ok:
                        exit_code = 1
                    elif hasattr(report, "checks") and not all(c.status == "ok" for c in report.checks):
                        exit_code = 1

        return exit_code
