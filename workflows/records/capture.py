"""读写未读 HR 的消息证据、独立聊天快照、视觉审核与历史回复状态。"""

from __future__ import annotations

import hashlib
import json
import sqlite3

from contextlib import nullcontext
from typing import Any
from database.models import HRMessage, WorkflowDecision
from database.queries import insert_model, transaction
from ..context import RunContext

from .common import (
    HR_WORKFLOW_ID,
    RecordError,
    WORKFLOW_ID,
    _HR_RECORD_VERSION,
    _decode_record_json,
    _record_json,
    _valid_sha256_digest,
    _validate_record_key,
)
from .operations import _hr_conversation, _hr_evidence, _hr_operation_platform


# 同键复用可接受的已记录出站分类：已核验发送与早先采集可见出站均保留原审计行。
_RECORDED_OUTBOUND_CLASSIFICATIONS = frozenset({
    "new_outbound_verified",
    "unread_capture_outbound_v1",
})


def _save_hr_message(
    ctx: RunContext,
    conversation_key: str,
    message_key: str,
    content: str,
    *,
    direction: str,
    message_type: str,
    observed_at: str | None = None,
    match_observed_at: bool = False,
    _in_transaction: bool = False,
) -> int:
    """追加不可变入站证据或采集可见出站，同键复用且保留首次观察时间。"""

    conversation_key = _validate_record_key(conversation_key, "hr_conversation_key_invalid")
    message_key = _validate_record_key(message_key, "hr_message_key_invalid")
    if not isinstance(content, str) or not content:
        raise RecordError("hr_evidence_content_invalid")
    if direction not in {"inbound", "outbound"} or message_type not in {
        "text", "card", "image", "voice", "unknown",
    } or (direction == "inbound" and message_type != "text"):
        raise RecordError("hr_evidence_message_invalid")
    classification, reason_code = (
        ("unread_hr_evidence_v1", "unread_inbound_message_evidence")
        if direction == "inbound" else
        ("unread_capture_outbound_v1", "unread_visible_outbound_message")
    )
    observed = ctx.now_local() if observed_at is None else observed_at
    if not isinstance(observed, str) or not observed:
        raise RecordError("hr_evidence_time_invalid")
    with nullcontext() if _in_transaction else transaction(ctx.connection):
        platform = _hr_operation_platform(ctx)
        _hr_conversation(ctx.connection, conversation_key, platform)
        existing = ctx.connection.execute(
            "SELECT * FROM hr_messages WHERE message_key = ?", (message_key,)
        ).fetchone()
        values = (conversation_key, platform, direction, message_type, content,
                  classification, reason_code, observed)
        if existing is not None:
            if not match_observed_at:
                values = (*values[:7], existing["observed_at"])
            actual = tuple(existing[name] for name in (
                "conversation_key", "platform", "direction", "message_type", "content",
                "classification", "reason_code", "observed_at",
            ))
            if actual == values:
                return int(existing["id"])
            # 已核实的出站发送（如 inbox reconcile-reply --confirmed-sent 落库的
            # new_outbound_verified）与早先采集可见出站共享同一稳定键时，只按
            # 方向/类型/正文/会话/平台核对业务身份；分类、原因与观察时间属于
            # 首次落库的审计字段，保留原行不改写，避免把真实已记录出站误报冲突。
            identity_matches = (
                existing["conversation_key"] == conversation_key
                and existing["platform"] == platform
                and existing["direction"] == direction
                and existing["message_type"] == message_type
                and existing["content"] == content
                and (not match_observed_at or existing["observed_at"] == observed)
            )
            if direction == "inbound":
                accepted = (
                    identity_matches
                    and existing["classification"] == classification
                )
            else:
                accepted = (
                    identity_matches
                    and existing["classification"] in _RECORDED_OUTBOUND_CLASSIFICATIONS
                    and (
                        existing["classification"] != "new_outbound_verified"
                        or message_type == "text"
                    )
                )
            if not accepted:
                raise RecordError("hr_evidence_message_key_conflict")
            return int(existing["id"])
        return int(insert_model(ctx.connection, HRMessage(
            message_key=message_key,
            conversation_key=conversation_key,
            platform=platform,
            direction=direction,
            message_type=message_type,
            content=content,
            classification=classification,
            reason_code=reason_code,
            observed_at=observed,
        )))


