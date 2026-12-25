"""读写未读扫描检查点并登记 BOSS HR 会话身份。"""

from __future__ import annotations

import sqlite3

from typing import Any, TYPE_CHECKING
from database.models import HRConversation, WorkflowDecision
from database.queries import insert_model, transaction
from ..context import RunContext
if TYPE_CHECKING:
    from actions.boss.messages import ConversationRef

from .common import (
    HR_WORKFLOW_ID,
    RecordError,
    _HR_RECORD_VERSION,
    _contact_conversation_key,
    _conversation_key_text,
    _decode_record_json,
    _job_conversation_key,
    _normalized,
    _preview_conversation_key,
    _record_json,
    _validate_record_key,
)
from .operations import _hr_operation_platform


def save_unread_checkpoint(
    ctx: RunContext,
    checkpoint: dict[str, Any],
    *,
    state: str = "open",
) -> int:
    """把当前未读工作流断点保存为带稳定键的决策记录，不写入原始页面证据。"""

    if state not in {"open", "resolved"}:
        raise RecordError("hr_checkpoint_state_invalid")
    if not isinstance(checkpoint, dict):
        raise RecordError("hr_checkpoint_invalid")
    subject_type = "conversation" if checkpoint.get("conversation_key") or checkpoint.get("observation_key") else "operation"
    subject_key = _validate_record_key(
        checkpoint.get("conversation_key") or checkpoint.get("observation_key") or ctx.operation_id,
        "hr_checkpoint_subject_invalid",
    )
    payload = dict(checkpoint)
    payload["version"] = _HR_RECORD_VERSION
    payload["state"] = state
    payload["operation_id"] = ctx.operation_id
    encoded = _record_json(payload)
    now = ctx.now_local()
    try:
        with transaction(ctx.connection):
            _hr_operation_platform(ctx)
            ctx.connection.execute(
                """UPDATE workflow_decisions SET action_result = 'superseded', updated_at = ?
                   WHERE workflow_id = ? AND decision_type = 'unread_checkpoint'
                     AND subject_type IN ('conversation', 'operation') AND action_result = 'open'
                     AND operation_id <> ?""",
                (now, HR_WORKFLOW_ID, ctx.operation_id),
            )
            existing = ctx.connection.execute(
                """SELECT id FROM workflow_decisions
                   WHERE operation_id = ? AND workflow_id = ?
                     AND decision_type = 'unread_checkpoint'""",
                (ctx.operation_id, HR_WORKFLOW_ID),
            ).fetchone()
            if existing is not None:
                ctx.connection.execute(
                    """UPDATE workflow_decisions SET subject_type = ?, subject_key = ?,
                         decision_value = ?, action_result = ?, updated_at = ?
                       WHERE id = ? AND operation_id = ?""",
                    (subject_type, subject_key, encoded, state, now, existing["id"], ctx.operation_id),
                )
                return int(existing["id"])
            record = WorkflowDecision(
                operation_id=ctx.operation_id,
                workflow_id=HR_WORKFLOW_ID,
                decision_type="unread_checkpoint",
                subject_type=subject_type,
                subject_key=subject_key,
                decision_value=encoded,
                authorized=False,
                authorization_source="none",
                authorization_note="unread_workflow_checkpoint",
                action_taken=False,
                action_result=state,
                created_at=now,
                updated_at=now,
            )
            return int(insert_model(ctx.connection, record))
    except sqlite3.Error as error:
        raise RecordError("checkpoint_write_failed") from error


