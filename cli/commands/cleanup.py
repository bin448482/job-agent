"""校验消息清理参数并执行只读 dry-run，或在删除动作校准前返回安全失败。"""

from __future__ import annotations

import uuid
from typing import Any

from actions.boss import BossActions
from actions.device import AndroidAdbDevice, TraceContext
from config.settings import Settings
from workflows.boss.message_cleanup import run_message_cleanup

from .._output import emit_json as _emit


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
        "not_performed": 0,
        "unknown": 0,
        "filter_active": None,
        "final_page": "unknown",
    }


def cleanup_not_calibrated(operation_id: str) -> dict[str, Any]:
    """构造非 dry-run 的固定安全失败结果，不接触设备或配置。"""

    return {
        "workflow": "message_cleanup",
        "operation_id": operation_id,
        "status": "failed",
        "reason": "deletion_not_calibrated",
        "dry_run": False,
    }


def cleanup_command(args: Any) -> int:
    """校验清理参数后执行只读扫描；未校准的删除模式始终先拒绝。"""

    operation_id = new_cleanup_operation_id()
    dry_run = bool(getattr(args, "dry_run", False))
    if not dry_run:
        return _emit(cleanup_not_calibrated(operation_id), 1)

    reason = cleanup_argument_error(args)
    if reason is not None:
        return _emit(cleanup_failure(operation_id, reason, dry_run=True), 2)

    settings = getattr(args, "settings", None)
    if not isinstance(settings, Settings):
        return _emit(cleanup_failure(operation_id, "settings_missing", dry_run=True), 2)
    if type(settings.message_cleanup_days) is not int or settings.message_cleanup_days <= 0:
        return _emit(cleanup_failure(operation_id, "cleanup_days_invalid", dry_run=True), 2)

    try:
        trace = TraceContext.create(log_dir=settings.trace_log_dir)
        device = AndroidAdbDevice(
            getattr(args, "serial").strip(), config=settings.to_adb_config(), trace=trace,
        )
        actions = BossActions(device, boss_package=settings.boss_package)
        result = run_message_cleanup(
            actions,
            deletion_days=settings.message_cleanup_days,
            dry_run=True,
            operation_id=operation_id,
            timeout_s=float(getattr(args, "max_seconds", 600)),
        )
    except Exception:
        return _emit(cleanup_failure(operation_id, "workflow_setup_failed", dry_run=True), 1)

    return _emit(result, 0 if result.get("status") == "completed" else 1)


__all__ = [
    "cleanup_argument_error",
    "cleanup_command",
    "cleanup_failure",
    "cleanup_not_calibrated",
    "new_cleanup_operation_id",
]