def save_hr_capture(
    ctx: RunContext,
    capture_key: str,
    *,
    observation_key: str,
    observation_decision_id: int,
    capture: dict,
    complete: bool,
    _in_transaction: bool = False,
) -> int:
    """追加或幂等更新一条独立聊天快照，不把采集记作外部动作。"""

    capture_key = _validate_record_key(capture_key, "hr_capture_key_invalid")
    observation_key = _validate_record_key(observation_key, "hr_observation_key_invalid")
    if type(observation_decision_id) is not int or observation_decision_id <= 0:
        raise RecordError("hr_observation_decision_invalid")
    if not isinstance(capture, dict):
        raise RecordError("hr_capture_invalid")
    now = ctx.now_local()
    payload = dict(capture)
    payload["version"] = _HR_RECORD_VERSION
    payload["state"] = "captured"
    payload["complete"] = bool(complete)
    payload["observation_decision_id"] = observation_decision_id
    payload["captured_at"] = payload.get("observed_at") or now
    encoded = _record_json(payload)
    result = "complete" if complete else "partial"
    with nullcontext() if _in_transaction else transaction(ctx.connection):
        _hr_operation_platform(ctx)
        existing = ctx.connection.execute(
            """SELECT * FROM workflow_decisions
               WHERE workflow_id = ? AND decision_type = 'hr_capture'
                 AND subject_type = 'capture' AND subject_key = ?""",
            (HR_WORKFLOW_ID, capture_key),
        ).fetchone()
        if existing is not None:
            if existing["operation_id"] != ctx.operation_id:
                raise RecordError("hr_capture_operation_conflict")
            previous = _decode_record_json(existing["decision_value"])
            old_messages = previous.get("messages") or []
            new_messages = payload.get("messages") or []
            if previous.get("complete") is True and not complete:
                # 已完成快照的续接可能先写入临时部分视图；不得降级或覆盖完整快照。
                return int(existing["id"])
            if len(new_messages) < len(old_messages):
                raise RecordError("hr_capture_regression")
            if encoded == existing["decision_value"]:
                return int(existing["id"])
            ctx.connection.execute(
                """UPDATE workflow_decisions SET decision_value = ?, action_result = ?, updated_at = ?
                   WHERE id = ? AND operation_id = ?""",
                (encoded, result, now, existing["id"], ctx.operation_id),
            )
            return int(existing["id"])
        record = WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=HR_WORKFLOW_ID,
            decision_type="hr_capture",
            subject_type="capture",
            subject_key=capture_key,
            decision_value=encoded,
            authorized=False,
            authorization_source="none",
            authorization_note="unread_chat_snapshot",
            action_taken=False,
            action_result=result,
            created_at=now,
            updated_at=now,
        )
        return int(insert_model(ctx.connection, record))


def capture_conversation_key(conn: sqlite3.Connection, capture_key: str) -> str | None:
    """读取同一快照已关联的会话键，供恢复写入复用而不重复建档。"""

    row = conn.execute(
        """SELECT decision_value FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = 'hr_capture'
             AND subject_type = 'capture' AND subject_key = ?""",
        (HR_WORKFLOW_ID, _validate_record_key(capture_key, "hr_capture_key_invalid")),
    ).fetchone()
    if row is None:
        return None
    payload = _decode_record_json(row["decision_value"])
    value = payload.get("conversation_key")
    return value if isinstance(value, str) and value else None


def load_hr_capture(conn: sqlite3.Connection, capture_key: str) -> dict[str, Any] | None:
    """按快照键读取一份独立聊天快照，供图节点从数据库重建决策上下文。"""

    capture_key = _validate_record_key(capture_key, "hr_capture_key_invalid")
    row = conn.execute(
        """SELECT decision_value FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = 'hr_capture'
             AND subject_type = 'capture' AND subject_key = ?""",
        (HR_WORKFLOW_ID, capture_key),
    ).fetchone()
    if row is None:
        return None
    return _decode_record_json(row["decision_value"])


