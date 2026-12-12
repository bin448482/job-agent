"""校验消息清理参数并执行只读 dry-run 或有删除副作用的正式清理批次。"""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path
from typing import Any

from actions.boss import BossActions
from actions.device import AndroidAdbDevice, TraceContext
from config.settings import Settings
from database.models import OperationRecord, now_local_iso
from database.queries import insert_model, open_db, transaction
from workflows.boss.message_cleanup import (
    run_message_cleanup,
    run_message_cleanup_delete,
)
from workflows.context import RunContext

from .._output import emit_json as _emit


_REQUIRED_TABLES = frozenset({
    "jobs", "job_listing_aliases", "job_discoveries", "hr_conversations",
    "hr_messages", "operation_records", "workflow_decisions",
})

_UNSUPPORTED_OPTIONS = (
    ("db", "db_unsupported"),
    ("max_conversations", "max_conversations_unsupported"),
    ("manual", "manual_unsupported"),
    ("action", "action_unsupported"),
    ("expect_conversation", "expect_conversation_unsupported"),
    ("authorize_replies", "authorize_replies_unsupported"),
    ("authorize_resume", "authorize_resume_unsupported"),
    ("authorize_wechat", "authorize_wechat_unsupported"),
    ("authorize_phone", "authorize_phone_unsupported"),
    ("evidence_dir", "evidence_dir_unsupported"),
    ("profile", "profile_unsupported"),
)


def new_cleanup_operation_id() -> str:
    """生成一次清理运行的操作标识，不包含设备或用户数据。"""

    return f"message-cleanup-{uuid.uuid4().hex}"


def cleanup_argument_error(args: Any) -> str | None:
    """返回清理 CLI 的首个参数错误码，供设置加载前快速失败。"""

    serial = getattr(args, "serial", None)
    if not isinstance(serial, str) or not serial.strip():
        return "serial_required"
    max_seconds = getattr(args, "max_seconds", 600)
    if type(max_seconds) is not int or max_seconds <= 0:
        return "max_seconds_invalid"
    dry_run = bool(getattr(args, "dry_run", False))
    delete = bool(getattr(args, "delete", False))
    if dry_run and delete:
        return "dry_run_delete_conflict"
    if not dry_run and not delete:
        return "mode_required"
    for attribute, reason in _UNSUPPORTED_OPTIONS:
        value = getattr(args, attribute, None)
        if attribute in {
            "manual", "authorize_replies", "authorize_resume", "authorize_wechat",
            "authorize_phone",
        }:
            if value is True:
                return reason
        elif value is not None:
            return reason
    return None


def cleanup_failure(operation_id: str | None, reason: str, *, dry_run: bool) -> dict[str, Any]:
    """构造不含设备文本、聊天正文或本机路径的清理失败摘要。"""

    return {
        "workflow": "message_cleanup",
        "operation_id": operation_id,
        "status": "failed",
        "reason": reason,
        "dry_run": dry_run,
        "cleanup_days": 0,
        "filter_applied": None,
        "scan_complete": False,
        "scanned_conversations": 0,
        "eligible_conversations": 0,
        "deleted": 0,
        "skipped_recent": 0,
        "skipped_timestamp_unknown": 0,
        "skipped_identity_incomplete": 0,
        "skipped_identity_ambiguous": 0,
        "skipped_unsupported_kind": 0,
        "pending_unread": 0,
        "unread_unknown": 0,
        "relocated_skipped": 0,
        "not_performed": 0,
        "unknown": 0,
        "audit_failed": 0,
        "filter_restore_failed": False,
        "final_page": "unknown",
        "evidence_ref": None,
    }


def _run_dry_run(args: Any, settings: Settings, operation_id: str) -> dict[str, Any]:
    """构造只读扫描设备依赖并返回 dry-run 结果，调用方据此决定退出码。"""

    trace = TraceContext.create(log_dir=settings.trace_log_dir)
    device = AndroidAdbDevice(
        getattr(args, "serial").strip(), config=settings.to_adb_config(), trace=trace,
    )
    actions = BossActions(device, boss_package=settings.boss_package)
    return run_message_cleanup(
        actions,
        deletion_days=settings.message_cleanup_days,
        dry_run=True,
        operation_id=operation_id,
        timeout_s=float(getattr(args, "max_seconds", 600)),
    )


