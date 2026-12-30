"""持久化 HR 待办、未知动作待办、追问回复预留/核销与回复状态辅助判断。"""

from __future__ import annotations

import hashlib
import sqlite3

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import Any, Literal
from database.models import HRMessage, WorkflowDecision
from database.queries import (
    boss_conversation_key,
    has_unresolved_inbox_send,
    insert_model,
    transaction,
)
from ..context import RunContext

from .common import (
    HR_WORKFLOW_ID,
    RecordError,
    VerifiedOutbound,
    _HR_RECORD_VERSION,
    _append_decision_transition,
    _begin_immediate,
    _decision_for_update,
    _decode_record_json,
    _record_json,
    _valid_sha256_digest,
    _validate_record_key,
)
from .operations import _hr_conversation, _hr_evidence, _hr_operation_platform
from .capture import hr_reply_state


def save_hr_followup(ctx: RunContext, message_key: str, task: dict[str, Any]) -> tuple[int, bool]:
    """为一条入站消息持久化 pending 人工待办，并按消息键幂等复用。"""

    message_key = _validate_record_key(message_key, "hr_message_key_invalid")
    if not isinstance(task, dict) or task.get("message_key") != message_key:
        raise RecordError("hr_followup_message_mismatch")
    encoded = _record_json({"version": _HR_RECORD_VERSION, "state": "pending", **task})
    now = ctx.now_local()
    with transaction(ctx.connection):
        _hr_operation_platform(ctx)
        _hr_evidence(ctx.connection, message_key)
        row = ctx.connection.execute(
            """SELECT id, decision_value, action_result FROM workflow_decisions
               WHERE workflow_id = ? AND decision_type = 'hr_followup'
                 AND subject_type = 'message' AND subject_key = ?
               ORDER BY id DESC LIMIT 1""",
            (HR_WORKFLOW_ID, message_key),
        ).fetchone()
        if row is not None:
            return int(row["id"]), False
        record = WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=HR_WORKFLOW_ID,
            decision_type="hr_followup",
            subject_type="message",
            subject_key=message_key,
            decision_value=encoded,
            authorized=False,
            authorization_source="none",
            authorization_note="human_task_requires_review",
            action_taken=False,
            action_result="pending",
            created_at=now,
            updated_at=now,
        )
        return int(insert_model(ctx.connection, record)), True


def save_unknown_action_followup(
    ctx: RunContext, *, conversation_key: str, message_key: str,
    action_type: str, reason_code: str, evidence_ref: str | None,
) -> tuple[int, bool]:
    """为 unknown 外部动作创建按会话和动作类型幂等的 Inbox 待办。"""

    conversation_key = _validate_record_key(conversation_key, "hr_conversation_key_invalid")
    message_key = _validate_record_key(message_key, "hr_message_key_invalid")
    action_type = _validate_record_key(action_type, "hr_unknown_action_type_invalid")
    reason_codes = {"unknown_send", "unknown_action", "unknown_delete"}
    if reason_code not in reason_codes:
        raise RecordError("hr_unknown_action_reason_invalid")
    if evidence_ref is not None and (
        not isinstance(evidence_ref, str) or not evidence_ref or Path(evidence_ref).is_absolute()
        or PureWindowsPath(evidence_ref).drive or ".." in PureWindowsPath(evidence_ref).parts
    ):
        raise RecordError("hr_unknown_action_evidence_invalid")
    now = ctx.now_local()
    conn = ctx.connection
    with transaction(conn):
        _hr_operation_platform(ctx)
        message = _hr_evidence(conn, message_key)
        if message["conversation_key"] != conversation_key:
            raise RecordError("hr_evidence_conversation_mismatch")
        completed = conn.execute(
            """SELECT 1 FROM workflow_decisions WHERE workflow_id = ?
               AND decision_type = 'graph_action' AND subject_type = 'conversation'
               AND subject_key = ? AND action_result = 'performed'
               AND decision_value LIKE ? LIMIT 1""",
            (HR_WORKFLOW_ID, conversation_key, '%"action_type":"' + action_type + '"%'),
        ).fetchone()
        if action_type == "rejected_delete":
            completed = completed or conn.execute(
                """SELECT 1 FROM workflow_decisions WHERE workflow_id = ?
                   AND decision_type = 'rejected_delete' AND subject_type = 'conversation'
                   AND subject_key = ? AND action_result = 'performed' LIMIT 1""",
                (HR_WORKFLOW_ID, conversation_key),
            ).fetchone()
        if completed is not None:
            return 0, False
        rows = conn.execute(
            """SELECT id, decision_value FROM workflow_decisions WHERE workflow_id = ?
               AND decision_type = 'hr_followup' AND subject_type = 'message'
               AND action_result = 'pending' ORDER BY id DESC""",
            (HR_WORKFLOW_ID,),
        ).fetchall()
        for row in rows:
            prior = _decode_record_json(row["decision_value"])
            if (prior.get("unknown_action_type") == action_type
                    and prior.get("conversation_key") == conversation_key):
                return int(row["id"]), False
        conversation = _hr_conversation(conn, conversation_key, "boss")
        payload = {
            "version": _HR_RECORD_VERSION, "state": "pending",
            "message_key": message_key, "conversation_key": conversation_key,
            "original_question": message["content"],
            "evidence": [{"message_key": message_key}],
            "intent": "uncertain", "sub_intents": [], "reason_codes": [reason_code],
            "missing_fact_keys": [], "suggested_reply": None,
            "unknown_action_type": action_type, "evidence_ref": evidence_ref,
            "contact_name": conversation["contact_name"], "company": conversation["company"],
            "position": conversation["position"],
        }
        record = WorkflowDecision(
            operation_id=ctx.operation_id, workflow_id=HR_WORKFLOW_ID,
            decision_type="hr_followup", subject_type="message", subject_key=message_key,
            decision_value=_record_json(payload), authorized=False, authorization_source="none",
            authorization_note="unknown_action_requires_review", action_taken=False,
            action_result="pending", created_at=now, updated_at=now,
        )
        return int(insert_model(conn, record)), True


def _hr_followup_for_update(conn: sqlite3.Connection, decision_id: int) -> sqlite3.Row:
    """读取可变更的指定待办，并确认其状态镜像与数据库真源一致。"""

    row = conn.execute(
        """SELECT * FROM workflow_decisions WHERE id = ? AND workflow_id = ?
             AND decision_type = 'hr_followup' AND subject_type = 'message'""",
        (decision_id, HR_WORKFLOW_ID),
    ).fetchone()
    if row is None:
        raise RecordError("hr_followup_not_found")
    payload = _decode_record_json(row["decision_value"])
    if payload.get("state") != row["action_result"]:
        raise RecordError("hr_followup_record_failed")
    return row


def _followup_transition(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    result: str,
    now: str,
    audit: dict[str, Any],
) -> bool:
    """追加待办生命周期审计并同步 action_result 与 decision_value.state。"""

    payload = _decode_record_json(row["decision_value"])
    current = str(row["action_result"] or "")
    if current == result and payload.get("state") == result:
        return False
    if current != "pending" or payload.get("state") != "pending":
        raise RecordError("hr_followup_state_conflict")
    payload["state"] = result
    payload.setdefault("transitions", []).append({"from": "pending", "to": result, "at": now, **audit})
    cursor = conn.execute(
        """UPDATE workflow_decisions SET decision_value = ?, action_result = ?,
             action_at = ?, updated_at = ? WHERE id = ? AND action_result = 'pending'""",
        (_record_json(payload), result, now, now, row["id"]),
    )
    if cursor.rowcount != 1:
        raise RecordError("hr_followup_record_failed")
    return True


@contextmanager
def _begin_hr_followup_write(conn: sqlite3.Connection, *, suppress_cause: bool = False):
    """以收件箱稳定原因码开启并包裹序列化写事务：正常退出提交，异常回滚并映射错误码。"""

    try:
        _begin_immediate(conn)
    except RecordError as error:
        raise RecordError("hr_followup_record_failed") from error
    try:
        yield
        conn.commit()
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        if suppress_cause:
            raise RecordError("hr_followup_record_failed") from None
        raise RecordError("hr_followup_record_failed") from error


