"""单会话 HR 工作流命令：运行正式未读图的显式目标模式并输出脱敏 JSON。

与批量 ``unread-messages`` 共用同一套 settings/profile/preflight 与七表审计，
只处理用户指定的会话，不应用筛选、不扫描列表、不补读历史；非拒绝按正式图执行
三项顶部动作和草稿回复，拒绝沿用删除审计分支。默认动作授权由 CLI 参数解析器开启。
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

from actions.boss import BossActions
from actions.device import AndroidAdbDevice, TraceContext
from config.settings import Settings
from database.queries import open_db
from workflows.context import RunContext

from .._output import emit_json
from ._workflow_support import check_existing_database, run_shared_preflight


def new_operation_id() -> str:
    """生成一次单会话回复的操作标识，供分派日志与结果 JSON 共用同一 ID。"""

    return f"unread-reply-{uuid.uuid4().hex}"


def _failed(operation_id: str, reason: str) -> dict[str, Any]:
    """构造不含配置、聊天正文或本机路径的启动失败结果。"""

    return {
        "workflow": "unread_reply",
        "operation_id": operation_id,
        "status": "failed",
        "reason": reason,
        "response_mode": None,
        "intent": None,
        "conversation_key": None,
        "action_result": None,
        "message_key": None,
        "locate_scans": 0,
        "phase_timings": {},
        "recover_stage": None,
        "recovery_reason": None,
        "recovery_attempts": 0,
        "actions": {name: "skipped" for name in ("resume", "wechat", "phone", "reply")},
    }


def unread_reply_command(args: Any) -> int:
    """校验参数与共享预检后，对单个会话执行一次可授权文本回复。"""

    operation_id = getattr(args, "operation_id", None) or new_operation_id()
    settings: Settings = getattr(args, "settings")
    db_override = getattr(args, "db", None)
    if db_override is not None:
        settings = replace(settings, db_path=db_override)
    max_seconds = getattr(args, "max_seconds", 120)
    serial = getattr(args, "serial", None)
    conversation = getattr(args, "conversation", None)
    if not isinstance(serial, str) or not serial.strip():
        return emit_json(_failed(operation_id, "serial_required"), 2)
    if not isinstance(conversation, str) or not conversation.strip():
        return emit_json(_failed(operation_id, "conversation_required"), 2)
    if type(max_seconds) is not int or max_seconds <= 0:
        return emit_json(_failed(operation_id, "max_seconds_invalid"), 2)

    profile, reason, blocking_codes = run_shared_preflight(
        settings, getattr(args, "profile", None),
    )
    if reason is not None:
        payload = _failed(operation_id, reason)
        if blocking_codes is not None:
            payload["preflight_errors"] = list(blocking_codes)
        return emit_json(payload, 2)

    from workflows.boss.unread_reply import _resolve_conversation_key
    from workflows.boss.unread_graph import run_unread_graph

    connection = None
    try:
        connection, database_failure = check_existing_database(
            settings.db_path, open_db=open_db,
        )
        if database_failure is not None:
            return emit_json(_failed(operation_id, database_failure), 1)
        trace = TraceContext.create(log_dir=settings.trace_log_dir)
        device = AndroidAdbDevice(
            serial.strip(), config=settings.to_adb_config(), trace=trace,
        )
        actions = BossActions(device, boss_package=settings.boss_package)
        ctx = RunContext(
            connection=connection,
            operation_id=operation_id,
            max_seconds=max_seconds,
            timeout_s=max(60.0, settings.default_timeout_s),
            authorization_sources=getattr(args, "authorization_sources", {}),
        )
        conversation_key = _resolve_conversation_key(connection, conversation.strip())
        if conversation_key is None:
            payload = {
                "workflow": "unread_reply", "operation_id": operation_id,
                "status": "not_found", "reason": "conversation_not_found",
                "response_mode": None, "intent": None,
                "conversation_key": conversation.strip(), "action_result": "skipped",
                "message_key": None, "locate_scans": 0, "phase_timings": {},
                "recover_stage": None, "recovery_reason": None, "recovery_attempts": 0,
                "actions": {
                    name: "skipped" for name in ("resume", "wechat", "phone", "reply")
                },
            }
            return emit_json(payload, 1)
        result = run_unread_graph(
            connection,
            ctx=ctx,
            actions=actions,
            settings=settings,
            profile=profile,
            business_db_path=settings.db_path,
            authorize_replies=bool(getattr(args, "authorize_replies", True)),
            authorize_resume=bool(getattr(args, "authorize_resume", True)),
            authorize_wechat=bool(getattr(args, "authorize_wechat", True)),
            authorize_phone=bool(getattr(args, "authorize_phone", True)),
            authorize_delete_rejected=bool(getattr(args, "authorize_delete_rejected", True)),
            target_conversation=conversation_key,
            keyboard_package=settings.adb_keyboard_package,
            max_seconds=max_seconds,
        )
        counts = result.get("counts") or {}
        action_status = {
            "resume": _action_status(counts, "resume"),
            "wechat": _action_status(counts, "wechat"),
            "phone": _action_status(counts, "phone"),
            "reply": (
                "performed" if counts.get("replies_sent") else
                "unknown" if result.get("reason") and "unknown" in result["reason"] else
                "not_performed" if result.get("reason") else "skipped"
            ),
        }
        action_unknown = "unknown" in action_status.values()
        graph_status = result.get("status")
        if action_unknown:
            status = "unknown"
        elif result.get("reason") in {"conversation_ref_unavailable", "conversation_identity_ambiguous"}:
            status = "not_found"
        elif result.get("reason") == "reply_authorization_missing":
            status = "blocked"
        elif graph_status != "completed" and result.get("reason") not in {
            None, "unread_items_pending",
        }:
            status = "blocked"
        elif result.get("stage") == "finalized" and graph_status in {"completed", "partial"}:
            status = "sent" if counts.get("replies_sent") else "no_reply"
        else:
            status = "blocked"
        payload = {
            "workflow": "unread_reply", "operation_id": operation_id,
            "status": status, "reason": result.get("reason"),
            "response_mode": result.get("response_mode"), "intent": result.get("intent"),
            "conversation_key": result.get("conversation_key") or conversation_key,
            "action_result": action_status["reply"],
            "message_key": result.get("message_key"), "locate_scans": 0,
            "phase_timings": result.get("phase_timings") or {},
            "recover_stage": result.get("recover_stage"),
            "recovery_reason": result.get("recovery_reason"),
            "recovery_attempts": result.get("recovery_attempts", 0),
            "actions": action_status,
        }
        return emit_json(payload, 0 if status in {"sent", "no_reply"} else 1)
    except Exception as error:
        reason = f"workflow_setup_failed:{type(error).__name__}"
        return emit_json(_failed(operation_id, reason), 1)
    finally:
        if connection is not None:
            connection.close()


__all__ = ["new_operation_id", "unread_reply_command"]


def _action_status(counts: dict[str, Any], action: str) -> str:
    """把图计数折叠为单会话动作摘要状态。"""

    if counts.get(f"{action}_performed", 0):
        return "performed"
    if counts.get(f"{action}_unknown", 0):
        return "unknown"
    if counts.get(f"{action}_not_performed", 0):
        return "not_performed"
    return "skipped"
