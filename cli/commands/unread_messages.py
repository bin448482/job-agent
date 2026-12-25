"""校验未读工作流共享预检后创建设备与数据库资源并输出 JSON。"""

from __future__ import annotations

import sys
import uuid
from dataclasses import replace
from typing import Any

from actions.boss import BossActions
from config.settings import Settings
from database.queries import open_db
from actions.device import AndroidAdbDevice, TraceContext
from workflows.context import RunContext

from .._output import emit_json as _emit
from ._workflow_support import (
    _REQUIRED_TABLES as _REQUIRED_TABLES,
    check_existing_database,
    run_shared_preflight,
)


def new_operation_id() -> str:
    """生成一次未读工作流的操作标识，供分派日志与结果 JSON 共用同一 ID。"""

    return f"unread-{uuid.uuid4().hex}"


def unread_messages_command(args: Any) -> int:
    """未读工作流先运行共享预检，成功后才打开数据库或构建设备动作。"""

    operation_id = getattr(args, "operation_id", None) or new_operation_id()
    settings: Settings = getattr(args, "settings")
    db_override = getattr(args, "db", None)
    if db_override is not None:
        settings = replace(settings, db_path=db_override)
    max_seconds = getattr(args, "max_seconds", 600)
    serial = getattr(args, "serial", None)
    raw_limit = getattr(args, "max_conversations", None)
    max_conversations: int | None = None
    if raw_limit is not None:
        try:
            max_conversations = int(raw_limit)
        except (TypeError, ValueError):
            return _emit(_failed(
                operation_id, "max_conversations_invalid",
                max_conversations=None,
            ), 2)
        if max_conversations <= 0:
            return _emit(_failed(
                operation_id, "max_conversations_invalid",
                max_conversations=None,
            ), 2)
    if type(max_seconds) is not int or max_seconds < 0:
        return _emit(_failed(
            operation_id, "max_seconds_invalid",
            max_conversations=max_conversations,
        ), 2)
    unlimited_seconds = max_seconds == 0
    effective_max_seconds = None if unlimited_seconds else max_seconds
    if not isinstance(serial, str) or not serial.strip():
        return _emit(_failed(
            operation_id, "serial_required",
            max_conversations=max_conversations,
        ), 2)

    profile, reason, blocking_codes = run_shared_preflight(
        settings, getattr(args, "profile", None),
    )
    if reason is not None:
        payload = _failed(
            operation_id, reason, max_conversations=max_conversations,
        )
        if blocking_codes is not None:
            payload["preflight_errors"] = list(blocking_codes)
        return _emit(payload, 2)
    from workflows.boss.unread_messages import run_unread_message_batch

    connection = None
    try:
        connection, database_failure = check_existing_database(
            settings.db_path, open_db=open_db,
        )
        if database_failure is not None:
            return _emit(_failed(
                operation_id, database_failure,
                max_conversations=max_conversations,
            ), 1)
        trace = TraceContext.create(log_dir=settings.trace_log_dir)
        device = AndroidAdbDevice(
            serial.strip(), config=settings.to_adb_config(), trace=trace,
        )
        actions = BossActions(device, boss_package=settings.boss_package)
        ctx = RunContext(
            connection=connection,
            operation_id=operation_id,
            max_seconds=effective_max_seconds,
            timeout_s=max(60.0, settings.default_timeout_s),
            authorization_sources=getattr(args, "authorization_sources", {}),
        )
        result = run_unread_message_batch(
            ctx,
            actions,
            settings=settings,
            profile=profile,
            authorize_replies=bool(getattr(args, "authorize_replies", False)),
            authorize_resume=bool(getattr(args, "authorize_resume", False)),
            authorize_wechat=bool(getattr(args, "authorize_wechat", False)),
            authorize_phone=bool(getattr(args, "authorize_phone", False)),
            authorize_delete_rejected=bool(
                getattr(args, "authorize_delete_rejected", False)
            ),
            keyboard_package=settings.adb_keyboard_package,
            max_conversations=max_conversations,
            max_seconds=effective_max_seconds,
        )
        pending_questions = result.get("pending_fact_questions", 0)
        if isinstance(pending_questions, int) and pending_questions > 0:
            print(
                f"有 {pending_questions} 条待补事实，运行 python -m cli profile pending 查看",
                file=sys.stderr,
            )
        exit_code = 0 if result["status"] in {"completed", "partial"} else 1
        return _emit(result, exit_code)
    except Exception:
        return _emit(_failed(
            operation_id, "workflow_setup_failed",
            max_conversations=max_conversations,
        ), 1)
    finally:
        if connection is not None:
            connection.close()


def _failed(
    operation_id: str,
    reason: str,
    *,
    max_conversations: int | None = None,
) -> dict[str, Any]:
    """构造不含配置、模型原文或消息正文的启动失败结果。"""

    payload: dict[str, Any] = {
        "workflow": "unread_messages",
        "operation_id": operation_id,
        "status": "failed",
        "reason": reason,
        "preflight_errors": [],
        "counts": {},
        "unread_remaining": None,
        "unresolved_pending": 0,
        "final_page": "unknown",
    }
    if max_conversations is not None:
        payload.update({
            "execution_mode": "decision",
            "conversation_limit": max_conversations,
            "capture_count": 0,
        })
    return payload


__all__ = ["unread_messages_command"]
