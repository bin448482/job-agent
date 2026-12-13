"""当前聊天顶部入口单次点击/取消预览命令，输出单行脱敏 JSON。"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from actions.boss import BossActions
from config.settings import Settings
from actions.device import AndroidAdbDevice, TraceContext
from workflows.boss.chat_shortcut import run_chat_shortcut

_SUPPORTED_ACTIONS = frozenset({
    "resume", "confirm-resume", "wechat", "confirm-wechat", "phone", "confirm-phone", "cancel",
})
_OK_STATUSES = frozenset({
    "preview_opened", "click_unconfirmed", "page_changed", "closed", "already_closed",
})


def _failed(operation_id: str, reason: str, action: str | None) -> dict[str, Any]:
    """构造不含配置、聊天正文或标识字段的启动失败结果。"""

    return {
        "workflow": "chat_shortcut",
        "operation_id": operation_id,
        "status": "failed",
        "action": action,
        "reason": reason,
        "clicks": None,
        "identity": None,
        "conversation_key": None,
        "page_before": None,
        "page_after": None,
        "evidence": {"before": None, "after": None},
    }


def new_operation_id() -> str:
    """生成一次聊天顶部入口的操作标识，供分派日志与结果 JSON 共用同一 ID。"""

    return f"chat-shortcut-{uuid.uuid4().hex}"


def chat_shortcut_command(args: Any) -> int:
    """校验单次入口参数后构建设备并运行当前聊天快捷入口工作流。"""

    operation_id = getattr(args, "operation_id", None) or new_operation_id()
    action = getattr(args, "action", None)
    serial = getattr(args, "serial", None)
    if not isinstance(serial, str) or not serial.strip():
        return _emit(_failed(operation_id, "serial_required", action), 2)
    if action not in _SUPPORTED_ACTIONS:
        return _emit(_failed(operation_id, "action_required", action), 2)
    max_seconds = getattr(args, "max_seconds", 600)
    if type(max_seconds) is not int or max_seconds <= 0:
        return _emit(_failed(operation_id, "max_seconds_invalid", action), 2)
    expected = getattr(args, "expect_conversation", None)
    if expected is not None and (not isinstance(expected, str) or not expected.strip()):
        return _emit(_failed(operation_id, "expect_conversation_invalid", action), 2)
    if action != "cancel" and expected is not None:
        return _emit(_failed(operation_id, "expect_conversation_requires_cancel", action), 2)

    settings: Settings = getattr(args, "settings")
    try:
        trace = TraceContext.create(log_dir=settings.trace_log_dir)
        device = AndroidAdbDevice(
            serial.strip(), config=settings.to_adb_config(), trace=trace,
        )
        actions = BossActions(device, boss_package=settings.boss_package)
        evidence_root = Path(settings.trace_log_dir).parent / "chat_shortcut"
        result = run_chat_shortcut(
            actions,
            action=action,
            operation_id=operation_id,
            evidence_root=evidence_root,
            timeout_s=float(max_seconds),
            expected_conversation=expected.strip() if expected else None,
        )
    except Exception:
        return _emit(_failed(operation_id, "workflow_setup_failed", action), 1)

    return _emit(result, 0 if _successful(result) else 1)


def _successful(result: dict[str, Any]) -> bool:
    """只有动作完成且没有身份核对失败时返回成功退出码。"""

    return (
        result.get("status") in _OK_STATUSES
        and not str(result.get("reason") or "").startswith("identity_")
    )


def _emit(payload: dict[str, Any], exit_code: int) -> int:
    """把一个脱敏工作流结果序列化为 stdout 单行 JSON。"""

    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return exit_code


__all__ = ["chat_shortcut_command"]
