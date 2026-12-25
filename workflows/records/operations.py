"""管理新职位与未读 HR 的 operation 生命周期，并读取 HR operation 平台、会话与证据辅助。"""

from __future__ import annotations

import json
import sqlite3
import uuid

from typing import Any
from database.models import OperationRecord, now_local_iso
from database.queries import insert_model, transaction
from ..context import RunContext

from .common import (
    HR_WORKFLOW_ID,
    RecordError,
    WORKFLOW_ID,
    _begin_immediate,
    _require_capture_subject_type,
    _validate_record_key,
)


def create_operation(ctx: RunContext) -> None:
    """持久化本次唯一运行 ID；失败时不得触发任何设备动作。"""

    with transaction(ctx.connection):
        insert_model(ctx.connection, OperationRecord(
            operation_id=ctx.operation_id,
            platform="boss",
            workflow_id=WORKFLOW_ID,
            started_at=ctx.now_local(),
        ))


def create_hr_operation(ctx: RunContext, platform: str) -> None:
    """登记未读 HR operation，并在任何设备动作前确认快照表约束可用。"""

    if platform not in {"boss", "liepin"}:
        raise RecordError("hr_platform_invalid")
    _require_capture_subject_type(ctx.connection)
    with transaction(ctx.connection):
        insert_model(ctx.connection, OperationRecord(
            operation_id=ctx.operation_id,
            platform=platform,
            workflow_id=HR_WORKFLOW_ID,
            started_at=ctx.now_local(),
        ))


def _hr_operation_platform(ctx: RunContext) -> str:
    """确认当前 operation 属于未读 HR 工作流并返回其平台。"""

    row = ctx.connection.execute(
        "SELECT platform, workflow_id FROM operation_records WHERE operation_id = ?",
        (ctx.operation_id,),
    ).fetchone()
    if row is None or row["workflow_id"] != HR_WORKFLOW_ID or row["platform"] not in {"boss", "liepin"}:
        raise RecordError("hr_operation_unavailable")
    return str(row["platform"])


def _hr_conversation(conn: sqlite3.Connection, conversation_key: str, platform: str) -> sqlite3.Row:
    """查找与平台匹配的已存在会话，不从消息键推测其归属。"""

    row = conn.execute(
        "SELECT * FROM hr_conversations WHERE conversation_key = ? AND platform = ?",
        (conversation_key, platform),
    ).fetchone()
    if row is None:
        raise RecordError("hr_conversation_unavailable")
    return row


def _hr_evidence(conn: sqlite3.Connection, message_key: str) -> sqlite3.Row:
    """只接受由未读记录 helper 写入的、方向明确的入站文本证据。"""

    row = conn.execute(
        """SELECT m.*, c.platform AS conversation_platform
           FROM hr_messages AS m JOIN hr_conversations AS c
             ON c.conversation_key = m.conversation_key
           WHERE m.message_key = ?""",
        (message_key,),
    ).fetchone()
    if (row is None or row["direction"] != "inbound" or row["message_type"] != "text"
            or row["classification"] != "unread_hr_evidence_v1" or not row["content"]):
        raise RecordError("hr_evidence_unavailable")
    if row["platform"] != row["conversation_platform"]:
        raise RecordError("hr_evidence_platform_mismatch")
    return row


def latest_open_operation(conn: sqlite3.Connection, workflow_id: str) -> str | None:
    """返回业务库中尚未结束或仅暂停的最新根 operation，供重启时复用图线程。"""

    if not isinstance(workflow_id, str) or not workflow_id.strip():
        raise RecordError("operation_workflow_invalid")
    row = conn.execute(
        """SELECT operation_id FROM operation_records
           WHERE workflow_id = ? AND (final_status IS NULL OR final_status = 'paused')
           ORDER BY rowid DESC LIMIT 1""",
        (workflow_id,),
    ).fetchone()
    return None if row is None else str(row["operation_id"])


def ensure_root_operation(
    conn: sqlite3.Connection,
    *,
    workflow_id: str,
    platform: str,
    operation_id: str | None = None,
    started_at: str | None = None,
) -> tuple[str, bool]:
    """原子复用未结根 operation 或新建一个，返回 (operation_id, created)。

    使用 ``BEGIN IMMEDIATE`` 串行化并发进程，避免两个执行方各自生成新线程。
    """

    if platform not in {"boss", "liepin"}:
        raise RecordError("hr_platform_invalid")
    workflow_id = _validate_record_key(workflow_id, "operation_workflow_invalid")
    candidate = _validate_record_key(
        operation_id or f"{workflow_id}-{uuid.uuid4().hex}", "operation_id_invalid"
    )
    now = started_at or now_local_iso()
    _begin_immediate(conn)
    try:
        existing = latest_open_operation(conn, workflow_id)
        if existing is not None:
            conn.commit()
            return existing, False
        insert_model(conn, OperationRecord(
            operation_id=candidate,
            platform=platform,
            workflow_id=workflow_id,
            started_at=now,
        ))
        conn.commit()
        return candidate, True
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("operation_create_conflict") from error


def pending_operation_ids(conn: sqlite3.Connection) -> list[str]:
    """找出崩溃后尚无终态的职位批次运行。"""

    return [row[0] for row in conn.execute(
        "SELECT operation_id FROM operation_records WHERE workflow_id = ? AND final_status IS NULL",
        (WORKFLOW_ID,),
    )]


def finalize_operation(
    ctx: RunContext,
    *,
    status: str,
    reason: str | None,
    completed: int,
    detail: dict[str, Any] | None = None,
) -> None:
    """原子保存运行终态和动作决定计数；失败时保留 pending 供重跑发现。"""

    now = ctx.now_local()
    with transaction(ctx.connection):
        decision_count = ctx.connection.execute(
            "SELECT COUNT(*) FROM workflow_decisions WHERE operation_id = ?",
            (ctx.operation_id,),
        ).fetchone()[0]
        action_count = ctx.connection.execute(
            "SELECT COUNT(*) FROM workflow_decisions WHERE operation_id = ? AND action_taken = 1",
            (ctx.operation_id,),
        ).fetchone()[0]
        cursor = ctx.connection.execute(
            """UPDATE operation_records SET ended_at = ?, action_count = ?, decisions_count = ?,
               final_status = ?, final_reason = ?, run_detail = ? WHERE operation_id = ?""",
            (now, action_count, decision_count, status, reason,
             json.dumps(detail if detail is not None else {"jobs_completed": completed}),
             ctx.operation_id),
        )
        if cursor.rowcount != 1:
            raise RecordError("operation_finalize_failed")
