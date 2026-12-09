"""提供环境诊断（check/fix）与 ADB/数据库/工作流诊断入口。"""

from .checks import (
    CheckResult,
    DoctorSettings,
    check_adb_app,
    check_adb_binary,
    check_adb_devices,
    check_adb_ime,
    check_adb_server,
    check_cwd,
    check_database_file,
    check_database_schema,
    check_database_writable,
    check_env,
    check_imports,
    check_python,
    check_trace_directory,
    exit_code_for,
    run_checks,
)
from .fixer import (
    FixReport,
    FixStep,
    fix_adb_server,
    fix_database,
    fix_directories,
    fix_env,
    run_fixes,
)
from .adb_check import DiagnosisCheck, DiagnosisReport, diagnose_adb
from .database_check import DatabaseReport, diagnose_database
from .workflow_check import WorkflowReport, diagnose_workflow
from .runtime import RuntimeDiagnosis, diagnose_runtime_fault
from .monitor import (
    MonitorSelection,
    build_report,
    render_text,
    run_monitor,
    select_run,
)

__all__ = [
    # 环境检查与修复（main）
    "CheckResult",
    "DoctorSettings",
    "FixReport",
    "FixStep",
    "check_adb_app",
    "check_adb_binary",
    "check_adb_devices",
    "check_adb_ime",
    "check_adb_server",
    "check_cwd",
    "check_database_file",
    "check_database_schema",
    "check_database_writable",
    "check_env",
    "check_imports",
    "check_python",
    "check_trace_directory",
    "exit_code_for",
    "run_checks",
    "fix_adb_server",
    "fix_database",
    "fix_directories",
    "fix_env",
    "run_fixes",
    # ADB/数据库/工作流诊断（feat）
    "DiagnosisCheck",
    "DiagnosisReport",
    "DatabaseReport",
    "WorkflowReport",
    "diagnose_adb",
    "diagnose_database",
    "diagnose_workflow",
    "RuntimeDiagnosis",
    "diagnose_runtime_fault",
    # 运行事件日志观察（monitor）
    "MonitorSelection",
    "build_report",
    "render_text",
    "run_monitor",
    "select_run",
]