def _run_delete(args: Any, settings: Settings, operation_id: str) -> dict[str, Any]:
    """打开既有业务库、登记 operation、运行删除批次并在结束后落终态。"""

    connection = None
    try:
        try:
            connection = open_db(settings.db_path, initialize=False, create=False)
            integrity = connection.execute("PRAGMA quick_check").fetchall()
            tables = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        except (OSError, sqlite3.Error, ValueError):
            return cleanup_failure(operation_id, "database_unavailable", dry_run=False)
        if len(integrity) != 1 or integrity[0][0] != "ok" or not _REQUIRED_TABLES.issubset(tables):
            return cleanup_failure(operation_id, "database_unavailable", dry_run=False)
        ctx = RunContext(
            connection=connection,
            operation_id=operation_id,
            max_seconds=int(getattr(args, "max_seconds", 600)),
            authorization_sources=getattr(args, "authorization_sources", {}),
        )
        try:
            with transaction(connection):
                insert_model(connection, OperationRecord(
                    operation_id=operation_id,
                    platform="boss",
                    workflow_id="message_cleanup",
                    started_at=ctx.now_local(),
                ))
        except sqlite3.Error:
            return cleanup_failure(operation_id, "audit_failed", dry_run=False)
        try:
            trace = TraceContext.create(log_dir=settings.trace_log_dir)
            device = AndroidAdbDevice(
                getattr(args, "serial").strip(), config=settings.to_adb_config(), trace=trace,
            )
            actions = BossActions(device, boss_package=settings.boss_package)
        except Exception:
            return cleanup_failure(operation_id, "workflow_setup_failed", dry_run=False)
        evidence_root = Path(settings.trace_log_dir).parent / "acceptance"
        try:
            result = run_message_cleanup_delete(
                ctx,
                actions,
                cleanup_days=settings.message_cleanup_days,
                operation_id=operation_id,
                timeout_s=float(getattr(args, "max_seconds", 600)),
                evidence_root=evidence_root,
            )
        except Exception:
            return cleanup_failure(operation_id, "workflow_failed", dry_run=False)
        _finalize(connection, operation_id, result)
        return result
    finally:
        if connection is not None:
            connection.close()


def _finalize(connection: sqlite3.Connection, operation_id: str, result: dict[str, Any]) -> None:
    """把本次清理终态写回 operation_records；失败只影响审计，不改变已发生删除。"""

    try:
        with transaction(connection):
            counts = connection.execute(
                """SELECT COUNT(*) AS decisions,
                          COALESCE(SUM(CASE WHEN action_taken = 1 THEN 1 ELSE 0 END), 0) AS actions
                   FROM workflow_decisions WHERE operation_id = ?""",
                (operation_id,),
            ).fetchone()
            connection.execute(
                """UPDATE operation_records SET ended_at = ?, final_status = ?, final_reason = ?,
                   action_count = ?, decisions_count = ? WHERE operation_id = ?""",
                (
                    now_local_iso(),
                    str(result.get("status")),
                    result.get("reason"),
                    int(counts[1]),
                    int(counts[0]),
                    operation_id,
                ),
            )
    except sqlite3.Error:
        return


def cleanup_command(args: Any) -> int:
    """校验清理参数后分别执行只读扫描或正式删除批次，并映射退出码。"""

    operation_id = getattr(args, "operation_id", None) or new_cleanup_operation_id()
    dry_run = bool(getattr(args, "dry_run", False))
    delete = bool(getattr(args, "delete", False))

    reason = cleanup_argument_error(args)
    if reason is not None:
        return _emit(cleanup_failure(operation_id, reason, dry_run=dry_run), 2)

    settings = getattr(args, "settings", None)
    if not isinstance(settings, Settings):
        return _emit(cleanup_failure(operation_id, "settings_missing", dry_run=dry_run), 2)
    if type(settings.message_cleanup_days) is not int or settings.message_cleanup_days <= 0:
        return _emit(cleanup_failure(operation_id, "cleanup_days_invalid", dry_run=dry_run), 2)

    if delete:
        result = _run_delete(args, settings, operation_id)
        return _emit(result, _exit_code(result, delete=True))
    try:
        result = _run_dry_run(args, settings, operation_id)
    except Exception:
        return _emit(cleanup_failure(operation_id, "workflow_setup_failed", dry_run=True), 1)
    return _emit(result, _exit_code(result, delete=False))


def _exit_code(result: dict[str, Any], *, delete: bool) -> int:
    """把清理结果映射为退出码：0 按合同完成、2 参数/配置错、1 其余异常。"""

    status = result.get("status")
    if delete:
        if status == "completed":
            return 0
        return 1
    return 0 if status == "completed" else 1


__all__ = [
    "cleanup_argument_error",
    "cleanup_command",
    "cleanup_failure",
    "new_cleanup_operation_id",
]
