"""自动工作调度只读入口：计算下一步动作，不执行设备或业务副作用。"""

from __future__ import annotations

import argparse
import sqlite3
from dataclasses import replace
from pathlib import Path

from actions.device import DeviceError, DeviceState, list_devices
from config import ConfigError, load_settings
from workflows.auto_scheduler import plan_next, state_dict, state_from_records

from .._output import emit_json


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


def auto_command(args: argparse.Namespace) -> int:
    """执行 `auto plan`：读取状态并输出下一步建议，不执行任何任务。"""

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
    except (FileNotFoundError, OSError):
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


__all__ = ["auto_command"]