def record_hr_followup_verification(
    ctx: RunContext, decision_id: int, *, verification: dict[str, Any],
) -> bool:
    """只更新 pending 待办的核对展示依据；终态不覆盖，其余 payload 原样保留。"""

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("hr_followup_id_invalid")
    reasons = {
        "verified": {None, "answered_external"},
        "missing": {"conversation_missing"},
        "ambiguous": {"conversation_ambiguous", "contact_ambiguous", "conversation_relocated_ambiguous"},
        "unverified": {
            "target_message_unavailable", "target_message_not_visible", "latest_tail_not_visible",
            "outbound_identity_unavailable", "budget_exhausted", "contact_scan_incomplete",
            "conversation_scan_incomplete", "action_not_proven",
            "outbound_matches_multiple", "outbound_text_mismatch", "reply_text_unavailable",
        },
    }
    fields = {"status", "reason_code", "observed_at", "evidence_ref", "scan_complete", "budget_exhausted"}
    allowed = fields | {"filter_restore"}
    if (not isinstance(verification, dict)
            or not fields.issubset(verification) or not set(verification) <= allowed):
        raise RecordError("hr_followup_verification_invalid")
    if "filter_restore" in verification and verification["filter_restore"] not in {
        "restored", "failed", "not_needed", "not_restored_original_mode_unknown",
    }:
        raise RecordError("hr_followup_verification_invalid")
    status, reason = verification["status"], verification["reason_code"]
    if (not isinstance(status, str) or status not in reasons
            or reason is not None and not isinstance(reason, str)
            or reason not in reasons[status]
            or type(verification["scan_complete"]) is not bool
            or type(verification["budget_exhausted"]) is not bool):
        raise RecordError("hr_followup_verification_invalid")
    try:
        datetime.fromisoformat(verification["observed_at"])
    except (TypeError, ValueError):
        raise RecordError("hr_followup_verification_invalid") from None
    evidence = verification["evidence_ref"]
    if evidence is not None and (
        not isinstance(evidence, str) or not evidence or any(ord(char) < 32 for char in evidence)
        or Path(evidence).is_absolute() or PureWindowsPath(evidence).drive
        or PureWindowsPath(evidence).root or ".." in PureWindowsPath(evidence).parts
    ):
        raise RecordError("hr_followup_verification_invalid")
    conn = ctx.connection
    with _begin_hr_followup_write(conn, suppress_cause=True):
        _hr_operation_platform(ctx)
        row = _decision_for_update(
            conn, decision_id=decision_id, workflow_id=HR_WORKFLOW_ID,
            decision_type="hr_followup", missing_reason="hr_followup_not_found",
            subject_type="message",
        )
        if row["action_result"] != "pending":
            return False
        payload = _decode_record_json(row["decision_value"])
        if payload.get("verification") == verification:
            return False
        payload["verification"] = verification
        conn.execute(
            "UPDATE workflow_decisions SET decision_value = ?, updated_at = ? WHERE id = ?",
            (_record_json(payload), ctx.now_local(), decision_id),
        )
        return True


def close_stale_followups_after_hr_rejection(
    ctx: RunContext,
    *,
    conversation_key: str,
    message_key: str,
) -> int:
    """HR 明确拒绝且无需回复时，关闭同会话遗留的普通 pending 待办并留审计。

    只处理普通 HR 人工待办；发现同会话仍有 unknown/pending/reserved 回复、图动作、
    拒绝删除或 unknown 动作待办时整体保持不动，避免自动关闭需要核对或人工决策的项。
    """

    conversation_key = _validate_record_key(
        conversation_key, "hr_conversation_key_invalid")
    message_key = _validate_record_key(message_key, "hr_message_key_invalid")
    conn = ctx.connection
    with _begin_hr_followup_write(conn, suppress_cause=True):
        _hr_operation_platform(ctx)
        evidence = _hr_evidence(conn, message_key)
        if evidence["conversation_key"] != conversation_key:
            raise RecordError("hr_followup_target_mismatch")
        unknown = conn.execute(
            """SELECT 1 FROM workflow_decisions AS wd
               WHERE wd.workflow_id = ? AND wd.action_result = 'unknown'
                 AND (
                   (wd.subject_type = 'conversation' AND wd.subject_key = ?)
                   OR (wd.subject_type = 'message' AND wd.subject_key IN (
                       SELECT message_key FROM hr_messages WHERE conversation_key = ?))
                 ) LIMIT 1""",
            (HR_WORKFLOW_ID, conversation_key, conversation_key),
        ).fetchone()
        if unknown is not None:
            return 0
        unresolved = conn.execute(
            """SELECT 1 FROM workflow_decisions AS wd
               WHERE wd.workflow_id = ? AND wd.action_result IN ('pending', 'reserved')
                 AND (
                   (wd.decision_type = 'graph_action' AND wd.subject_type = 'conversation'
                    AND wd.subject_key = ?)
                   OR (wd.decision_type IN ('hr_reply', 'hr_followup_reply')
                       AND wd.subject_type = 'message' AND wd.subject_key IN (
                           SELECT message_key FROM hr_messages WHERE conversation_key = ?))
                   OR (wd.decision_type = 'rejected_delete' AND wd.subject_key = ?)
                 ) LIMIT 1""",
            (HR_WORKFLOW_ID, conversation_key, conversation_key, conversation_key),
        ).fetchone()
        if unresolved is not None:
            return 0
        rows = conn.execute(
            """SELECT wd.* FROM workflow_decisions AS wd
               JOIN hr_messages AS m ON m.message_key = wd.subject_key
               WHERE m.conversation_key = ? AND wd.workflow_id = ?
                 AND wd.decision_type = 'hr_followup' AND wd.subject_type = 'message'
                 AND wd.action_result = 'pending'
               ORDER BY wd.id""",
            (conversation_key, HR_WORKFLOW_ID),
        ).fetchall()
        now = ctx.now_local()
        closed = 0
        pending_rows = []
        for row in rows:
            payload = _decode_record_json(row["decision_value"])
            if payload.get("unknown_action_type") is not None:
                return 0
            reason_codes = payload.get("reason_codes")
            if isinstance(reason_codes, list) and any(
                code in {"unknown_send", "unknown_action", "unknown_delete"}
                for code in reason_codes
            ):
                return 0
            pending_rows.append(row)
        for row in pending_rows:
            if _followup_transition(
                conn, row, result="superseded", now=now,
                audit={
                    "reason": "hr_rejected_no_reply_required",
                    "decision_message_key": message_key,
                },
            ):
                closed += 1
        return closed


def resolve_hr_followup(
    ctx: RunContext,
    decision_id: int,
    *,
    result: Literal["answered", "dismissed"],
    note: str,
    external_outbound_keys: tuple[str, ...] | None = None,
) -> bool:
    """关闭 pending 并审计；可选外部出站键以结构化字段记录 answered_external。"""

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("hr_followup_id_invalid")
    if not isinstance(result, str) or result not in {"answered", "dismissed"}:
        raise RecordError("hr_followup_result_invalid")
    if not isinstance(note, str) or not note.strip():
        raise RecordError("hr_followup_note_invalid")
    if external_outbound_keys is not None and (
        result != "answered" or not isinstance(external_outbound_keys, tuple) or not external_outbound_keys
        or any(not isinstance(key, str) or not key or key != key.strip() for key in external_outbound_keys)
    ):
        raise RecordError("hr_followup_reply_evidence_mismatch")
    now = ctx.now_local()
    conn = ctx.connection
    with _begin_hr_followup_write(conn):
        _hr_operation_platform(ctx)
        row = _hr_followup_for_update(conn, decision_id)
        changed = _followup_transition(conn, row, result=result, now=now, audit={"note": note})
        if changed:
            conn.execute(
                """UPDATE workflow_decisions SET authorized = 1, authorization_source = ?, updated_at = ?
                   WHERE id = ?""",
                (ctx.authorization_source("inbox_reply", True), now, decision_id),
            )
        if changed and external_outbound_keys is not None:
            payload = _decode_record_json(conn.execute(
                "SELECT decision_value FROM workflow_decisions WHERE id = ?", (decision_id,),
            ).fetchone()[0])
            payload["resolution"] = "answered_external"
            payload["external_outbound_message_keys"] = list(external_outbound_keys)
            conn.execute("UPDATE workflow_decisions SET decision_value = ? WHERE id = ?",
                         (_record_json(payload), decision_id))
        return changed