def load_hr_decision_material(conn: sqlite3.Connection, conversation_key: str) -> dict[str, Any]:
    """读取会话已保存消息、最近快照的已同步新增后缀与关联职位，不写业务库。"""

    stored = [dict(row) for row in conn.execute(
        """SELECT message_key, direction, message_type, content, observed_at, classification, id
           FROM hr_messages WHERE conversation_key = ? ORDER BY observed_at, id""",
        (conversation_key,),
    ).fetchall()]
    job = conn.execute(
        """SELECT j.title, j.company, j.detail_text, c.position, c.company AS conversation_company
           FROM hr_conversations AS c
           LEFT JOIN jobs AS j ON j.id = c.job_id WHERE c.conversation_key = ?""",
        (conversation_key,),
    ).fetchone()
    title = (job["title"] or job["position"] or None) if job is not None else None
    company = (job["company"] or job["conversation_company"] or None) if job is not None else None
    detail_text = job["detail_text"] if job is not None else None
    job_context = None
    if title is not None or company is not None or detail_text is not None:
        job_context = {"title": title, "company": company,
                       "description": (detail_text or "")[:2_000]}
    snapshots: list[dict[str, Any]] = []
    candidates = conn.execute(
        """SELECT id, decision_value FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = 'hr_capture' AND subject_type = 'capture'
             AND CASE WHEN json_valid(decision_value)
                      THEN json_extract(decision_value, '$.conversation_key') = ? ELSE 0 END
           ORDER BY id DESC LIMIT 5""", (HR_WORKFLOW_ID, conversation_key),
    ).fetchall()
    matching: list[tuple[int, dict[str, Any]]] = []
    for row in candidates:
        try:
            payload = _decode_record_json(row["decision_value"])
        except RecordError:
            continue
        matching.append((int(row["id"]), payload))
    for capture_id, payload in reversed(matching):
        snapshots.append({"id": capture_id, "capture_key": payload.get("capture_key"),
                          "messages": payload.get("messages"),
                          "history_messages": payload.get("history_messages")})
    return {"messages": stored, "snapshots": snapshots, "job_context": job_context}


def save_visual_review(
    ctx: RunContext,
    capture_ref: str,
    payload: dict[str, Any],
) -> int:
    """保存一次视觉审核的脱敏结论、帧引用和程序动作，供事后关联取证。"""

    capture_ref = _validate_record_key(capture_ref, "visual_review_ref_invalid")
    if not isinstance(payload, dict):
        raise RecordError("visual_review_payload_invalid")
    frames = payload.get("frames")
    frame_ref = None
    if isinstance(frames, list) and frames:
        first = frames[0]
        if isinstance(first, (list, tuple)) and len(first) > 1 and isinstance(first[1], str):
            frame_ref = first[1]
    frame_ref = _validate_record_key(frame_ref, "visual_review_frame_ref_invalid")
    stored_payload = {**payload, "capture_ref": capture_ref}
    now = ctx.now_local()
    value = _record_json({
        "version": _HR_RECORD_VERSION,
        "state": "reviewed",
        **stored_payload,
    })
    with transaction(ctx.connection):
        _hr_operation_platform(ctx)
        existing = None
        for row in ctx.connection.execute(
            """SELECT id, decision_value FROM workflow_decisions
               WHERE operation_id = ? AND workflow_id = ? AND decision_type = 'visual_review'
                 ORDER BY id""",
            (ctx.operation_id, HR_WORKFLOW_ID),
        ):
            prior = _decode_record_json(row["decision_value"])
            if prior.get("capture_ref") == capture_ref:
                existing = row
                break
        if existing is not None:
            ctx.connection.execute(
                """UPDATE workflow_decisions SET decision_value = ?, action_result = ?, updated_at = ?
                   WHERE id = ? AND operation_id = ?""",
                (value, "reviewed", now, existing["id"], ctx.operation_id),
            )
            return int(existing["id"])
        record = WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=HR_WORKFLOW_ID,
            decision_type="visual_review",
            subject_type="capture",
            subject_key=frame_ref,
            decision_value=value,
            authorized=False,
            authorization_source="none",
            authorization_note="visual_review_observation",
            action_taken=False,
            action_result="reviewed",
            created_at=now,
            updated_at=now,
        )
        return int(insert_model(ctx.connection, record))


