"""自动工作调度入口：只读计划与手动启动一次的 supervisor 执行。

`auto plan` 只读计算下一步；`auto run` 串行调用现有 CLI 工作流，unknown/可能
副作用隔离该动作并切换只读（仅 cleanup dry-run）。两者都不复制工作流业务逻辑。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, replace
from datetime import datetime, time as dt_time
from pathlib import Path

from actions.device import DeviceError, DeviceState, list_devices
from config import ConfigError, load_settings
from database.queries import list_inbox_items
from workflows.auto_scheduler import (
    SchedulerState, plan_next, state_dict, state_from_records,
)
from workflows.records import UNREAD_TOP_ENTRY_ACTION_TYPES
from workflows.auto_supervisor import (
    ExecutionRequest,
    ExecutionResult,
    SupervisorMemory,
    run_supervisor,
)

from .._output import emit_json

REPO_ROOT = Path(__file__).resolve().parents[2]


def _readonly_conn(path: Path) -> sqlite3.Connection:
    """以只读 URI 打开既有业务库，缺失时抛 FileNotFoundError。"""

    if not path.exists():
        raise FileNotFoundError(str(path))
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def _device_state(serial: str, settings) -> DeviceState:
    """只读查询 ADB 清单中绑定 serial 的状态。"""

    devices = list_devices(config=settings.to_adb_config())
    return next(
        (device.state for device in devices if device.serial == serial),
        DeviceState.DISCONNECTED,
    )


def _error(reason: str, detail: str = "") -> int:
    """输出稳定原因码的单行错误 JSON，不泄露库路径或设备内容。"""

    payload = {"status": "error", "reason": reason}
    if detail:
        payload["error"] = detail
    return emit_json(payload, 2)


def _print_text(payload: dict) -> int:
    """以可读文本输出决策，字段与 JSON 一致。"""

    state = payload["state"]
    print(f"action: {payload['action']}")
    print(f"reason: {payload['reason']}")
    print(f"next_wait_s: {payload['next_wait_s']}")
    print(
        "state: "
        f"device_available={state['device_available']} "
        f"unread_pending={state['unread_pending']} "
        f"quota_remaining={state['new_jobs_quota_remaining']} "
        f"cooldown_remaining_s={state['new_jobs_cooldown_remaining_s']} "
        f"cleanup_due={state['cleanup_due']} "
        f"halted_reason={state['halted_reason']}"
    )
    return 0


def _plan_command(args: argparse.Namespace) -> int:
    """执行 `auto plan`：读取状态并输出下一步建议，不执行任务。"""

    try:
        settings = load_settings()
    except ConfigError as error:
        return _error("config_error", str(error))

    unread_pending = getattr(args, "unread_pending", 0)
    if isinstance(unread_pending, bool) or unread_pending < 0:
        return _error("unread_pending_invalid")

    device_choice = getattr(args, "device_available", "auto")
    if device_choice == "auto":
        serial = (getattr(args, "serial", None) or "").strip()
        if not serial:
            return _error("serial_required")
        try:
            device_state = _device_state(serial, settings)
        except DeviceError as error:
            return _error("device_query_failed", error.reason)
        device_available = device_state == DeviceState.READY
    elif device_choice == "yes":
        device_state = DeviceState.READY
        device_available = True
    else:
        device_state = DeviceState.DISCONNECTED
        device_available = False

    db_path = Path(getattr(args, "db", None) or settings.db_path)
    try:
        conn = _readonly_conn(db_path)
    except (FileNotFoundError, OSError, sqlite3.Error):
        return _error("db_unavailable")
    try:
        state = state_from_records(
            conn,
            device_available=device_available,
            unread_pending=unread_pending,
            daily_limit=settings.daily_job_limit,
            cooldown_minutes=settings.job_cooldown_minutes,
        )
    except sqlite3.Error:
        return _error("db_query_failed")
    finally:
        conn.close()

    cleanup_choice = getattr(args, "cleanup_due", "auto")
    if cleanup_choice == "yes":
        state = replace(state, cleanup_due=True)
    elif cleanup_choice == "no":
        state = replace(state, cleanup_due=False)

    decision = plan_next(state)
    payload = {
        "action": decision.action,
        "reason": decision.reason,
        "next_wait_s": decision.next_wait_s,
        "halted_reason": decision.halted_reason,
        "device_state": device_state.value,
        "state": state_dict(state),
    }
    if getattr(args, "format", "json") == "text":
        return _print_text(payload)
    return emit_json(payload, 0)


def _parse_payload(stdout: str) -> dict | None:
    """从 CLI 输出中取最后一条可解析 JSON；失败返回 None。"""

    for line in reversed([line for line in stdout.splitlines() if line.strip()]):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        return value if isinstance(value, dict) else None
    return None


def _classify_result(action: str, returncode: int, payload: dict) -> ExecutionResult:
    """把 CLI 单行 JSON 归为成功、blocked、掉线或 unknown。

    隔离只针对可证明的未知副作用：状态为 unknown/failed、任一 *_unknown
    计数大于 0、未决图动作或显式副作用标记。新职位与清理的干净 paused/
    stopped（已核实无未知副作用）归为 partial 继续调度，不再一概隔离；
    设备忙/掉线不隔离，避免把可恢复的设备状态误当成业务 unknown。
    """

    status = str(payload.get("status") or "unknown")
    reason = str(payload.get("reason") or "")
    counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
    if status == "blocked" or reason == "device_busy":
        return ExecutionResult(action, "blocked", reason or "device_busy")
    if reason.startswith("device_") or reason in {
        "device_disconnected", "device_offline", "device_unauthorized",
    }:
        return ExecutionResult(action, "device_disconnected", reason or "device_disconnected")
    if action == "unread_messages":
        unknown_counts = any(
            isinstance(value, (int, float)) and value > 0 and key.endswith("_unknown")
            for key, value in counts.items()
        )
        action_counts = payload.get("action_counts")
        if not isinstance(action_counts, dict):
            action_counts = {}
        uncertain_actions = any(
            isinstance(action_counts.get(key), (int, float))
            and action_counts[key] > 0
            for key in ("pending", "unknown")
        )
        if unknown_counts or uncertain_actions or status == "unknown":
            return ExecutionResult(action, "unknown", reason or status, True)
        if status == "failed":
            return ExecutionResult(action, "unknown", reason or status, True)
        if status == "paused":
            # 干净暂停（如预算耗尽、无未知计数与未决动作）：归 partial 不隔离；
            # supervisor 保留 unread_pending 有界重试，绝不清零让低优先级越过。
            return ExecutionResult(action, "partial", reason or status)
    elif action == "new_jobs":
        effect = payload.get("effect_may_have_occurred")
        if status == "unknown" or effect is True or status == "failed":
            return ExecutionResult(action, "unknown", reason or status, True)
        if status == "paused":
            # 只有结果显式携带 effect=False 才证明无未知副作用；旧 payload 无标记保守隔离。
            if effect is False:
                return ExecutionResult(action, "partial", reason or status)
            return ExecutionResult(action, "unknown", reason or status, True)
    elif action == "cleanup":
        unknown_count = payload.get("unknown")
        audit_failed = payload.get("audit_failed")
        has_unknown_effect = (
            (isinstance(unknown_count, (int, float)) and unknown_count > 0)
            or (isinstance(audit_failed, (int, float)) and audit_failed > 0)
        )
        if status in {"unknown", "failed"} or has_unknown_effect:
            return ExecutionResult(action, "unknown", reason or status, True)
        if status == "stopped":
            # 已核实无未知删除（如停止请求、视口断档）的安全停手：归 partial 不隔离。
            return ExecutionResult(action, "partial", reason or status)
    if returncode not in (0, 1) and status not in {"completed", "partial", "skipped"}:
        return ExecutionResult(action, "unknown", reason or f"exit_{returncode}", True)
    return ExecutionResult(action, status, reason or None)


def _run_subprocess(
    command: list[str], timeout_s: float | None,
) -> subprocess.CompletedProcess[bytes]:
    """从仓库根目录运行 CLI，保留单行 JSON 合同。"""

    return subprocess.run(
        command,
        cwd=REPO_ROOT,
        capture_output=True,
        timeout=timeout_s,
        check=False,
    )


def _decode_output(output: str | bytes) -> str | None:
    """严格解码子进程 JSON 输出；非法 UTF-8 作为不可解析结果处理。"""

    if isinstance(output, str):
        return output
    try:
        return output.decode("utf-8")
    except UnicodeDecodeError:
        return None


class _CliExecutor:
    """把 supervisor 动作转成现有 CLI 调用；不复制业务顺序。"""

    def __init__(
        self,
        *,
        serial: str,
        db_path: Path,
        timeout_s: int,
        runner=_run_subprocess,
    ) -> None:
        self.serial = serial
        self.db_path = db_path
        self.timeout_s = timeout_s
        self.runner = runner

    def _command(self, request: ExecutionRequest) -> list[str]:
        """构造对应工作流的单行 JSON 命令；授权开关显式传入。"""

        base = [sys.executable, "-m", "cli", "workflow"]
        if request.action == "unread_messages":
            # 未读最高优先级且无总时效：显式 0 关闭未读工作流总时间预算。
            return base + [
                "unread-messages", "--serial", self.serial,
                "--max-seconds", "0",
                "--authorize-replies", "--authorize-resume",
                "--authorize-wechat", "--authorize-phone",
                "--authorize-delete-rejected",
            ]
        if request.action == "new_jobs":
            return base + [
                "new-jobs", "--serial", self.serial,
                "--max-seconds", str(self.timeout_s),
            ]
        if request.action == "cleanup":
            mode = "--dry-run" if request.dry_run else "--delete"
            return base + [
                "cleanup", "--serial", self.serial, mode,
                "--max-seconds", str(self.timeout_s),
            ]
        raise ValueError("unsupported action")

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        """执行一个动作并归类结果；超时按 unknown 处理。"""

        command = self._command(request)
        hard_timeout = None if request.action == "unread_messages" else self.timeout_s + 60
        try:
            completed = self.runner(command, hard_timeout)
        except subprocess.TimeoutExpired:
            return ExecutionResult(request.action, "unknown", "timeout", True)
        except OSError as error:
            return ExecutionResult(request.action, "failed", type(error).__name__)
        output = _decode_output(completed.stdout)
        payload = _parse_payload(output) if output is not None else None
        if payload is None:
            return ExecutionResult(
                request.action, "unknown", "unparsable_output", True,
            )
        return _classify_result(request.action, completed.returncode, payload)

    def reconcile_command(self, max_seconds: int) -> list[str]:
        """构造进入未读前的只读 unknown-resume 收敛命令。"""

        return [
            sys.executable, "-m", "cli", "inbox", "reconcile", "--all",
            "--serial", self.serial, "--max-seconds", str(max_seconds),
        ]

    def reconcile_unknowns(self) -> dict:
        """执行一次只读 reconcile --all，并返回脱敏摘要。

        未读最高优先级无总时效：整批收敛不设总超时，只读核对并收敛已保存的
        unread_resume unknown，不重放动作；失败或仍未收敛的项留给 supervisor
        按保守策略报告。
        """

        try:
            completed = self.runner(self.reconcile_command(0), None)
        except subprocess.TimeoutExpired:
            return {"status": "unknown", "reason": "timeout", "counts": {}, "remaining": None}
        except OSError as error:
            return {
                "status": "failed", "reason": type(error).__name__,
                "counts": {}, "remaining": None,
            }
        output = _decode_output(completed.stdout)
        payload = _parse_payload(output) if output is not None else None
        if payload is None:
            return {
                "status": "unknown", "reason": "unparsable_output",
                "counts": {}, "remaining": None,
            }
        counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
        results = payload.get("results") if isinstance(payload.get("results"), list) else []
        remaining = sum(
            1 for row in results
            if isinstance(row, dict)
            and row.get("status") in {"blocked", "unknown", "unverified"}
        )
        return {
            "status": str(payload.get("status") or "unknown"),
            "reason": payload.get("reason"),
            "counts": counts,
            "remaining": remaining,
        }


def _parse_hhmm(value: str) -> dt_time:
    """解析 HH:MM；非法值抛 ValueError。"""

    hour, minute = value.split(":", 1)
    return dt_time(int(hour), int(minute))


def _is_night(now: dt_time, start: dt_time, end: dt_time) -> bool:
    """判断当前时刻是否在夜间窗口内；支持跨午夜。"""

    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end


def _night_state(
    state: SchedulerState, now: dt_time, start: dt_time, end: dt_time,
) -> SchedulerState:
    """夜间只停新职位打招呼；未读回复与清理保持原状态。"""

    if _is_night(now, start, end):
        return replace(state, new_jobs_quota_remaining=0)
    return state


def _write_journal(settings, payload: dict) -> bool:
    """把脱敏步骤写入本机忽略目录；失败不影响业务结果。"""

    try:
        directory = Path(settings.trace_log_dir)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"auto-supervisor-{uuid.uuid4().hex}.jsonl"
        with path.open("w", encoding="utf-8") as handle:
            for step in payload.get("steps", []):
                handle.write(json.dumps(step, ensure_ascii=False) + "\n")
            handle.write(json.dumps(
                {key: payload[key] for key in (
                    "status", "stopped_reason", "quarantined", "done_actions",
                    "read_only", "dry_run", "night", "unknown_preflight",
                    "unread_incomplete", "unread_retries",
                )},
                ensure_ascii=False,
            ) + "\n")
        return True
    except OSError:
        return False


def _has_reconcile_targets(db_path: Path) -> bool:
    """只读判断是否存在可由 `inbox reconcile` 收敛的顶部入口 unknown 待办。"""

    conn = _readonly_conn(db_path)
    try:
        conn.row_factory = sqlite3.Row
        return any(
            row.get("status") == "reconcile"
            and row.get("unknown_action_type") in UNREAD_TOP_ENTRY_ACTION_TYPES
            for row in list_inbox_items(conn)
        )
    finally:
        conn.close()


# 保留旧名字兼容本机调用/测试；覆盖范围已扩展到全部顶部入口 unknown。
_has_unread_resume_reconcile = _has_reconcile_targets


def _run_command(args: argparse.Namespace) -> int:
    """执行 `auto run`：手动启动一次，按优先级串行调用现有工作流。"""

    max_actions = getattr(args, "max_actions", 20)
    max_idle_waits = getattr(args, "max_idle_waits", 4)
    workflow_timeout_s = getattr(args, "workflow_timeout_s", 600)
    unread_refresh_s = getattr(args, "unread_refresh_s", 900)
    if max_actions <= 0 or max_idle_waits < 0 or workflow_timeout_s <= 0 or unread_refresh_s < 0:
        return _error("run_parameters_invalid")
    try:
        night_start = _parse_hhmm(getattr(args, "night_start", "22:00"))
        night_end = _parse_hhmm(getattr(args, "night_end", "08:00"))
    except (TypeError, ValueError):
        return _error("night_window_invalid")

    serial = (getattr(args, "serial", None) or "").strip()
    if not serial:
        return _error("serial_required")
    try:
        settings = load_settings()
    except ConfigError as error:
        return _error("config_error", str(error))
    db_path = Path(settings.db_path)
    if not db_path.exists():
        return _error("db_unavailable")

    dry_run = bool(getattr(args, "dry_run", False))
    executor = _CliExecutor(
        serial=serial, db_path=db_path, timeout_s=workflow_timeout_s,
    )
    memory = SupervisorMemory(
        unread_pending=0 if dry_run else 1,
        unread_refresh_s=unread_refresh_s,
        read_only=dry_run,
    )

    def state_provider(mem: SupervisorMemory):
        """读取设备状态和现有七表额度/冷却/清理到期，不写库。"""

        try:
            device_state = _device_state(serial, settings)
            available = device_state == DeviceState.READY
        except DeviceError:
            available = False
        conn = _readonly_conn(db_path)
        try:
            state = state_from_records(
                conn,
                device_available=available,
                unread_pending=mem.unread_pending,
                daily_limit=settings.daily_job_limit,
                cooldown_minutes=settings.job_cooldown_minutes,
            )
        finally:
            conn.close()
        now = datetime.now().astimezone().time()
        return _night_state(state, now, night_start, night_end)

    unknown_preflight = None
    try:
        if not dry_run:
            if _has_unread_resume_reconcile(db_path):
                unknown_preflight = executor.reconcile_unknowns()
                unknown_preflight["ran"] = True
            else:
                unknown_preflight = {
                    "status": "skipped", "reason": "no_reconcile_targets",
                    "counts": {}, "remaining": 0, "ran": False,
                }
        summary = run_supervisor(
            state_provider=state_provider,
            executor=executor,
            memory=memory,
            max_actions=max_actions,
            max_idle_waits=max_idle_waits,
            clock=time.time,
            sleep=time.sleep,
        )
    except (sqlite3.Error, OSError):
        return _error("db_query_failed")

    halted = bool(summary.quarantined) or summary.unread_incomplete
    payload = {
        "workflow": "auto_run",
        "status": "halted" if halted else "completed",
        "stopped_reason": summary.stopped_reason,
        "steps": [asdict(step) for step in summary.steps],
        "quarantined": sorted(summary.quarantined),
        "done_actions": sorted(summary.done_actions),
        "read_only": summary.read_only,
        "unread_incomplete": summary.unread_incomplete,
        "unread_retries": summary.unread_retries,
        "dry_run": dry_run,
        "night": _is_night(datetime.now().astimezone().time(), night_start, night_end),
        "unknown_preflight": unknown_preflight,
    }
    payload["journal_written"] = _write_journal(settings, payload)
    return emit_json(payload, 1 if halted else 0)


def auto_command(args: argparse.Namespace) -> int:
    """分派 `auto plan` 与 `auto run`。"""

    subcommand = getattr(args, "subcommand", "plan")
    if subcommand == "plan":
        return _plan_command(args)
    if subcommand == "run":
        return _run_command(args)
    return _error("unsupported_subcommand")


__all__ = ["auto_command"]
