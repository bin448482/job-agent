"""持久化未读发现记录、采集提交、发现结案与回复发送文本解析。"""

from __future__ import annotations

import sqlite3
import uuid

from contextlib import nullcontext
from typing import Any
from database.models import WorkflowDecision
from database.queries import insert_model, transaction
from ..context import RunContext

from .common import (
    HR_WORKFLOW_ID,
    RecordError,
    _HR_RECORD_VERSION,
    _begin_immediate,
    _decode_record_json,
    _record_json,
    _validate_record_key,
)
from .operations import _hr_evidence, _hr_operation_platform
from .capture import _save_hr_message, save_hr_capture


def save_unread_observation(
    ctx: RunContext,
    observation: dict,
    *,
    observation_key: str | None = None,
) -> tuple[int, str, bool]:
    """打开会话前登记本次观察；不要求跨次会话或稳定身份。"""

    if not isinstance(observation, dict) or not isinstance(observation.get("ref"), dict):
        raise RecordError("hr_observation_invalid")
    key = _validate_record_key(
        observation_key or f"boss:observation:{uuid.uuid4().hex}",
        "hr_observation_key_invalid",
    )
    now = ctx.now_local()
    with transaction(ctx.connection):
        platform = _hr_operation_platform(ctx)
        existing = ctx.connection.execute(
            """SELECT id, action_result, decision_value FROM workflow_decisions
               WHERE operation_id = ? AND workflow_id = ? AND decision_type = 'unread_discovery'
                 AND subject_key = ?""",
            (ctx.operation_id, HR_WORKFLOW_ID, key),
        ).fetchall()
        if existing:
            if len(existing) != 1 or existing[0]["action_result"] != "pending":
                raise RecordError("unread_discovery_already_closed")
            if _decode_record_json(existing[0]["decision_value"]).get("state") != "pending":
                raise RecordError("unread_discovery_state_conflict")
            return int(existing[0]["id"]), key, False
        decision = WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=HR_WORKFLOW_ID,
            decision_type="unread_discovery",
            subject_type="capture",
            subject_key=key,
            decision_value=_record_json({
                "version": _HR_RECORD_VERSION,
                "state": "pending",
                "platform": platform,
                "observation": observation,
            }),
            authorized=True,
            authorization_source="none",
            authorization_note="unread_conversation_discovered",
            action_taken=False,
            action_result="pending",
            created_at=now,
            updated_at=now,
        )
        return int(insert_model(ctx.connection, decision)), key, True


