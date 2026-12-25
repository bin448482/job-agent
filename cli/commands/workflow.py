"""分派工作流并统一注入操作 ID、持有设备锁和返回业务退出码。"""

import argparse
import json
import sys
from typing import Any

from .new_jobs import new_jobs_command


def _new_operation_id(workflow_id: str) -> str | None:
    """按工作流生成其结果 JSON 使用的 operation_id，保持与各命令同一格式。"""

    if workflow_id in {"inbox_verify", "inbox_reply", "inbox_reconcile", "inbox_reconcile_reply"}:
        import uuid

        return f"{workflow_id.replace('_', '-')}-{uuid.uuid4().hex}"
    if workflow_id == "message_cleanup":
        from .cleanup import new_cleanup_operation_id

        return new_cleanup_operation_id()
    if workflow_id == "new_jobs":
        from workflows.boss.new_jobs import new_operation_id

        return new_operation_id()
    if workflow_id == "unread_messages":
        from .unread_messages import new_operation_id

        return new_operation_id()
    if workflow_id == "unread_reply":
        from .unread_reply import new_operation_id

        return new_operation_id()
    if workflow_id == "chat_shortcut":
        from .chat_shortcut import new_operation_id

        return new_operation_id()
    return None


def _call_with_device_hold(workflow_id: str, call: Any, args: Any) -> int:
    """在公共设备分派外围持有 serial 锁，忙时立即返回脱敏结果。"""

    from workflows.records import RecordError, acquire_device_hold
    from .._output import emit_json

    serial = getattr(args, "serial", None)
    if workflow_id not in {
        "inbox_verify", "inbox_reply", "inbox_reconcile", "inbox_reconcile_reply",
        "unread_messages", "unread_reply",
        "message_cleanup", "new_jobs", "chat_shortcut",
    } or not isinstance(serial, str) or not serial.strip():
        return int(call())
    args.serial = serial.strip()
    try:
        hold = acquire_device_hold(args.serial)
    except RecordError as error:
        reason = error.reason
    else:
        reason = "device_busy" if hold is None else None
    if reason:
        payload = {
            "workflow": workflow_id, "operation_id": args.operation_id,
            "status": "blocked", "reason": reason, "counts": {},
        }
        if workflow_id in {
            "inbox_verify", "inbox_reply", "inbox_reconcile", "inbox_reconcile_reply",
        }:
            payload.update(
                command="inbox",
                subcommand=workflow_id.removeprefix("inbox_").replace("_", "-"),
                item=None,
            )
        return emit_json(payload, 1)
    try:
        return int(call())
    finally:
        hold.release()


def dispatch_logged(
    workflow_id: str,
    call: Any,
    args: argparse.Namespace | None = None,
) -> int:
    """预生成业务操作 ID，并在设备锁内直接执行工作流。"""

    operation_id = getattr(args, "operation_id", None) if args is not None else None
    if not isinstance(operation_id, str) or not operation_id.strip():
        operation_id = _new_operation_id(workflow_id)
    if args is not None and isinstance(operation_id, str) and operation_id:
        try:
            setattr(args, "operation_id", operation_id)
        except Exception:
            pass

    return _call_with_device_hold(workflow_id, call, args)


# 兼容旧名（测试与既有调用方按此名引用）。
_dispatch_logged = dispatch_logged


def workflow_command(args: argparse.Namespace) -> int:
    """执行工作流命令。

    执行指定的工作流并显示执行结果。
    """
    workflow_id = getattr(args, "workflow_id", None)
    db_override = getattr(args, "db", None)

    if workflow_id == "cleanup":
        from .cleanup import cleanup_command

        return _dispatch_logged("message_cleanup", lambda: cleanup_command(args), args)

    if getattr(args, "profile", None) is not None and workflow_id not in {
        "new-jobs", "unread-messages", "unread-reply",
    }:
        print(json.dumps({
            "workflow": workflow_id or "unknown", "status": "failed",
            "reason": "profile_unsupported", "errors": ["profile_unsupported"],
        }, separators=(",", ":")))
        return 2

    if getattr(args, "dry_run", False) is True and workflow_id != "cleanup":
        print(json.dumps({
            "workflow": workflow_id or "unknown",
            "status": "failed",
            "reason": "dry_run_unsupported",
            "errors": ["dry_run_unsupported"],
        }, separators=(",", ":")))
        return 2

    if db_override is not None and workflow_id not in {"unread-messages", "unread-reply"}:
        if workflow_id == "new-jobs":
            print(json.dumps({
                "workflow": "new_jobs", "status": "failed", "reason": "db_override_unsupported",
                "errors": ["db_override_unsupported"],
            }, separators=(",", ":")))
        else:
            print("Error: --db is only supported with unread-messages and unread-reply", file=sys.stderr)
        return 2

    unread_options_requested = getattr(args, "max_conversations", None) is not None
    if unread_options_requested and workflow_id != "unread-messages":
        print(json.dumps({
            "workflow": workflow_id or "unknown",
            "status": "failed",
            "reason": "unread_options_unsupported",
            "errors": ["unread_options_unsupported"],
        }, separators=(",", ":")))
        return 2

    action = getattr(args, "action", None)
    if action is not None and workflow_id != "chat-shortcut":
        print(json.dumps({
            "workflow": workflow_id or "unknown",
            "status": "failed",
            "reason": "action_unsupported",
            "errors": ["action_unsupported"],
        }, separators=(",", ":")))
        return 2

    if workflow_id == "chat-shortcut":
        from .chat_shortcut import chat_shortcut_command

        return _dispatch_logged("chat_shortcut", lambda: chat_shortcut_command(args), args)

    if workflow_id == "new-jobs":
        serial = getattr(args, "serial", None)
        if not isinstance(serial, str) or not serial.strip():
            print(json.dumps({
                "workflow": "new_jobs", "status": "failed", "reason": "serial_required",
                "errors": ["serial_required"],
            }, separators=(",", ":")))
            return 2
        return _dispatch_logged("new_jobs", lambda: new_jobs_command(args), args)

    if workflow_id == "unread-messages":
        from .unread_messages import unread_messages_command

        return _dispatch_logged("unread_messages", lambda: unread_messages_command(args), args)

    if workflow_id == "unread-reply":
        from .unread_reply import unread_reply_command

        return _dispatch_logged("unread_reply", lambda: unread_reply_command(args), args)

    if not workflow_id:
        print("Error: workflow_id is required", file=sys.stderr)
        return 1

    print("Error: workflows module not available", file=sys.stderr)
    return 1
