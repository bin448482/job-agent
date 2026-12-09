"""工作流执行命令：运行和监控工作流。"""

import argparse
import json
import sys
from typing import Any

from .new_jobs import new_jobs_command

try:
    from workflows.handlers import get_workflow, run_workflow
except ImportError:
    # 如果 workflows 模块不可用，使用本地占位符
    get_workflow = None
    run_workflow = None


def _format_result(result: Any, format_type: str = "text") -> str:
    """格式化工作流执行结果。"""
    if format_type == "json":
        if isinstance(result, dict):
            return json.dumps(result, indent=2, ensure_ascii=False, default=str)
        elif hasattr(result, "__dict__"):
            return json.dumps(result.__dict__, indent=2, ensure_ascii=False, default=str)
        else:
            return json.dumps({"result": str(result)}, indent=2, ensure_ascii=False)

    # 文本格式
    if isinstance(result, dict):
        lines = []
        for key, value in result.items():
            lines.append(f"{key}: {value}")
        return "\n".join(lines)
    elif hasattr(result, "__dict__"):
        lines = []
        for key, value in result.__dict__.items():
            lines.append(f"{key}: {value}")
        return "\n".join(lines)
    else:
        return str(result)


def _dispatch_logged(workflow_id: str, call: Any) -> int:
    """在统一运行日志内执行一次工作流分派，记录 run.start/run.end。

    覆盖 new-jobs、unread-messages、chat-shortcut 与 cleanup 等入口，不触碰各业务
    文件内部顺序；日志只含工作流名、退出码与耗时。日志不可用时静默降级。
    """

    try:
        from workflows import monitor
    except Exception:
        return int(call())
    with monitor.dispatch_run(workflow_id) as run:
        code = int(call())
        run.finish(code)
        return code


def workflow_command(args: argparse.Namespace) -> int:
    """执行工作流命令。

    执行指定的工作流并显示执行结果。
    """
    workflow_id = getattr(args, "workflow_id", None)
    output_format = getattr(args, "format", "text")
    db_override = getattr(args, "db", None)

    if workflow_id == "cleanup":
        from .cleanup import cleanup_command

        return _dispatch_logged("message_cleanup", lambda: cleanup_command(args))

    if getattr(args, "dry_run", False) is True and workflow_id != "cleanup":
        print(json.dumps({
            "workflow": workflow_id or "unknown",
            "status": "failed",
            "reason": "dry_run_unsupported",
            "errors": ["dry_run_unsupported"],
        }, separators=(",", ":")))
        return 2

    if db_override is not None and workflow_id != "unread-messages":
        if workflow_id == "new-jobs":
            print(json.dumps({
                "workflow": "new_jobs", "status": "failed", "reason": "db_override_unsupported",
                "errors": ["db_override_unsupported"],
            }, separators=(",", ":")))
        else:
            print("Error: --db is only supported with unread-messages", file=sys.stderr)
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

        return _dispatch_logged("chat_shortcut", lambda: chat_shortcut_command(args))

    if workflow_id == "new-jobs":
        serial = getattr(args, "serial", None)
        if not isinstance(serial, str) or not serial.strip():
            print(json.dumps({
                "workflow": "new_jobs", "status": "failed", "reason": "serial_required",
                "errors": ["serial_required"],
            }, separators=(",", ":")))
            return 2
        return _dispatch_logged("new_jobs", lambda: new_jobs_command(args))

    if workflow_id == "unread-messages":
        from .unread_messages import unread_messages_command

        return _dispatch_logged("unread_messages", lambda: unread_messages_command(args))

    if not workflow_id:
        print("Error: workflow_id is required", file=sys.stderr)
        return 1

    if get_workflow is None or run_workflow is None:
        print("Error: workflows module not available", file=sys.stderr)
        return 1

    try:
        # 检查工作流是否存在
        workflow = get_workflow(workflow_id)
        if not workflow:
            print(f"Error: workflow '{workflow_id}' not found", file=sys.stderr)
            return 1

        # 执行工作流
        result = run_workflow(workflow_id)

        # 显示结果
        print(_format_result(result, output_format))

        return 0

    except Exception as e:
        print(f"Error executing workflow '{workflow_id}': {e}", file=sys.stderr)
        return 1
