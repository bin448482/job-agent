"""工作流执行命令：运行和监控工作流。

每次工作流分派都在 ``workflows.monitor.dispatch_run`` 内记录 ``run.start/run.end``，
且该次运行的 journal 使用工作流结果 JSON 里的同一个 ``operation_id``。本模块在此
基础上补默认可观测能力：开始向 stderr 提示两行中文，请另开一个 CLI 终端运行
``doctor monitor --latest --follow``（始终指向最近一次运行），结束时再按结果里的
``operation_id`` 输出两行精确提示；
``--monitor`` 时于 stderr 实时逐行打印脱敏事件。两者都不写 stdout、不改变单行 JSON
契约与退出码，``--quiet`` 关闭提示。
"""

import argparse
import contextlib
import io
import json
import sys
import threading
import time
from typing import Any

from .new_jobs import new_jobs_command

# 跟随事件文件的轮询间隔（秒）；不影响工作流本身，仅决定刷新频率。
_MONITOR_POLL_S = 0.75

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


def _format_monitor_event(record: dict[str, Any]) -> str:
    """把一条事件渲染为一行脱敏文本：只含时间、枚举名与耗时。

    事件字段来自 ``Journal`` 白名单，已不含正文、姓名、路径或凭据；本函数只读取
    这些稳定枚举字段，绝不输出其它键。
    """

    stamp = record.get("ts_wall")
    try:
        clock = time.strftime("%H:%M:%S", time.localtime(float(stamp)))
    except (TypeError, ValueError, OSError, OverflowError):
        clock = "-"
    parts = ["[" + clock + "]", str(record.get("event") or "-")]
    if record.get("node"):
        parts.append(str(record["node"]))
    if record.get("branch"):
        parts.append("[" + str(record["branch"]) + "]")
    if record.get("stage"):
        parts.append(str(record["stage"]))
    if record.get("status"):
        parts.append(str(record["status"]))
    duration = record.get("duration_ms")
    if isinstance(duration, (int, float)) and not isinstance(duration, bool):
        parts.append(str(duration) + "ms")
    return " ".join(parts)


class _JournalFollower:
    """在后台跟随本次运行的事件文件，把新增事件逐行写到 stderr。

    以固定间隔轮询、按已输出条数增量打印，线程为 daemon，读失败只静默停止；
    ``stop()`` 会做一次收尾读取以尽量打印到 ``run.end``，全程不改变工作流结果。
    """

    def __init__(self, journal: Any, stream: Any, poll_s: float = _MONITOR_POLL_S) -> None:
        """保存日志路径与输出流，构造但暂不启动线程。"""

        self._path = getattr(journal, "path", None)
        self._stream = stream
        self._poll_s = poll_s
        self._stop = threading.Event()
        self._emitted = 0
        self._thread = threading.Thread(target=self._run, name="monitor-follower", daemon=True)

    def _drain(self) -> None:
        """读取事件文件并把尚未打印的条目逐行写出；失败静默忽略。"""

        from workflows import monitor as monitor_module

        try:
            events = monitor_module.read_events(self._path)
        except Exception:
            return
        for record in events[self._emitted:]:
            line = _format_monitor_event(record)
            if line:
                print(line, file=self._stream, flush=True)
        self._emitted = len(events)

    def _run(self) -> None:
        """轮询事件文件直到收到停止信号。"""

        while not self._stop.is_set():
            self._drain()
            self._stop.wait(self._poll_s)

    def start(self) -> None:
        """启动后台跟随线程；无有效日志路径时直接返回。"""

        if self._path is None:
            return
        self._thread.start()

    def stop(self) -> None:
        """请求停止、等待线程退出，并做一次收尾读取。"""

        if not self._thread.is_alive():
            return
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._drain()


def _new_operation_id(workflow_id: str) -> str | None:
    """按工作流生成其结果 JSON 使用的 operation_id，保持与各命令同一格式。"""

    if workflow_id in {"inbox_verify", "inbox_reply"}:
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