def resolve_unknown_followup(
    ctx: RunContext, decision_id: int, *, evidence_ref: str,
) -> bool:
    """以只读核对证据把 unknown 动作待办升级为 performed 并关闭。"""

    if not isinstance(evidence_ref, str) or not evidence_ref or Path(evidence_ref).is_absolute():
        raise RecordError("hr_unknown_action_evidence_invalid")
    now = ctx.now_local()
    conn = ctx.connection
    with _begin_hr_followup_write(conn, suppress_cause=True):
        _hr_operation_platform(ctx)
        row = _hr_followup_for_update(conn, decision_id)
        payload = _decode_record_json(row["decision_value"])
        if payload.get("unknown_action_type") not in {
            "unread_reply_send", "unread_resume", "unread_wechat_entry",
            "unread_wechat_confirm", "unread_phone_entry", "unread_phone_confirm",
            "rejected_delete",
        }:
            raise RecordError("hr_unknown_action_type_invalid")
        changed = _followup_transition(
            conn, row, result="answered", now=now,
            audit={"note": "unknown_action_verified", "evidence_ref": evidence_ref},
        )
        if changed:
            updated = _decode_record_json(conn.execute(
                "SELECT decision_value FROM workflow_decisions WHERE id = ?", (decision_id,),
            ).fetchone()[0])
            updated["resolution"] = "performed"
            updated["verification_evidence_ref"] = evidence_ref
            conn.execute("UPDATE workflow_decisions SET decision_value = ? WHERE id = ?",
                         (_record_json(updated), decision_id))
        return changed


def mark_followup_superseded(ctx: RunContext, decision_id: int, *, reason: str) -> bool:
    """以新入站或成功答复为由，将一条仍待处理的旧片段标记 superseded。"""

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("hr_followup_id_invalid")
    if not isinstance(reason, str) or not reason.strip():
        raise RecordError("hr_followup_supersede_reason_invalid")
    now = ctx.now_local()
    conn = ctx.connection
    with _begin_hr_followup_write(conn):
        _hr_operation_platform(ctx)
        row = _hr_followup_for_update(conn, decision_id)
        changed = _followup_transition(conn, row, result="superseded", now=now, audit={"reason": reason})
        return changed


def reserve_hr_followup_reply(
    ctx: RunContext,
    message_key: str,
    followup_id: int | None = None,
    *,
    reply_sha256: str | None = None,
    confirmed_replace_draft_sha256: str | None = None,
) -> tuple[int, bool]:
    """为会话级人工回复建立唯一发送预留；未决结果不重放，已成功回复可再次手动发送。

    ``message_key`` 只作为会话内入站证据和审计锚点，不要求是最新入站；
    ``followup_id`` 可选，传入时须为同一入站键下仍 pending 的待办。
    ``reply_sha256`` 仅保存待发送原文的哈希，供明确失败且未发送后的残留草稿
    安全识别与替换，不存储或返回正文。
    ``confirmed_replace_draft_sha256`` 仅保存用户显式确认清空当前输入框草稿时
    只读观察到的草稿 SHA-256，作为哈希级审计证据，不保存或返回草稿正文。
    """

    try:
        message_key = _validate_record_key(message_key, "hr_followup_reply_message_invalid")
    except RecordError as error:
        raise RecordError("hr_followup_reply_message_invalid") from error
    if followup_id is not None and (type(followup_id) is not int or followup_id <= 0):
        raise RecordError("hr_followup_id_invalid")
    if reply_sha256 is not None and _valid_sha256_digest(reply_sha256) is None:
        raise RecordError("hr_followup_reply_message_invalid")
    if (
        confirmed_replace_draft_sha256 is not None
        and _valid_sha256_digest(confirmed_replace_draft_sha256) is None
    ):
        raise RecordError("hr_followup_reply_message_invalid")
    now = ctx.now_local()
    conn = ctx.connection
    with _begin_hr_followup_write(conn):
        platform = _hr_operation_platform(ctx)
        try:
            evidence = _hr_evidence(conn, message_key)
        except RecordError as error:
            reason = ("hr_followup_reply_target_mismatch" if error.reason == "hr_evidence_platform_mismatch"
                      else "hr_followup_reply_message_invalid")
            raise RecordError(reason) from error
        if evidence["conversation_platform"] != platform:
            raise RecordError("hr_followup_reply_target_mismatch")
        if followup_id is not None:
            followup = _hr_followup_for_update(conn, followup_id)
            if followup["subject_key"] != message_key or followup["action_result"] != "pending":
                raise RecordError("hr_followup_reply_target_mismatch")
        rows = conn.execute(
            """SELECT id, operation_id, action_result, decision_value FROM workflow_decisions
               WHERE workflow_id = ? AND decision_type = 'hr_followup_reply'
                 AND subject_type = 'message' AND subject_key = ? ORDER BY id DESC""",
            (HR_WORKFLOW_ID, message_key),
        ).fetchall()
        for prior in rows:
            payload = _decode_record_json(prior["decision_value"])
            if payload.get("followup_id") != followup_id:
                continue
            if prior["action_result"] == "pending" and payload.get("state") == "reserved":
                if prior["operation_id"] == ctx.operation_id:
                    return int(prior["id"]), False
                raise RecordError("hr_followup_reply_unresolved")
            if prior["action_result"] == "unknown" or payload.get("state") == "unknown":
                raise RecordError("hr_followup_reply_unresolved")
        if has_unresolved_inbox_send(conn, evidence["conversation_key"]):
            raise RecordError("hr_followup_reply_unresolved")
        payload = {
            "version": _HR_RECORD_VERSION,
            "state": "reserved",
            "message_key": message_key,
            "conversation_key": evidence["conversation_key"],
            "followup_id": followup_id,
            "transitions": [{"from": None, "to": "reserved", "at": now}],
        }
        if reply_sha256 is not None:
            payload["reply_sha256"] = reply_sha256
        if confirmed_replace_draft_sha256 is not None:
            payload["confirmed_replace_draft_sha256"] = confirmed_replace_draft_sha256
        decision_id = int(insert_model(conn, WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=HR_WORKFLOW_ID,
            decision_type="hr_followup_reply",
            subject_type="message",
            subject_key=message_key,
            decision_value=_record_json(payload),
            authorized=True,
            authorization_source=ctx.authorization_source("inbox_reply", True),
            authorization_note="user_requested_hr_followup_reply",
            action_taken=False,
            action_result="pending",
            created_at=now,
            updated_at=now,
        )))
        return decision_id, True


def record_hr_followup_reply_result(
    ctx: RunContext,
    decision_id: int,
    result: Literal["sent", "unknown", "not_performed"],
    *,
    evidence: VerifiedOutbound | None = None,
) -> bool:
    """核记人工答复结果；sent 与核验出站、待办逐条关闭同事务提交。

    unknown 预留仅允许凭同一核验出站证据收敛为 sent（补存出站并关闭待办），
    不允许降级为 not_performed 或改写其他终态。
    """

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("hr_followup_id_invalid")
    if not isinstance(result, str) or result not in {"sent", "unknown", "not_performed"}:
        raise RecordError("hr_followup_reply_result_invalid")
    if result == "sent" and evidence is None:
        raise RecordError("hr_followup_reply_evidence_required")
    if result != "sent" and evidence is not None:
        raise RecordError("hr_followup_reply_evidence_mismatch")
    if evidence is not None and not isinstance(evidence, VerifiedOutbound):
        raise RecordError("hr_followup_reply_evidence_mismatch")
    now = ctx.now_local()
    conn = ctx.connection
    with _begin_hr_followup_write(conn):
        platform = _hr_operation_platform(ctx)
        row = _decision_for_update(
            conn, decision_id=decision_id, operation_id=ctx.operation_id,
            workflow_id=HR_WORKFLOW_ID, decision_type="hr_followup_reply",
            missing_reason="hr_followup_reply_update_conflict", subject_type="message",
        )
        payload = _decode_record_json(row["decision_value"])
        message_key = str(row["subject_key"] or "")
        if payload.get("state") != "reserved" or row["action_result"] != "pending":
            # unknown 预留仅允许凭已核验的发送证据收敛为 sent，不允许降级或改写其他终态。
            reconciling_unknown = (
                payload.get("state") == "unknown"
                and row["action_result"] == "unknown"
                and result == "sent"
                and evidence is not None
            )
            if not reconciling_unknown:
                db_result = {"sent": "performed", "unknown": "unknown", "not_performed": "not_performed"}[result]
                if payload.get("state") != result or row["action_result"] != db_result:
                    raise RecordError("hr_followup_reply_update_conflict")
                if result == "sent":
                    assert evidence is not None
                    _validate_followup_outbound(evidence, message_key, payload)
                    stored = conn.execute("SELECT * FROM hr_messages WHERE message_key = ?", (evidence.message_key,)).fetchone()
                    if stored is None or not _same_followup_outbound(stored, evidence):
                        raise RecordError("hr_followup_reply_evidence_mismatch")
                return False
        try:
            target = _hr_evidence(conn, message_key)
        except RecordError as error:
            raise RecordError("hr_followup_reply_target_mismatch") from error
        if target["conversation_platform"] != platform or target["conversation_key"] is None:
            raise RecordError("hr_followup_reply_target_mismatch")
        followup_id = payload.get("followup_id")
        if followup_id is not None:
            if type(followup_id) is not int:
                raise RecordError("hr_followup_reply_target_mismatch")
            followup = _hr_followup_for_update(conn, followup_id)
            if followup["subject_key"] != message_key:
                raise RecordError("hr_followup_reply_target_mismatch")
        action_result = {"sent": "performed", "unknown": "unknown", "not_performed": "not_performed"}[result]
        action_taken = result != "not_performed"
        transition: dict[str, Any] = {"from": payload.get("state") or "reserved", "to": result, "at": now}
        if result == "sent":
            assert evidence is not None
            _store_followup_reply_outbound(conn, evidence, message_key, payload, now)
            transition["evidence"] = {"message_key": evidence.message_key, "content": evidence.content,
                                      "observed_at": evidence.observed_at}
            payload["outbound_message_key"] = evidence.message_key
        _append_decision_transition(payload, transition, state=result)
        expected_current = "pending" if transition["from"] == "reserved" else "unknown"
        cursor = conn.execute(
            """UPDATE workflow_decisions SET decision_value = ?, action_taken = ?, action_result = ?,
                 action_at = ?, updated_at = ? WHERE id = ? AND action_result = ?""",
            (_record_json(payload), int(action_taken), action_result, now, now, decision_id, expected_current),
        )
        if cursor.rowcount != 1:
            raise RecordError("hr_followup_reply_update_conflict")
        if result == "sent":
            assert evidence is not None
            _close_followups_after_reply(conn, evidence.conversation_key, evidence.observed_at,
                                         evidence.message_key, decision_id, now)
        return True


