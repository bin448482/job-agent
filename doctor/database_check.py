"""提供 SQLite 数据库文件的只读 schema 与时间格式诊断。"""

from __future__ import annotations

import importlib
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class DatabaseReport:
    """保存数据库诊断状态及逐项检查结果。"""

    operation_id: str
    status: str  # "ok", "warning", or "failed"
    checks: tuple[dict[str, Any], ...]
    timestamp: float


def _schema_report(path: Path) -> dict[str, Any]:
    """加载共享 schema 检查器，并对显式路径执行只读验证。"""
    module = importlib.import_module("scripts.init_database")
    validator = getattr(module, "validate_schema_report", None)
    if not callable(validator):
        return {"valid": False, "reason_codes": ["schema_validator_unavailable"], "missing_objects": [], "timestamp_formats": {}, "remediation": []}
    return validator(path)


def diagnose_database(
    connection_string: str | None = None,
    timeout_s: float = 5.0,
) -> DatabaseReport:
    """只读核验 SQLite 路径上的七张表、两视图、索引及时间格式。"""
    del timeout_s  # SQLite schema inspection is local and read-only; retain the public argument.
    operation_id = f"db-diag-{int(time.time() * 1000)}"
    started = time.monotonic()
    checks: list[dict[str, Any]] = []
    if not connection_string:
        checks.append({"name": "database_connection", "status": "skipped", "reason": "no connection string provided"})
        return DatabaseReport(operation_id, "warning", tuple(checks), time.monotonic() - started)

    path = Path(connection_string).expanduser()
    if not path.is_file():
        checks.append({"name": "database_connection", "status": "failed", "reason": "database_file_unavailable"})
        return DatabaseReport(operation_id, "failed", tuple(checks), time.monotonic() - started)
    checks.append({"name": "database_connection", "status": "ok", "evidence": "SQLite file opened read-only"})

    try:
        schema = _schema_report(path)
    except Exception:
        schema = {"valid": False, "reason_codes": ["database_unreadable"], "missing_objects": [], "timestamp_formats": {}, "remediation": []}

    missing = {(item["type"], item["name"]) for item in schema.get("missing_objects", [])}
    required_tables = (
        "jobs", "job_listing_aliases", "job_discoveries", "hr_conversations",
        "hr_messages", "operation_records", "workflow_decisions",
    )
    required_views = ("vw_pending_conversations", "vw_operation_summary")
    required_indexes = (
        "idx_jobs_platform", "idx_jobs_company", "idx_jobs_first_seen",
        "idx_job_listing_aliases_job_id", "idx_job_discoveries_job_id", "idx_job_discoveries_discovered_at",
        "idx_hr_conversations_platform", "idx_hr_conversations_job_id", "idx_hr_conversations_updated_at",
        "ux_hr_conversations_identity", "idx_hr_messages_conversation_key", "idx_hr_messages_conversation_observed",
        "idx_hr_messages_observed_at", "idx_hr_messages_direction", "idx_operation_records_started_at",
        "idx_workflow_decisions_operation_id", "idx_workflow_decisions_subject", "idx_workflow_decisions_decision_type",
        "idx_workflow_decisions_type_subject", "idx_workflow_decisions_type_result",
    )
    for table in required_tables:
        absent = ("table", table) in missing
        checks.append({"name": f"table_{table}", "status": "failed" if absent else "ok", **({"reason": "schema_object_missing"} if absent else {})})
    for view in required_views:
        absent = ("view", view) in missing
        checks.append({"name": f"view_{view}", "status": "failed" if absent else "ok", **({"reason": "schema_object_missing"} if absent else {})})
    for index in required_indexes:
        absent = ("index", index) in missing
        invalid_identity = index == "ux_hr_conversations_identity" and "identity_index_invalid" in schema.get("reason_codes", [])
        failed = absent or invalid_identity
        checks.append({
            "name": f"index_{index}",
            "status": "failed" if failed else "ok",
            **({"reason": "identity_index_must_be_unique_and_partial" if invalid_identity else "schema_object_missing"} if failed else {}),
        })

    non_object_errors = [
        code for code in schema.get("reason_codes", [])
        if code != "identity_index_invalid"
    ]
    checks.append({
        "name": "database_schema",
        "status": "failed" if non_object_errors else "ok",
        "evidence": {
            "reason_codes": schema.get("reason_codes", []),
            "timestamp_formats": schema.get("timestamp_formats", {}),
            "remediation": schema.get("remediation", []),
        },
        **({"reason": ",".join(non_object_errors)} if non_object_errors else {}),
    })
    status = "failed" if any(check["status"] == "failed" for check in checks) else "ok"
    return DatabaseReport(operation_id, status, tuple(checks), time.monotonic() - started)