def _extract_operation_id(output: str) -> str | None:
    """从 stdout 的 JSON 结果里取出 operation_id；无法解析时返回 None。"""

    for line in reversed(output.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            payload = json.loads(stripped)
        except (ValueError, TypeError):
            return None
        if isinstance(payload, dict):
            value = payload.get("operation_id")
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None
    return None


def _monitor_hint(command: str, lead: str) -> str:
    """构造两行中文监控提示：一句说明要另开终端，下一行给出命令本身。

    ``lead`` 说明何时、在哪里运行；``command`` 只写监控命令本身。提示整体写 stderr，
    不进入 stdout，因此不影响单行 JSON 契约。
    """

    return f"{lead}\n  {command.strip()}"


def _write_stdout(text: str) -> None:
    """把捕获的 stdout 原样写回真实 stdout；失败不改变业务结果。"""

    if not text:
        return
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except Exception:
        return


def _call_with_device_hold(workflow_id: str, call: Any, args: Any) -> int:
    """在公共设备分派外围持有 serial 锁，忙时立即返回脱敏结果。"""

    from workflows.records import RecordError, acquire_device_hold
    from .._output import emit_json

    serial = getattr(args, "serial", None)
    if workflow_id not in {
        "inbox_verify", "inbox_reply", "unread_messages", "unread_reply",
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
        try:
            from workflows import monitor

            journal = monitor.current_journal()
            if journal is not None:
                journal.emit("guard.block", workflow=workflow_id, status="blocked", reason=reason)
            monitor.emit_summary(journal, workflow_id, status="blocked", reason=reason, counts={})
        except Exception:
            pass
        payload = {
            "workflow": workflow_id, "operation_id": args.operation_id,
            "status": "blocked", "reason": reason, "counts": {},
        }
        if workflow_id in {"inbox_verify", "inbox_reply"}:
            payload.update(command="inbox", subcommand=workflow_id.removeprefix("inbox_"), item=None)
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
    """在统一运行日志内执行一次工作流分派，并补默认提示与可选实时跟随。

    开始时向 stderr 提示 ``doctor monitor --latest --follow``（始终正确）；分派结束
    后按结果 JSON 里的 ``operation_id`` 再输出一行精确提示。journal 与结果使用同一个
    ``operation_id``：由本函数按工作流预生成并注入 ``args``，各命令据此生成结果，
    因此 ``--monitor`` 跟随的就是该工作流自己的 journal。stdout 仍由业务代码独占，
    日志、提示或跟随不可用时静默降级，绝不改变退出码。
    """

    quiet = bool(getattr(args, "quiet", False)) if args is not None else False
    follow = bool(getattr(args, "monitor", False)) if args is not None else False

    operation_id = getattr(args, "operation_id", None) if args is not None else None
    if not isinstance(operation_id, str) or not operation_id.strip():
        operation_id = _new_operation_id(workflow_id)
    if args is not None and isinstance(operation_id, str) and operation_id:
        try:
            setattr(args, "operation_id", operation_id)
        except Exception:
            pass

    original_call = call
    call = lambda: _call_with_device_hold(workflow_id, original_call, args)
    try:
        from workflows import monitor
    except Exception:
        return int(call())

    with monitor.dispatch_run(workflow_id, operation_id=operation_id) as run:
        if not quiet:
            print(
                _monitor_hint(
                    "python -m cli doctor monitor --latest --follow",
                    "监控：请另开一个 CLI 终端运行：",
                ),
                file=sys.stderr,
                flush=True,
            )
        follower = None
        if follow:
            try:
                follower = _JournalFollower(run.journal, sys.stderr)
                follower.start()
            except Exception:
                follower = None
        captured = io.StringIO()
        try:
            try:
                with contextlib.redirect_stdout(captured):
                    code = int(call())
            except BaseException:
                _write_stdout(captured.getvalue())
                raise
            _write_stdout(captured.getvalue())
            run.finish(code)
            if follower is not None:
                try:
                    follower.stop()
                except Exception:
                    pass
                follower = None
            if not quiet:
                precise = _extract_operation_id(captured.getvalue()) or run.operation_id
                print(
                    _monitor_hint(
                        f"python -m cli doctor monitor --operation {precise} --follow",
                        "监控：本次运行可另开一个 CLI 终端查看：",
                    ),
                    file=sys.stderr,
                    flush=True,
                )
            return code
        finally:
            if follower is not None:
                try:
                    follower.stop()
                except Exception:
                    pass


# 兼容旧名（测试与既有调用方按此名引用）。
_dispatch_logged = dispatch_logged


def workflow_command(args: argparse.Namespace) -> int:
    """执行工作流命令。

    执行指定的工作流并显示执行结果。
    """
    workflow_id = getattr(args, "workflow_id", None)
    output_format = getattr(args, "format", "text")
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