def _validate_relative_evidence_ref(evidence_ref: Any, reason: str) -> str:
    """校验审计证据引用是非空、控制字符安全的本机相对引用。"""

    if (
        not isinstance(evidence_ref, str) or not evidence_ref
        or any(ord(char) < 32 for char in evidence_ref)
        or Path(evidence_ref).is_absolute() or PureWindowsPath(evidence_ref).drive
        or PureWindowsPath(evidence_ref).root or ".." in PureWindowsPath(evidence_ref).parts
    ):
        raise RecordError(reason)
    return evidence_ref


def _validate_not_sent_verification(verification: Any) -> dict[str, Any]:
    """校验“用户确认未发出”所依据的只读核对证据，拒绝无证据或已发现出站。"""

    fields = {
        "status", "reason_code", "observed_at", "evidence_ref",
        "scan_complete", "budget_exhausted", "unmatched_outbound_message_keys",
    }
    if not isinstance(verification, dict) or set(verification) != fields:
        raise RecordError("hr_followup_reply_confirmation_evidence_invalid")
    if (
        verification["status"] != "verified"
        or verification["reason_code"] is not None
        or verification["unmatched_outbound_message_keys"] != []
        or type(verification["scan_complete"]) is not bool
        or type(verification["budget_exhausted"]) is not bool
        or verification["budget_exhausted"] is not False
    ):
        raise RecordError("hr_followup_reply_confirmation_evidence_invalid")
    try:
        datetime.fromisoformat(verification["observed_at"])
    except (TypeError, ValueError):
        raise RecordError("hr_followup_reply_confirmation_evidence_invalid") from None
    _validate_relative_evidence_ref(
        verification["evidence_ref"], "hr_followup_reply_confirmation_evidence_invalid",
    )
    return dict(verification)


def confirm_hr_followup_reply_not_sent(
    ctx: RunContext,
    decision_id: int,
    *,
    conversation_key: str,
    verification: dict[str, Any],
    confirmed_not_sent: bool,
    residual_draft_sha256: str | None = None,
) -> bool:
    """用户在明确确认未发出且只读核对无未记录出站后，收敛 unknown 回复预占。

    仅允许 `action_result/state == unknown` 的 `hr_followup_reply` 转为
    `not_performed`，并记录 `resolution=confirmed_not_sent` 与只读核对证据；
    `performed`、`reserved`、已终态或未显式确认的记录一律拒绝，不自动降级。
    ``residual_draft_sha256`` 为确认时只读观察到的手机输入框残留草稿哈希，
    只保存哈希供后续安全续发/替换，不保存正文；格式非法直接拒绝。
    """

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("hr_followup_id_invalid")
    conversation_key = _validate_record_key(
        conversation_key, "hr_followup_reply_target_mismatch",
    )
    if confirmed_not_sent is not True:
        raise RecordError("hr_followup_reply_confirmation_required")
    if residual_draft_sha256 is not None and _valid_sha256_digest(residual_draft_sha256) is None:
        raise RecordError("hr_followup_reply_confirmation_evidence_invalid")
    checked = _validate_not_sent_verification(verification)
    now = ctx.now_local()
    conn = ctx.connection
    with _begin_hr_followup_write(conn):
        platform = _hr_operation_platform(ctx)
        row = _decision_for_update(
            conn, decision_id=decision_id, workflow_id=HR_WORKFLOW_ID,
            decision_type="hr_followup_reply",
            missing_reason="hr_followup_reply_decision_unavailable",
            subject_type="message",
        )
        payload = _decode_record_json(row["decision_value"])
        message_key = _validate_record_key(
            row["subject_key"], "hr_followup_reply_target_mismatch",
        )
        try:
            evidence = _hr_evidence(conn, message_key)
        except RecordError as error:
            raise RecordError("hr_followup_reply_target_mismatch") from error
        if (
            evidence["conversation_platform"] != platform
            or evidence["conversation_key"] != conversation_key
            or payload.get("conversation_key") != conversation_key
            or payload.get("message_key") != message_key
        ):
            raise RecordError("hr_followup_reply_target_mismatch")
        if row["action_result"] == "unknown" and payload.get("state") == "unknown":
            payload["state"] = "not_performed"
            payload["resolution"] = "confirmed_not_sent"
            payload["not_sent_verification"] = checked
            if residual_draft_sha256 is not None:
                payload["residual_draft_sha256"] = residual_draft_sha256
            transitions = payload.setdefault("transitions", [])
            if not isinstance(transitions, list):
                raise RecordError("hr_followup_reply_update_conflict")
            transitions.append({
                "from": "unknown", "to": "not_performed", "at": now,
                "reason": "user_confirmed_not_sent", "confirmed_not_sent": True,
                "evidence_ref": checked["evidence_ref"],
                "observed_at": checked["observed_at"],
            })
            cursor = conn.execute(
                """UPDATE workflow_decisions SET decision_value = ?, action_taken = 0,
                     action_result = 'not_performed', action_at = ?, updated_at = ?
                   WHERE id = ? AND action_result = 'unknown'""",
                (_record_json(payload), now, now, decision_id),
            )
            if cursor.rowcount != 1:
                raise RecordError("hr_followup_reply_update_conflict")
            return True
        if (
            row["action_result"] == "not_performed"
            and payload.get("state") == "not_performed"
            and payload.get("resolution") == "confirmed_not_sent"
        ):
            return False
        raise RecordError("hr_followup_reply_not_unknown")


def _validate_sent_verification(
    verification: Any, *, outbound_message_key: str, auto_verified: bool = False,
) -> dict[str, Any]:
    """校验已发送收敛所依据的唯一文本出站核对证据与来源原因码。"""

    fields = {
        "status", "reason_code", "observed_at", "evidence_ref",
        "scan_complete", "budget_exhausted", "target_inbound_visible",
        "outbound_message_key",
    }
    expected_reason = (
        "auto_verified_delivered_match" if auto_verified else "outbound_unique_match"
    )
    if not isinstance(verification, dict) or set(verification) != fields:
        raise RecordError("hr_followup_reply_confirmation_evidence_invalid")
    if (
        verification["status"] != "verified"
        or verification["reason_code"] != expected_reason
        or verification["target_inbound_visible"] is not True
        or type(verification["scan_complete"]) is not bool
        or type(verification["budget_exhausted"]) is not bool
        or verification["budget_exhausted"] is not False
        or verification["outbound_message_key"] != outbound_message_key
    ):
        raise RecordError("hr_followup_reply_confirmation_evidence_invalid")
    try:
        datetime.fromisoformat(verification["observed_at"])
    except (TypeError, ValueError):
        raise RecordError("hr_followup_reply_confirmation_evidence_invalid") from None
    _validate_relative_evidence_ref(
        verification["evidence_ref"], "hr_followup_reply_confirmation_evidence_invalid",
    )
    return dict(verification)