def latest_hr_reply(
    conn: sqlite3.Connection,
    message_key: str,
) -> dict[str, Any] | None:
    """读取某入站键最近一次回复预留，供输入/发送中断后的只读恢复。"""

    message_key = _validate_record_key(message_key, "hr_message_key_invalid")
    row = conn.execute(
        """SELECT wd.id, wd.operation_id, wd.action_result, wd.action_taken, wd.decision_value
           FROM workflow_decisions AS wd JOIN operation_records AS op
             ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.workflow_id = ? AND wd.decision_type = 'hr_reply'
             AND wd.subject_type = 'message' AND wd.subject_key = ?
           ORDER BY wd.id DESC LIMIT 1""",
        (HR_WORKFLOW_ID, HR_WORKFLOW_ID, message_key),
    ).fetchone()
    if row is None:
        return None
    record = dict(row)
    record["payload"] = _decode_record_json(row["decision_value"])
    return record


def known_auto_draft_hashes(conn: sqlite3.Connection, conversation_key: str) -> tuple[str, ...]:
    """列出该会话由本系统自动输入且未发送、可安全替换的草稿 SHA-256。

    只读取业务库并返回哈希，不读取或返回草稿/聊天正文。来源限三种：
    1. 关联职位的 ``send_text`` 已明确失败且 ``action_taken=0``（含事后人工
       审计收敛）时保存在决定里的固定招呼哈希；优先按决定中的
       ``conversation_key`` 关联，兼容旧记录按 ``hr_conversations.job_id``。
    2. 未读回复已尝试输入（``unread_reply_input`` performed/unknown）且该入站
       最新回复不是 performed 时，对应最近 ``hr_decision`` 的回复草稿哈希。
    3. Inbox 人工回复由用户明确确认未发出并收敛为
       ``resolution=confirmed_not_sent`` 的 ``hr_followup_reply`` 记录所保存的
       原文哈希与确认时只读观察到的 ``residual_draft_sha256``；若其后同会话
       已有 performed 回复则不再列出旧草稿。
    其它未知或可能已发送的草稿不由本函数授权替换。
    """

    if conn is None or not isinstance(conversation_key, str) or not conversation_key.strip():
        return ()
    hashes: set[str] = set()
    try:
        job_ids = {
            str(row[0]) for row in conn.execute(
                """SELECT job_id FROM hr_conversations
                   WHERE platform = 'boss' AND conversation_key = ? AND job_id IS NOT NULL""",
                (conversation_key,),
            ).fetchall()
        }
        for row in conn.execute(
            """SELECT subject_key, decision_value FROM workflow_decisions
               WHERE workflow_id = ? AND decision_type = 'send_text'
                 AND subject_type = 'job' AND action_result = 'failed'
                 AND action_taken = 0""",
            (WORKFLOW_ID,),
        ).fetchall():
            try:
                payload = json.loads(row["decision_value"] or "")
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            digest = _valid_sha256_digest(payload.get("sha256"))
            if digest is None:
                continue
            if (
                payload.get("conversation_key") == conversation_key
                or str(row["subject_key"]) in job_ids
            ):
                hashes.add(digest)
        inputs = conn.execute(
            """SELECT DISTINCT wd.subject_key, wd.decision_value
               FROM workflow_decisions AS wd
               JOIN hr_messages AS m ON m.message_key = wd.subject_key
               WHERE wd.workflow_id = ? AND wd.decision_type = 'graph_action'
                 AND wd.subject_type = 'message' AND m.conversation_key = ?""",
            (HR_WORKFLOW_ID, conversation_key),
        ).fetchall()
    except sqlite3.Error as error:
        raise RecordError("auto_draft_history_unavailable") from error
    for row in inputs:
        try:
            value = json.loads(row["decision_value"] or "")
        except (TypeError, ValueError):
            continue
        if not isinstance(value, dict) or value.get("action_type") != "unread_reply_input":
            continue
        if value.get("state") not in {"performed", "unknown"}:
            continue
        message_key = row["subject_key"]
        try:
            latest_reply = conn.execute(
                """SELECT action_result FROM workflow_decisions
                   WHERE workflow_id = ? AND decision_type = 'hr_reply'
                     AND subject_type = 'message' AND subject_key = ?
                   ORDER BY id DESC LIMIT 1""",
                (HR_WORKFLOW_ID, message_key),
            ).fetchone()
            decision = conn.execute(
                """SELECT decision_value FROM workflow_decisions
                   WHERE workflow_id = ? AND decision_type = 'hr_decision'
                     AND subject_type = 'message' AND subject_key = ?
                   ORDER BY id DESC LIMIT 1""",
                (HR_WORKFLOW_ID, message_key),
            ).fetchone()
        except sqlite3.Error as error:
            raise RecordError("auto_draft_history_unavailable") from error
        if latest_reply is not None and latest_reply["action_result"] == "performed":
            continue
        if decision is None:
            continue
        try:
            payload = json.loads(decision["decision_value"] or "")
        except (TypeError, ValueError):
            continue
        reply_text = payload.get("reply_text") if isinstance(payload, dict) else None
        if isinstance(reply_text, str) and reply_text.strip():
            hashes.add(hashlib.sha256(reply_text.strip().encode("utf-8")).hexdigest())
    try:
        inbox_replies = conn.execute(
            """SELECT action_result, decision_value FROM workflow_decisions
               WHERE workflow_id = ? AND decision_type = 'hr_followup_reply'
                 AND subject_type = 'message'
                 AND subject_key IN (SELECT message_key FROM hr_messages WHERE conversation_key = ?)
               ORDER BY id""",
            (HR_WORKFLOW_ID, conversation_key),
        ).fetchall()
    except sqlite3.Error as error:
        raise RecordError("auto_draft_history_unavailable") from error
    has_later_performed = False
    for row in reversed(inbox_replies):
        try:
            payload = json.loads(row["decision_value"] or "")
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if row["action_result"] == "performed" or payload.get("state") == "sent":
            has_later_performed = True
            continue
        if has_later_performed:
            continue
        if (
            row["action_result"] == "not_performed"
            and payload.get("resolution") == "confirmed_not_sent"
        ):
            for field in ("reply_sha256", "residual_draft_sha256"):
                digest = _valid_sha256_digest(payload.get(field))
                if digest is not None:
                    hashes.add(digest)
    return tuple(sorted(hashes))