def unresolved_unread_discoveries(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """列出崩溃恢复需核对的 pending/unknown observation；读取结果不授权重开。"""

    rows = conn.execute(
        """SELECT wd.id AS decision_id, wd.operation_id, wd.subject_key AS observation_key,
                  wd.action_result, wd.decision_value
           FROM workflow_decisions AS wd JOIN operation_records AS op
             ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.workflow_id = ? AND wd.decision_type = 'unread_discovery'
             AND wd.subject_type IN ('capture', 'conversation')
             AND wd.action_result IN ('pending', 'unknown')
           ORDER BY wd.created_at, wd.id""",
        (HR_WORKFLOW_ID, HR_WORKFLOW_ID),
    ).fetchall()
    return [dict(row) for row in rows]


def finish_unread_discovery(
    ctx: RunContext,
    decision_id: int,
    result: str,
    *,
    evidence_message_key: str | None = None,
    capture: dict | None = None,
    _in_transaction: bool = False,
) -> None:
    """核对本 operation 的打开结果；不把 pending/unknown 自动重置为可重试。"""

    if result not in {"performed", "unknown", "not_performed", "needs_review", "already_answered", "superseded"}:
        raise RecordError("unread_discovery_result_invalid")
    if result in {"needs_review", "already_answered"} and not capture:
        raise RecordError("hr_capture_missing")
    capture_key = None
    if capture is not None:
        capture_key = _validate_record_key(capture.get("capture_key"), "hr_capture_key_invalid")
    now = ctx.now_local()
    with nullcontext() if _in_transaction else transaction(ctx.connection):
        _hr_operation_platform(ctx)
        row = ctx.connection.execute(
            """SELECT * FROM workflow_decisions WHERE id = ? AND operation_id = ?
                 AND workflow_id = ? AND decision_type = 'unread_discovery'
                 AND subject_type IN ('capture', 'conversation')""",
            (decision_id, ctx.operation_id, HR_WORKFLOW_ID),
        ).fetchone()
        if row is None:
            raise RecordError("unread_discovery_update_target_invalid")
        payload = _decode_record_json(row["decision_value"])
        if payload.get("state") != "pending" or row["action_result"] != "pending":
            raise RecordError("unread_discovery_state_conflict")
        if result == "performed":
            evidence_message_key = _validate_record_key(
                evidence_message_key, "hr_message_key_invalid"
            )
            evidence = _hr_evidence(ctx.connection, evidence_message_key)
            if capture is not None and capture.get("conversation_key") and (
                evidence["conversation_key"] != capture["conversation_key"]
            ):
                raise RecordError("hr_evidence_conversation_mismatch")
            payload["evidence_message_key"] = evidence_message_key
        payload["state"] = result
        if capture_key is not None:
            payload["capture_key"] = capture_key
        if capture is not None:
            payload["conversation_key"] = capture.get("conversation_key")
            payload["capture_complete"] = capture.get("complete")
        cursor = ctx.connection.execute(
            """UPDATE workflow_decisions SET decision_value = ?, action_result = ?, action_taken = ?,
                 action_at = ?, updated_at = ? WHERE id = ? AND operation_id = ? AND action_result = 'pending'""",
            (_record_json(payload), result, int(result not in {"not_performed", "superseded"}), now, now, decision_id, ctx.operation_id),
        )
        if cursor.rowcount != 1:
            raise RecordError("unread_discovery_update_conflict")


def reconcile_unread_discovery(
    ctx: RunContext,
    decision_id: int,
    result: str,
    *,
    reason: str,
    evidence: dict[str, Any] | None = None,
) -> bool:
    """凭只读核对把 pending/unknown discovery 收敛为终态，不重放设备动作。

    这是跨 operation 的人工核对入口：只允许 ``performed``/``not_performed``/
    ``superseded``，保留原记录并写入 reconciled_from、原因、当前 operation 和
    可选脱敏证据。已终态记录不反转，重复调用保持幂等冲突语义。
    """

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("unread_discovery_id_invalid")
    if result not in {"performed", "not_performed", "superseded"}:
        raise RecordError("unread_discovery_result_invalid")
    if not isinstance(reason, str) or not reason.strip():
        raise RecordError("unread_discovery_reconcile_reason_invalid")
    if evidence is not None and not isinstance(evidence, dict):
        raise RecordError("unread_discovery_reconcile_evidence_invalid")
    now = ctx.now_local()
    conn = ctx.connection
    _begin_immediate(conn)
    try:
        row = conn.execute(
            """SELECT * FROM workflow_decisions WHERE id = ? AND workflow_id = ?
                 AND decision_type = 'unread_discovery'
                 AND subject_type IN ('capture', 'conversation')""",
            (decision_id, HR_WORKFLOW_ID),
        ).fetchone()
        if row is None:
            raise RecordError("unread_discovery_update_target_invalid")
        if row["action_result"] not in {"pending", "unknown"}:
            raise RecordError("unread_discovery_state_conflict")
        payload = _decode_record_json(row["decision_value"])
        if payload.get("state") not in {"pending", "unknown"}:
            raise RecordError("unread_discovery_state_conflict")
        previous = row["action_result"]
        payload["state"] = result
        payload["reconciled_from"] = previous
        payload["reconcile_reason"] = reason
        payload["reconciling_operation_id"] = ctx.operation_id
        if evidence is not None:
            payload["reconcile_evidence"] = dict(evidence)
        cursor = conn.execute(
            """UPDATE workflow_decisions SET decision_value = ?, action_result = ?,
                 action_taken = ?, action_at = ?, updated_at = ?
               WHERE id = ? AND action_result = ?""",
            (_record_json(payload), result, int(result != "not_performed"),
             now, now, decision_id, previous),
        )
        if cursor.rowcount != 1:
            raise RecordError("unread_discovery_update_conflict")
        conn.commit()
        return True
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("unread_discovery_update_failed") from error


def unknown_reply_send_reply_text(conn: sqlite3.Connection, message_key: str) -> str | None:
    """只读取得待核对 unknown_send 对应 hr_reply 记录的回复原文，不写库。"""

    try:
        key = _validate_record_key(message_key, "hr_message_key_invalid")
        row = conn.execute(
            """SELECT wd.decision_value FROM workflow_decisions AS wd
               JOIN operation_records AS op ON op.operation_id = wd.operation_id
               WHERE op.workflow_id = ? AND wd.workflow_id = ?
                 AND wd.decision_type = 'hr_reply' AND wd.subject_type = 'message'
                 AND wd.subject_key = ? ORDER BY wd.id DESC LIMIT 1""",
            (HR_WORKFLOW_ID, HR_WORKFLOW_ID, key),
        ).fetchone()
        if row is None:
            return None
        payload = _decode_record_json(row["decision_value"])
    except (RecordError, sqlite3.Error):
        return None
    text = payload.get("reply_text")
    return text if isinstance(text, str) and text.strip() else None


def commit_hr_capture(
    ctx: RunContext,
    decision_id: int,
    capture: dict,
    entries: list[dict[str, str]],
    *,
    finalize: bool = True,
) -> None:
    """按视口顺序同事务保存双方消息与快照，保留入站锚点和 finalize 语义。"""

    if not isinstance(capture, dict):
        raise RecordError("hr_capture_invalid")
    capture_key = _validate_record_key(capture.get("capture_key"), "hr_capture_key_invalid")
    observation_key = _validate_record_key(
        capture.get("observation_key"), "hr_observation_key_invalid"
    )
    if entries and not capture.get("conversation_key"):
        raise RecordError("hr_conversation_key_invalid")
    with transaction(ctx.connection):
        observed_at = ctx.now_local()
        existing_outbound_counts = {
            (row["message_type"], row["content"]): row["count"]
            for row in ctx.connection.execute(
                """SELECT message_type, content, COUNT(*) AS count FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound'
                     AND classification = 'new_outbound_verified'
                   GROUP BY message_type, content""",
                (capture.get("conversation_key"),),
            )
        }
        outbound_occurrences: dict[tuple[str, str], int] = {}
        new_evidence_count = 0
        for entry in entries:
            key, content = entry["message_key"], entry["content"]
            direction, message_type = entry["direction"], entry["message_type"]
            existing = ctx.connection.execute(
                "SELECT 1 FROM hr_messages WHERE message_key = ?", (key,)
            ).fetchone()
            if direction == "outbound":
                signature = (message_type, content)
                occurrence = outbound_occurrences.get(signature, 0) + 1
                outbound_occurrences[signature] = occurrence
                # 同键仍走完整一致性校验；跨键只与已核验发送对齐，旧采集不能吞掉新消息。
                if existing is None and occurrence <= existing_outbound_counts.get(signature, 0):
                    continue
            _save_hr_message(
                ctx, capture["conversation_key"], key, content,
                direction=direction, message_type=message_type,
                observed_at=observed_at, _in_transaction=True,
            )
            new_evidence_count += int(existing is None and direction == "inbound")
        capture["evidence_saved_count"] = new_evidence_count
        save_hr_capture(
            ctx,
            capture_key,
            observation_key=observation_key,
            observation_decision_id=decision_id,
            capture=capture,
            complete=bool(capture.get("complete")),
            _in_transaction=True,
        )
        if finalize:
            finish_unread_discovery(
                ctx,
                decision_id,
                capture["result"],
                capture=capture,
                evidence_message_key=(
                    capture.get("target_message_key")
                    if capture.get("result") == "performed" else None
                ),
                _in_transaction=True,
            )