def confirm_hr_followup_reply_sent(
    ctx: RunContext,
    decision_id: int,
    *,
    conversation_key: str,
    evidence: VerifiedOutbound,
    verification: dict[str, Any],
    confirmed_sent: bool = False,
    auto_verified: bool = False,
) -> bool:
    """用户显式确认或自动只读核对已送达后，把 unknown 回复收敛为 sent。

    仅允许跨 operation 把 `action_result/state == unknown` 的
    `hr_followup_reply` 经既有发送成功合同收敛为 `performed`/`sent`，补存唯一
    `new_outbound_verified` 出站并按最新入站结清 pending 待办，同时保存
    `resolution=confirmed_sent`（自动核对为 `auto_verified_sent`）、
    `sent_verification`、来源字段与 transition；原文哈希必须与预留 payload 的
    `reply_sha256` 精确一致。已 sent 的同证据重放幂等返回 False；`reserved`、
    `not_performed` 等非 unknown 状态一律拒绝，不自动降级。
    """

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("hr_followup_id_invalid")
    conversation_key = _validate_record_key(
        conversation_key, "hr_followup_reply_target_mismatch",
    )
    if type(confirmed_sent) is not bool or type(auto_verified) is not bool:
        raise RecordError("hr_followup_reply_confirmation_required")
    if confirmed_sent and auto_verified:
        raise RecordError("hr_followup_reply_confirmation_conflict")
    if not confirmed_sent and not auto_verified:
        raise RecordError("hr_followup_reply_confirmation_required")
    if evidence is None:
        raise RecordError("hr_followup_reply_evidence_required")
    if not isinstance(evidence, VerifiedOutbound):
        raise RecordError("hr_followup_reply_evidence_mismatch")
    checked = _validate_sent_verification(
        verification, outbound_message_key=evidence.message_key,
        auto_verified=auto_verified,
    )
    now = ctx.now_local()
    conn = ctx.connection
    with _begin_hr_followup_write(conn):
        platform = _hr_operation_platform(ctx)
        row = _decision_for_update(
            conn, decision_id=decision_id, workflow_id=HR_WORKFLOW_ID,
            decision_type="hr_followup_reply",
            missing_reason="hr_followup_reply_decision_unavailable",
            subject_type="message",
        )
        payload = _decode_record_json(row["decision_value"])
        message_key = _validate_record_key(
            row["subject_key"], "hr_followup_reply_target_mismatch",
        )
        try:
            target = _hr_evidence(conn, message_key)
        except RecordError as error:
            raise RecordError("hr_followup_reply_target_mismatch") from error
        if (
            target["conversation_platform"] != platform
            or target["conversation_key"] != conversation_key
            or payload.get("conversation_key") != conversation_key
            or payload.get("message_key") != message_key
            or evidence.conversation_key != conversation_key
        ):
            raise RecordError("hr_followup_reply_target_mismatch")
        expected_sha256 = _valid_sha256_digest(payload.get("reply_sha256"))
        if expected_sha256 is None:
            raise RecordError("hr_followup_reply_sha256_unavailable")
        if row["action_result"] == "performed" and payload.get("state") == "sent":
            _validate_followup_outbound(evidence, message_key, payload)
            stored = conn.execute(
                "SELECT * FROM hr_messages WHERE message_key = ?", (evidence.message_key,),
            ).fetchone()
            if stored is None or not _same_followup_outbound(stored, evidence):
                raise RecordError("hr_followup_reply_evidence_mismatch")
            return False
        if row["action_result"] != "unknown" or payload.get("state") != "unknown":
            raise RecordError("hr_followup_reply_not_unknown")
        if not isinstance(evidence.content, str) or not evidence.content:
            raise RecordError("hr_followup_reply_evidence_mismatch")
        if hashlib.sha256(evidence.content.encode("utf-8")).hexdigest() != expected_sha256:
            raise RecordError("hr_followup_reply_evidence_mismatch")
        _validate_followup_outbound(evidence, message_key, payload)
        followup_id = payload.get("followup_id")
        if followup_id is not None:
            if type(followup_id) is not int:
                raise RecordError("hr_followup_reply_target_mismatch")
            followup = _hr_followup_for_update(conn, followup_id)
            if followup["subject_key"] != message_key:
                raise RecordError("hr_followup_reply_target_mismatch")
        _store_followup_reply_outbound(conn, evidence, message_key, payload, now)
        payload["outbound_message_key"] = evidence.message_key
        payload["resolution"] = "auto_verified_sent" if auto_verified else "confirmed_sent"
        payload["sent_verification"] = checked
        payload["sent_verification_source"] = (
            "auto_readonly" if auto_verified else "user_explicit"
        )
        transition = {
            "from": "unknown", "to": "sent", "at": now,
            "reason": "auto_verified_sent" if auto_verified else "user_confirmed_sent",
            "confirmed_sent": bool(confirmed_sent),
            "evidence_ref": checked["evidence_ref"],
            "observed_at": checked["observed_at"],
            "evidence": {
                "message_key": evidence.message_key,
                "content": evidence.content,
                "observed_at": evidence.observed_at,
            },
        }
        if auto_verified:
            transition["auto_verified_sent"] = True
            transition["verification_source"] = "auto_readonly"
        _append_decision_transition(payload, transition, state="sent")
        cursor = conn.execute(
            """UPDATE workflow_decisions SET decision_value = ?, action_taken = 1,
                 action_result = 'performed', action_at = ?, updated_at = ?
               WHERE id = ? AND action_result = 'unknown'""",
            (_record_json(payload), now, now, decision_id),
        )
        if cursor.rowcount != 1:
            raise RecordError("hr_followup_reply_update_conflict")
        _close_followups_after_reply(
            conn, evidence.conversation_key, evidence.observed_at,
            evidence.message_key, decision_id, now,
        )
        return True


def _store_followup_reply_outbound(
    conn: sqlite3.Connection,
    evidence: VerifiedOutbound,
    message_key: str,
    payload: dict[str, Any],
    now: str,
) -> None:
    """保存已核验人工文本出站并更新会话时间；同键一致则复用，不重复写消息。"""

    _validate_followup_outbound(evidence, message_key, payload)
    outbound = HRMessage(
        message_key=evidence.message_key,
        conversation_key=evidence.conversation_key,
        platform=evidence.platform,
        direction=evidence.direction,
        message_type=evidence.message_type,
        content=evidence.content,
        classification=evidence.classification,
        observed_at=evidence.observed_at,
    )
    stored = conn.execute(
        "SELECT * FROM hr_messages WHERE message_key = ?", (evidence.message_key,),
    ).fetchone()
    if stored is None:
        insert_model(conn, outbound)
    elif not _same_verified_outbound(stored, outbound):
        raise RecordError("hr_followup_reply_evidence_mismatch")
    conversation = conn.execute(
        """UPDATE hr_conversations SET updated_at = ?
           WHERE conversation_key = ? AND platform = ?""",
        (now, evidence.conversation_key, evidence.platform),
    )
    if conversation.rowcount != 1:
        raise RecordError("hr_followup_reply_target_mismatch")


def _validate_followup_outbound(evidence: VerifiedOutbound, message_key: str, payload: dict[str, Any]) -> None:
    """核对发送证据字段、目标会话和原样答复正文。"""

    try:
        _validate_record_key(evidence.message_key, "hr_followup_reply_evidence_mismatch")
        _validate_record_key(evidence.conversation_key, "hr_followup_reply_evidence_mismatch")
    except RecordError as error:
        raise RecordError("hr_followup_reply_evidence_mismatch") from error
    if (evidence.platform != "boss" or evidence.direction != "outbound" or evidence.message_type != "text"
            or evidence.classification != "new_outbound_verified" or not isinstance(evidence.content, str)
            or not evidence.content or not isinstance(evidence.observed_at, str) or not evidence.observed_at
            or evidence.conversation_key != payload.get("conversation_key")
            or payload.get("message_key") != message_key):
        raise RecordError("hr_followup_reply_evidence_mismatch")