def previous_hr_decision(conn: sqlite3.Connection, message_key: str) -> dict[str, Any] | None:
    """返回同一入站键最近保存的决定，以便崩溃恢复时复用而不重新求值。"""

    rows = conn.execute(
        """SELECT wd.* FROM workflow_decisions AS wd JOIN operation_records AS op
             ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.workflow_id = ? AND wd.decision_type = 'hr_decision'
             AND wd.subject_type = 'message' AND wd.subject_key = ?
           ORDER BY wd.id DESC LIMIT 1""",
        (HR_WORKFLOW_ID, HR_WORKFLOW_ID, message_key),
    ).fetchall()
    if not rows:
        return None
    row = dict(rows[0])
    row["payload"] = _decode_record_json(row.get("decision_value"))
    return row


def hr_evidence(conn: sqlite3.Connection, message_key: str) -> dict[str, Any]:
    """读取一条经过方向、类型和来源核验的 HR 入站证据。"""

    return dict(_hr_evidence(conn, _validate_record_key(message_key, "hr_message_key_invalid")))


def hr_reply_state(conn: sqlite3.Connection, message_key: str) -> str | None:
    """读取该入站键最近回复状态，供重复扫描跳过已核验回复。"""

    row = conn.execute(
        """SELECT action_result FROM workflow_decisions WHERE workflow_id = ?
           AND decision_type = 'hr_reply' AND subject_type = 'message' AND subject_key = ?
           ORDER BY id DESC LIMIT 1""",
        (HR_WORKFLOW_ID, message_key),
    ).fetchone()
    return str(row["action_result"]) if row is not None else None