def latest_unread_checkpoint(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """读取最近一次未完成 checkpoint，供新进程只从最新断点恢复。"""

    row = conn.execute(
        """SELECT wd.id, wd.operation_id, wd.decision_value
           FROM workflow_decisions AS wd JOIN operation_records AS op
             ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.workflow_id = ?
             AND wd.decision_type = 'unread_checkpoint'
             AND wd.subject_type = 'conversation' AND wd.action_result = 'open'
           ORDER BY wd.id DESC LIMIT 1""",
        (HR_WORKFLOW_ID, HR_WORKFLOW_ID),
    ).fetchone()
    if row is None:
        return None
    payload = _decode_record_json(row["decision_value"])
    payload["checkpoint_id"] = int(row["id"])
    return payload


def latest_unread_checkpoint_any(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """读取最近一次未读 checkpoint（不论是否已结束），用于判断筛选归属。"""

    row = conn.execute(
        """SELECT wd.id, wd.action_result, wd.decision_value
           FROM workflow_decisions AS wd JOIN operation_records AS op
             ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.workflow_id = ?
             AND wd.decision_type = 'unread_checkpoint'
             AND wd.subject_type = 'conversation'
           ORDER BY wd.id DESC LIMIT 1""",
        (HR_WORKFLOW_ID, HR_WORKFLOW_ID),
    ).fetchone()
    if row is None:
        return None
    payload = _decode_record_json(row["decision_value"])
    payload["checkpoint_id"] = int(row["id"])
    return payload


def resolve_unread_checkpoint(ctx: RunContext, *, reason: str | None = None) -> None:
    """把本次 operation 的 checkpoint 标记为已结束，不删除历史断点。"""

    now = ctx.now_local()
    try:
        with transaction(ctx.connection):
            _hr_operation_platform(ctx)
            row = ctx.connection.execute(
                """SELECT id, decision_value FROM workflow_decisions
                   WHERE operation_id = ? AND workflow_id = ?
                     AND decision_type = 'unread_checkpoint'""",
                (ctx.operation_id, HR_WORKFLOW_ID),
            ).fetchone()
            if row is None:
                return
            payload = _decode_record_json(row["decision_value"])
            payload["state"] = "resolved"
            payload["operation_id"] = ctx.operation_id
            if reason:
                payload["reason"] = reason
            ctx.connection.execute(
                """UPDATE workflow_decisions SET decision_value = ?, action_result = 'resolved',
                     updated_at = ? WHERE id = ? AND operation_id = ?""",
                (_record_json(payload), now, row["id"], ctx.operation_id),
            )
    except sqlite3.Error as error:
        raise RecordError("checkpoint_write_failed") from error


def _fill_conversation_blanks(
    conn: sqlite3.Connection, conversation_key: str, ref: ConversationRef,
) -> str:
    """只补会话行中仍为空的展示字段，不覆盖已有非空字段。"""

    row = conn.execute(
        """SELECT contact_name, company, position FROM hr_conversations
           WHERE conversation_key = ? AND platform = 'boss'""",
        (conversation_key,),
    ).fetchone()
    updates = {
        column: value
        for column, value in (
            ("contact_name", ref.contact),
            ("company", ref.company),
            ("position", ref.job),
        )
        if value and not row[column]
    }
    if updates:
        assignments = ", ".join(f"{column} = ?" for column in updates)
        conn.execute(
            f"""UPDATE hr_conversations SET {assignments}
                WHERE conversation_key = ? AND platform = 'boss'""",
            (*updates.values(), conversation_key),
        )
    return conversation_key


def register_boss_hr(
    ctx: RunContext, ref: ConversationRef, *, conversation_key: str | None = None,
) -> str:
    """依次按公司+联系人、联系人+职位、联系人+列表预览哈希复用会话，不生成随机会话身份。"""
    if ref.identity_ambiguous:
        raise RecordError("conversation_identity_ambiguous")
    with transaction(ctx.connection):
        if _hr_operation_platform(ctx) != "boss":
            raise RecordError("hr_operation_platform_mismatch")
        if not ref.contact:
            raise RecordError("conversation_identity_unavailable")
        contact = _conversation_key_text(ref.contact)
        company = _conversation_key_text(ref.company)
        if not contact:
            raise RecordError("conversation_identity_unavailable")
        if not company and conversation_key:
            # 缺公司时不靠姓名猜身份：仅在调用方给出且已存在时沿用已保存键。
            existing = ctx.connection.execute(
                """SELECT conversation_key, contact_name, company FROM hr_conversations
                   WHERE conversation_key = ? AND platform = 'boss'""",
                (conversation_key,),
            ).fetchone()
            if existing is not None:
                if (
                    _conversation_key_text(existing["contact_name"]) != contact
                    or _conversation_key_text(existing["company"])
                ):
                    raise RecordError("conversation_identity_ambiguous")
                return _fill_conversation_blanks(ctx.connection, conversation_key, ref)
        job_text = _conversation_key_text(ref.job)
        key = (
            _contact_conversation_key(company, contact) if company
            else _job_conversation_key(contact, job_text) if job_text
            else _preview_conversation_key(contact, ref.message_id)
        )
        existing = ctx.connection.execute(
            "SELECT conversation_key FROM hr_conversations WHERE conversation_key = ? AND platform = 'boss'",
            (key,),
        ).fetchone()
        if existing is not None:
            return _fill_conversation_blanks(ctx.connection, key, ref)
        # 兼容旧版按随机 observed 键建立的会话：有公司按公司+联系人、无公司按联系人+职位，只允许一条。
        legacy: list = []
        if company:
            legacy = [
                row for row in ctx.connection.execute(
                    "SELECT conversation_key, contact_name, company, position FROM hr_conversations"
                    " WHERE platform = 'boss'"
                ).fetchall()
                if _normalized(row["contact_name"]) == _normalized(ref.contact)
                and _normalized(row["company"]) == _normalized(company)
            ]
        elif job_text:
            legacy = [
                row for row in ctx.connection.execute(
                    "SELECT conversation_key, contact_name, company, position FROM hr_conversations"
                    " WHERE platform = 'boss'"
                ).fetchall()
                if _normalized(row["contact_name"]) == _normalized(ref.contact)
                and not _normalized(row["company"])
                and _normalized(row["position"]) == _normalized(job_text)
            ]
        if len(legacy) > 1:
            raise RecordError("conversation_identity_ambiguous")
        if legacy:
            return _fill_conversation_blanks(
                ctx.connection, str(legacy[0]["conversation_key"]), ref
            )
        insert_model(ctx.connection, HRConversation(
            conversation_key=key,
            platform="boss",
            contact_name=ref.contact,
            company=ref.company,
            position=ref.job,
        ))
        return key