def _same_followup_outbound(stored: sqlite3.Row, evidence: VerifiedOutbound) -> bool:
    """比较已有人工出站与重放证据的不可变字段。"""

    return all(stored[name] == getattr(evidence, name) for name in (
        "message_key", "conversation_key", "platform", "direction", "message_type",
        "content", "classification", "observed_at",
    ))


def _close_followups_after_reply(
    conn: sqlite3.Connection,
    conversation_key: str,
    replied_at: str,
    outbound_message_key: str,
    reply_decision_id: int,
    now: str,
    *,
    reconciled: bool = False,
) -> int:
    """按已核验出站前的最新入站逐条答复或 supersede 同会话待办，并返回关闭数。

    连续入站属于同一回复上下文：最新入站对应的待办记 answered，更早片段
    记 superseded；旧待办因此不会在成功回复后继续 pending。
    """

    latest = conn.execute(
        """SELECT message_key, observed_at FROM hr_messages WHERE conversation_key = ?
             AND direction = 'inbound' AND observed_at <= ? ORDER BY observed_at DESC, id DESC LIMIT 1""",
        (conversation_key, replied_at),
    ).fetchone()
    if latest is None:
        raise RecordError("hr_followup_reply_target_mismatch")
    closed = 0
    rows = conn.execute(
        """SELECT * FROM workflow_decisions WHERE workflow_id = ? AND decision_type = 'hr_followup'
             AND subject_type = 'message' AND action_result = 'pending'
             AND subject_key IN (SELECT message_key FROM hr_messages WHERE conversation_key = ?
                                  AND direction = 'inbound' AND observed_at <= ?) ORDER BY id""",
        (HR_WORKFLOW_ID, conversation_key, latest["observed_at"]),
    ).fetchall()
    for row in rows:
        unresolved = conn.execute(
            """SELECT 1 FROM workflow_decisions WHERE workflow_id = ?
                 AND decision_type = 'hr_followup_reply' AND subject_type = 'message'
                 AND subject_key = ? AND action_result IN ('pending', 'unknown') LIMIT 1""",
            (HR_WORKFLOW_ID, row["subject_key"]),
        ).fetchone()
        if unresolved is not None:
            continue
        terminal = "answered" if row["subject_key"] == latest["message_key"] else "superseded"
        audit = ({"reply_decision_id": reply_decision_id, "outbound_message_key": outbound_message_key}
                 if terminal == "answered" else {"reason": "newer_inbound_replied",
                                                  "reply_decision_id": reply_decision_id,
                                                  "outbound_message_key": outbound_message_key})
        if reconciled:
            audit = {"reason": "already_answered_reconciled" if terminal == "answered"
                     else "newer_inbound_replied",
                     "outbound_message_key": outbound_message_key}
        if _followup_transition(conn, row, result=terminal, now=now, audit=audit):
            closed += 1
    return closed


def latest_outbound_for_message(conn: sqlite3.Connection, message_key: str) -> dict[str, Any] | None:
    """返回目标入站之后最近一条已存出站消息，供已答对账定位出站证据。"""

    target = _hr_evidence(conn, _validate_record_key(message_key, "hr_message_key_invalid"))
    row = conn.execute(
        """SELECT message_key, conversation_key, observed_at FROM hr_messages
           WHERE conversation_key = ? AND direction = 'outbound' AND observed_at >= ?
           ORDER BY observed_at DESC, id DESC LIMIT 1""",
        (target["conversation_key"], target["observed_at"]),
    ).fetchone()
    return dict(row) if row is not None else None


def reconcile_pending_followups_after_outbound(
    ctx: RunContext,
    *,
    conversation_key: str,
    outbound_message_key: str,
    outbound_observed_at: str,
) -> int:
    """已答对账：按已存出站关闭该会话在出站前未结待办，并返回关闭数。"""

    conversation_key = _validate_record_key(conversation_key, "hr_followup_reply_evidence_mismatch")
    outbound_message_key = _validate_record_key(
        outbound_message_key, "hr_followup_reply_evidence_mismatch")
    if not isinstance(outbound_observed_at, str) or not outbound_observed_at:
        raise RecordError("hr_followup_reply_evidence_mismatch")
    conn = ctx.connection
    with _begin_hr_followup_write(conn):
        _hr_operation_platform(ctx)
        closed = _close_followups_after_reply(
            conn, conversation_key, outbound_observed_at, outbound_message_key, 0,
            ctx.now_local(), reconciled=True,
        )
        return closed


def conversation_already_answered(
    conn: sqlite3.Connection, ref: Any, *, conversation_key: str | None = None,
) -> bool:
    """库中会话已答复且预览等于最后消息时返回 True；续接可传已存会话键。"""

    try:
        conversation_key = conversation_key or boss_conversation_key(
            getattr(ref, "company", None), getattr(ref, "contact", None),
            getattr(ref, "message_id", None), job=getattr(ref, "job", None),
        )
    except Exception:  # noqa: BLE001 - 身份不完整时保守不跳过，按原流程打开核对
        return False
    preview = getattr(ref, "message_id", None)
    if not isinstance(preview, str) or not preview:
        return False
    row = conn.execute(
        """SELECT message_key, direction, content FROM hr_messages WHERE conversation_key = ?
           ORDER BY observed_at DESC, id DESC LIMIT 1""",
        (conversation_key,),
    ).fetchone()
    if row is None or not isinstance(row["content"], str):
        return False
    if hashlib.sha256(row["content"].encode("utf-8")).hexdigest() != preview:
        return False
    if row["direction"] == "outbound":
        return True
    if row["direction"] == "inbound":
        return hr_reply_state(conn, row["message_key"]) == "performed"
    return False


def conversation_last_message_answered(conn: sqlite3.Connection, conversation_key: str) -> bool:
    """判断会话最后一条消息是否已答复：最后是我方出站，或其入站已有完成回复。"""

    if not isinstance(conversation_key, str) or not conversation_key:
        return False
    row = conn.execute(
        """SELECT message_key, direction FROM hr_messages WHERE conversation_key = ?
           ORDER BY observed_at DESC, id DESC LIMIT 1""",
        (conversation_key,),
    ).fetchone()
    if row is None:
        return False
    if row["direction"] == "outbound":
        return True
    if row["direction"] == "inbound":
        return hr_reply_state(conn, row["message_key"]) == "performed"
    return False


_ATTACHMENT_CONTACT_REASONS = frozenset({
    "attachment_action_requires_todo", "contact_exchange_requires_todo",
})


def _matched_attachment_contact_parameters(parameters: Any) -> bool:
    """判断决定参数是否属于 matched 岗位纯附件/联系方式人工分支。"""

    if not isinstance(parameters, dict):
        return False
    reason_codes = parameters.get("human_reason_codes")
    return (
        parameters.get("role_fit") == "matched"
        and parameters.get("intent") == "needs_human"
        and parameters.get("response_mode") in {"human_review", "none"}
        and isinstance(reason_codes, list)
        and bool(reason_codes)
        and all(
            isinstance(code, str) and code in _ATTACHMENT_CONTACT_REASONS
            for code in reason_codes
        )
    )


def holding_recovery_reply_scope(reply_decision_id: int) -> str:
    """生成 holding 恢复新确认回复专用的图动作作用域键。"""

    if type(reply_decision_id) is not int or reply_decision_id <= 0:
        raise RecordError("graph_action_scope_invalid")
    return f"unread_reply:{reply_decision_id}"


