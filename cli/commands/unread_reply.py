"""单会话回复命令：定位并回复一个已保存 HR 会话，输出单行脱敏 JSON。

与批量 ``unread-messages`` 共用同一套 settings/profile/preflight 与九表审计，
但只处理用户显式给出的一个会话：不扫描列表多屏、不补读历史、不执行顶部动作或
删除。默认不发送，只有显式 ``--authorize-replies`` 且决策为草稿时才点一次发送。
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

from actions.boss import BossActions
from actions.device import AndroidAdbDevice, TraceContext
from config.settings import Settings
from database.queries import open_db
from workflows.context import RunContext

from .._output import emit_json
from .unread_messages import _REQUIRED_TABLES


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

    root = Path.cwd().resolve()
    profile_path = root / "llm" / "profile" / "profile.local.json"
    try:
        from llm.preflight import check_llm_preflight, load_profile

        preflight = check_llm_preflight(
            settings,
            profile_path,
            repo_root=root,
            prompt_dir=root / "llm" / "prompts",
            env_path=root / ".env",
        )
    except Exception:
        return emit_json(_failed(operation_id, "preflight_unavailable"), 2)
    if not preflight.ok:
        payload = _failed(operation_id, "preflight_failed")
        payload["preflight_errors"] = list(preflight.blocking_codes)
        return emit_json(payload, 2)
    loaded = load_profile(profile_path)
    if not loaded.valid or loaded.profile is None:
        return emit_json(_failed(operation_id, loaded.error_code or "profile_invalid"), 2)
    profile = loaded.profile

    from workflows.boss.unread_reply import run_unread_reply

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
            return emit_json(_failed(operation_id, "database_unavailable"), 1)
        if len(integrity) != 1 or integrity[0][0] != "ok":
            return emit_json(_failed(operation_id, "database_unavailable"), 1)
        if not _REQUIRED_TABLES.issubset(tables):
            return emit_json(_failed(operation_id, "database_schema_invalid"), 1)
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
        )
        result = run_unread_reply(
            ctx,
            actions,
            settings=settings,
            profile=profile,
            conversation=conversation.strip(),
            authorize_replies=bool(getattr(args, "authorize_replies", False)),
            keyboard_package=settings.adb_keyboard_package,
        )
        result = {"workflow": "unread_reply", "operation_id": operation_id, **result}
        exit_code = 0 if result["status"] in {"sent", "no_reply"} else 1
        return emit_json(result, exit_code)
    except Exception:
        return emit_json(_failed(operation_id, "workflow_setup_failed"), 1)
    finally:
        if connection is not None:
            connection.close()


__all__ = ["new_operation_id", "unread_reply_command"]