def _attachment_holding_recovery_state(
    conn: sqlite3.Connection, message_key: str,
) -> dict[str, Any] | None:
    """只读计算 matched 纯附件/联系方式 holding 恢复依据与所需修复动作。

    识别三种可由显式目标恢复的状态：旧 holding 已发送且同入站仍有 pending
    纯原因待办；待办被已答对账误结案但尚无真实确认句；旧 holding 恢复写入的
    确认回复缺少该回复自己的发送图动作（旧租约复用造成的假已发送记录）。
    命中假记录时返回待失效回复与假出站键，供准备阶段原子修复。
    """

    try:
        message_key = _validate_record_key(message_key, "hr_message_key_invalid")
        evidence = _hr_evidence(conn, message_key)
    except RecordError:
        return None
    conversation_key = evidence["conversation_key"]
    if not isinstance(conversation_key, str) or not conversation_key:
        return None

    def decision_for_reply(reply_payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        """读取回复关联的 HR 决定，坏记录保守返回 None。"""

        decision_id = reply_payload.get("hr_decision_id")
        if type(decision_id) is not int or decision_id <= 0:
            return None
        row = conn.execute(
            """SELECT id, decision_value FROM workflow_decisions
               WHERE id = ? AND workflow_id = ? AND decision_type = 'hr_decision'
                 AND subject_type = 'message' AND subject_key = ?""",
            (decision_id, HR_WORKFLOW_ID, message_key),
        ).fetchone()
        if row is None:
            return None
        try:
            payload = _decode_record_json(row["decision_value"])
        except RecordError:
            return None
        parameters = payload.get("parameters")
        if not isinstance(parameters, dict):
            return None
        return int(row["id"]), payload

    reply_rows = conn.execute(
        """SELECT id, operation_id, action_result, decision_value FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = 'hr_reply'
             AND subject_type = 'message' AND subject_key = ?
           ORDER BY id""",
        (HR_WORKFLOW_ID, message_key),
    ).fetchall()
    base_candidates: list[tuple[int, dict[str, Any], int, dict[str, Any]]] = []
    confirmation_candidates: list[tuple[int, dict[str, Any], int, dict[str, Any]]] = []
    for row in reply_rows:
        try:
            payload = _decode_record_json(row["decision_value"])
        except RecordError:
            return None
        state = payload.get("state")
        action_result = row["action_result"]
        if action_result in {"pending", "unknown"} or state in {
            "inflight", "reserved", "unknown",
        }:
            # 未决回复只能走既有发送恢复/unknown 不重放路径，不另起确认回复。
            return None
        if action_result != "performed":
            continue
        if state != "sent":
            return None
        linked = decision_for_reply(payload)
        if linked is None:
            return None
        decision_id, decision_payload = linked
        parameters = decision_payload.get("parameters")
        if parameters.get("holding_recovery") is True:
            confirmation_candidates.append((int(row["id"]), payload, decision_id, parameters))
        elif _matched_attachment_contact_parameters(parameters):
            base_candidates.append((int(row["id"]), payload, decision_id, parameters))
        else:
            # 同入站出现其它已核验回复时不放宽防重复边界。
            return None
    if len(base_candidates) != 1:
        return None
    base_reply_id, base_reply_payload, base_decision_id, base_parameters = base_candidates[0]

    graph_rows = conn.execute(
        """SELECT id, decision_value, action_result FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = 'graph_action'
             AND subject_type = 'message' AND subject_key = ?
           ORDER BY id DESC""",
        (HR_WORKFLOW_ID, message_key),
    ).fetchall()
    reply_send_actions: list[
        tuple[int, str | None, str | None, str | None, str | None]
    ] = []
    for row in graph_rows:
        try:
            value = _decode_record_json(row["decision_value"])
        except RecordError:
            continue
        action_type = value.get("action_type")
        if action_type not in {"unread_reply_input", "unread_reply_send"}:
            continue
        state = value.get("state")
        if value.get("inflight") or row["action_result"] in {"pending", "unknown"} or state in {
            "reserved", "unknown",
        }:
            return None
        scope = value.get("scope")
        reply_send_actions.append((
            int(row["id"]),
            action_type if isinstance(action_type, str) else None,
            state if isinstance(state, str) else None,
            scope if isinstance(scope, str) and scope else None,
            row["action_result"],
        ))

    invalid_confirmation = None
    if len(confirmation_candidates) > 1:
        return None
    if confirmation_candidates:
        conf_reply_id, conf_payload, conf_decision_id, conf_parameters = confirmation_candidates[0]
        recovery_base = conf_parameters.get("holding_recovery_reply_decision_id")
        if recovery_base is not None and recovery_base != base_reply_id:
            return None
        expected_scope = holding_recovery_reply_scope(conf_reply_id)
        has_own_send = any(
            action_id > conf_reply_id
            and action_type == "unread_reply_send"
            and state == "performed"
            and action_result == "performed"
            and scope == expected_scope
            for action_id, action_type, state, scope, action_result in reply_send_actions
        )
        if not has_own_send:
            invalid_confirmation = (
                conf_reply_id, conf_payload, conf_decision_id, conf_parameters,
            )

    followup_rows = conn.execute(
        """SELECT id, action_result, decision_value FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = 'hr_followup'
             AND subject_type = 'message' AND subject_key = ?
           ORDER BY id""",
        (HR_WORKFLOW_ID, message_key),
    ).fetchall()
    base_outbound_key = base_reply_payload.get("outbound_message_key")
    fake_outbound_key = (
        invalid_confirmation[1].get("outbound_message_key")
        if invalid_confirmation is not None else None
    )
    followup_ids: list[int] = []
    reopen_ids: list[int] = []
    for row in followup_rows:
        try:
            payload = _decode_record_json(row["decision_value"])
        except RecordError:
            return None
        state = row["action_result"]
        if state in {"dismissed", "superseded"}:
            continue
        reasons = payload.get("reason_codes")
        if (
            payload.get("unknown_action_type") is not None
            or not isinstance(reasons, list)
            or not reasons
            or any(
                not isinstance(code, str) or code not in _ATTACHMENT_CONTACT_REASONS
                for code in reasons
            )
        ):
            return None
        if state == "pending":
            followup_ids.append(int(row["id"]))
            continue
        if state != "answered":
            return None
        transitions = payload.get("transitions")
        last = (
            transitions[-1]
            if isinstance(transitions, list) and transitions
            and isinstance(transitions[-1], dict)
            else {}
        )
        misclosed_by_fake = (
            invalid_confirmation is not None
            and isinstance(fake_outbound_key, str) and bool(fake_outbound_key)
            and last.get("to") == "answered"
            and last.get("outbound_message_key") == fake_outbound_key
            and last.get("reason") == "already_answered_reconciled"
        )
        misclosed_by_reconcile = (
            invalid_confirmation is None
            and isinstance(base_outbound_key, str) and bool(base_outbound_key)
            and last.get("to") == "answered"
            and last.get("reason") == "already_answered_reconciled"
            and "reply_decision_id" not in last
            and last.get("outbound_message_key") == base_outbound_key
        )
        if misclosed_by_fake or misclosed_by_reconcile:
            followup_ids.append(int(row["id"]))
            reopen_ids.append(int(row["id"]))
            continue
        # 已由真实回复或人工处理结案的待办不属于可自动恢复范围。
        return None
    if not followup_ids:
        return None

    unresolved = conn.execute(
        """SELECT 1 FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = 'hr_followup_reply'
             AND subject_type = 'message' AND action_result IN ('pending', 'unknown')
             AND subject_key IN (
                 SELECT message_key FROM hr_messages WHERE conversation_key = ?
             ) LIMIT 1""",
        (HR_WORKFLOW_ID, conversation_key),
    ).fetchone()
    if unresolved is not None:
        return None
    descriptor: dict[str, Any] = {
        "message_key": message_key,
        "conversation_key": conversation_key,
        "followup_ids": tuple(followup_ids),
        "reopen_followup_ids": tuple(reopen_ids),
        "previous_decision_id": base_decision_id,
        "reply_decision_id": base_reply_id,
        "parameters": dict(base_parameters),
        "state": (
            "unverified_confirmation" if invalid_confirmation is not None
            else "misclosed_followup" if reopen_ids else "pending_followup"
        ),
        "invalid_confirmation_reply_id": (
            invalid_confirmation[0] if invalid_confirmation is not None else None
        ),
        "invalid_outbound_message_key": (
            fake_outbound_key if invalid_confirmation is not None else None
        ),
    }
    return descriptor


def pending_attachment_holding_recovery(
    conn: sqlite3.Connection, message_key: str,
) -> dict[str, Any] | None:
    """只读判定已发送 holding 的 matched 纯附件/联系方式会话是否可安全恢复。

    返回恢复依据：唯一旧 holding 已 ``performed/sent`` 且绑定决定为 matched
    纯附件/联系方式人工分支，同入站存在纯原因 pending 待办，或待办仅被旧
    holding 出站对账/假确认记录误结案为 answered（可由准备阶段重新打开），
    且会话无未决 ``hr_followup_reply``。若恢复流程曾写入缺少自身发送图动作的
    假确认回复，描述符同时返回待失效回复/假出站键；正常已真实发送确认句或
    已由其它回复处理的会话返回 None。
    """

    return _attachment_holding_recovery_state(conn, message_key)


def prepare_attachment_holding_recovery(
    ctx: RunContext, message_key: str,
) -> dict[str, Any] | None:
    """在显式目标恢复发送前，原子修复假确认记录并重开被误结案的纯原因待办。

    仅对只读恢复判定确认的假确认回复（``performed/sent`` 但缺少该回复自己的
    ``unread_reply_send`` performed 图动作）生效：同一事务把该 ``hr_reply``
    从 sent 收敛为 ``not_performed``/``unverified_send_invalidated``，删除仅
    与之精确匹配的虚假 ``new_outbound_verified`` 出站行，并把其误结案的
    待办恢复为 pending；对已答对账误结案的旧 holding 待办同样恢复 pending。
    全部操作幂等，完成后重新返回只读恢复依据；未决发送/普通会话返回 None
    且零写库。
    """

    message_key = _validate_record_key(message_key, "hr_message_key_invalid")
    conn = ctx.connection
    with _begin_hr_followup_write(conn):
        _hr_operation_platform(ctx)
        state = _attachment_holding_recovery_state(conn, message_key)
        if state is None:
            return None
        now = ctx.now_local()
        fake_reply_id = state.get("invalid_confirmation_reply_id")
        if fake_reply_id is not None:
            row = conn.execute(
                """SELECT * FROM workflow_decisions
                   WHERE id = ? AND workflow_id = ? AND decision_type = 'hr_reply'
                     AND subject_type = 'message' AND subject_key = ?""",
                (fake_reply_id, HR_WORKFLOW_ID, message_key),
            ).fetchone()
            if row is None:
                raise RecordError("holding_recovery_reply_unavailable")
            payload = _decode_record_json(row["decision_value"])
            if not (
                row["action_result"] == "not_performed"
                and payload.get("state") == "not_performed"
                and payload.get("resolution") == "unverified_send_invalidated"
            ):
                if row["action_result"] != "performed" or payload.get("state") != "sent":
                    raise RecordError("holding_recovery_reply_conflict")
                outbound_key = payload.get("outbound_message_key")
                reply_text = payload.get("reply_text")
                if not isinstance(reply_text, str) or not reply_text:
                    raise RecordError("holding_recovery_reply_conflict")
                invalidated_outbound = None
                if isinstance(outbound_key, str) and outbound_key:
                    stored = conn.execute(
                        "SELECT * FROM hr_messages WHERE message_key = ?",
                        (outbound_key,),
                    ).fetchone()
                    if stored is not None:
                        if not (
                            stored["conversation_key"] == state["conversation_key"]
                            and stored["direction"] == "outbound"
                            and stored["message_type"] == "text"
                            and stored["classification"] == "new_outbound_verified"
                            and stored["content"] == reply_text
                        ):
                            raise RecordError("holding_recovery_outbound_conflict")
                        other = conn.execute(
                            """SELECT decision_value FROM workflow_decisions
                               WHERE workflow_id = ? AND decision_type = 'hr_reply'
                                 AND subject_type = 'message' AND id <> ?
                                 AND action_result = 'performed'""",
                            (HR_WORKFLOW_ID, fake_reply_id),
                        ).fetchall()
                        for other_row in other:
                            other_payload = _decode_record_json(other_row["decision_value"])
                            if other_payload.get("outbound_message_key") == outbound_key:
                                raise RecordError("holding_recovery_outbound_conflict")
                        invalidated_outbound = {
                            "message_key": outbound_key,
                            "content_sha256": hashlib.sha256(
                                reply_text.encode("utf-8")).hexdigest(),
                            "observed_at": stored["observed_at"],
                            "classification": stored["classification"],
                        }
                        cursor = conn.execute(
                            """DELETE FROM hr_messages WHERE message_key = ?
                               AND conversation_key = ? AND direction = 'outbound'
                               AND message_type = 'text'
                               AND classification = 'new_outbound_verified'""",
                            (outbound_key, state["conversation_key"]),
                        )
                        if cursor.rowcount != 1:
                            raise RecordError("holding_recovery_outbound_conflict")
                transitions = payload.get("transitions")
                if transitions is None:
                    transitions = []
                    payload["transitions"] = transitions
                if not isinstance(transitions, list):
                    raise RecordError("holding_recovery_reply_conflict")
                payload["invalidated_from_state"] = "sent"
                payload["state"] = "not_performed"
                payload["resolution"] = "unverified_send_invalidated"
                payload["invalidated_at"] = now
                payload["invalidated_by_operation_id"] = ctx.operation_id
                payload["invalidated_reason"] = (
                    "holding_recovery_confirmation_without_own_send_action"
                )
                if invalidated_outbound is not None:
                    payload["invalidated_outbound"] = invalidated_outbound
                payload.pop("outbound_message_key", None)
                transitions.append({
                    "from": "sent", "to": "not_performed", "at": now,
                    "reason": "unverified_send_invalidated", "observed": True,
                })
                cursor = conn.execute(
                    """UPDATE workflow_decisions SET decision_value = ?,
                         action_taken = 0, action_result = 'not_performed',
                         action_at = ?, updated_at = ?
                       WHERE id = ? AND action_result = 'performed'""",
                    (_record_json(payload), now, now, fake_reply_id),
                )
                if cursor.rowcount != 1:
                    raise RecordError("holding_recovery_reply_conflict")
        for followup_id in state.get("reopen_followup_ids") or ():
            row = _hr_followup_for_update(conn, followup_id)
            if row["subject_key"] != message_key or row["action_result"] != "answered":
                raise RecordError("holding_recovery_followup_conflict")
            payload = _decode_record_json(row["decision_value"])
            if payload.get("state") != "answered":
                raise RecordError("holding_recovery_followup_conflict")
            transitions = payload.setdefault("transitions", [])
            if not isinstance(transitions, list):
                raise RecordError("holding_recovery_followup_conflict")
            payload["state"] = "pending"
            payload["reopened_from"] = "answered"
            payload["reopened_at"] = now
            audit = {
                "from": "answered", "to": "pending", "at": now,
                "reason": (
                    "holding_recovery_invalidated_confirmation"
                    if fake_reply_id is not None
                    else "holding_recovery_reopened_misclosed_followup"
                ),
            }
            if fake_reply_id is not None:
                audit["invalidated_reply_decision_id"] = int(fake_reply_id)
            transitions.append(audit)
            cursor = conn.execute(
                """UPDATE workflow_decisions SET decision_value = ?,
                     action_taken = 0, action_result = 'pending',
                     action_at = NULL, updated_at = ?
                   WHERE id = ? AND action_result = 'answered'""",
                (_record_json(payload), now, followup_id),
            )
            if cursor.rowcount != 1:
                raise RecordError("holding_recovery_followup_conflict")
        updated = _attachment_holding_recovery_state(conn, message_key)
        if updated is None:
            raise RecordError("holding_recovery_state_conflict")
        return updated


def pending_hr_followup_count(conn: sqlite3.Connection) -> int:
    """统计仍处于 pending 的 HR 人工待办，不读取或返回待办正文。"""

    return int(conn.execute(
        """SELECT COUNT(*) FROM workflow_decisions AS wd JOIN operation_records AS op
             ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.workflow_id = ? AND wd.decision_type = 'hr_followup'
             AND wd.subject_type = 'message' AND wd.action_result = 'pending'""",
        (HR_WORKFLOW_ID, HR_WORKFLOW_ID),
    ).fetchone()[0])


def _validate_verified_outbound(
    message: HRMessage, evidence: sqlite3.Row, reply_text: str,
) -> None:
    """确保调用方交付的是同一会话、精确回复正文的已核验新增文本。"""

    _validate_record_key(message.message_key, "hr_outbound_message_key_invalid")
    if (message.conversation_key != evidence["conversation_key"]
            or message.platform != evidence["conversation_platform"]
            or message.direction != "outbound" or message.message_type != "text"
            or message.content != reply_text or message.classification != "new_outbound_verified"
            or not message.observed_at):
        raise RecordError("hr_outbound_evidence_mismatch")


def _same_verified_outbound(stored: sqlite3.Row, message: HRMessage) -> bool:
    """比较出站证据不可变业务字段，忽略数据库生成的时间戳列。"""

    return all(stored[name] == getattr(message, name) for name in (
        "message_key", "conversation_key", "platform", "direction", "message_type",
        "content", "classification", "reason_code", "observed_at",
    ))
