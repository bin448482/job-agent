"""持久化未读 HR 回复决定、预留、结果核销与 unknown 收敛。"""

from __future__ import annotations

import hashlib
import json

from database.models import HRMessage, WorkflowDecision
from database.queries import insert_model, transaction
from ..context import RunContext
from ..decision import WorkflowDecision as HRWorkflowDecision

from .common import (
    HR_WORKFLOW_ID,
    RecordError,
    _HR_RECORD_VERSION,
    _decision_for_update,
    _decode_record_json,
    _record_json,
    _validate_record_key,
)
from .operations import _hr_evidence, _hr_operation_platform
from .followups import (
    _same_verified_outbound,
    _validate_verified_outbound,
    pending_attachment_holding_recovery,
)


def save_hr_decision(
    ctx: RunContext,
    message_key: str,
    decision: HRWorkflowDecision,
    reply_text: str | None,
) -> int:
    """保存或复用已确认的 HR 意图/回复决定，不登记任何外部动作成功。"""

    message_key = _validate_record_key(message_key, "hr_message_key_invalid")
    if not isinstance(decision, HRWorkflowDecision):
        raise RecordError("hr_decision_type_invalid")
    if reply_text is not None and (not isinstance(reply_text, str) or not reply_text):
        raise RecordError("hr_reply_text_invalid")
    payload = {
        "version": _HR_RECORD_VERSION,
        "state": "recorded",
        "decision_id": decision.decision_id,
        "intent": decision.action,
        "authorized": decision.authorized,
        "parameters": dict(decision.parameters),
        "reason": decision.reason,
        "reply_text": reply_text,
    }
    encoded = _record_json(payload)
    semantic_payload = json.loads(encoded)
    semantic = {key: semantic_payload[key] for key in (
        "intent", "authorized", "parameters", "reason", "reply_text",
    )}
    now = ctx.now_local()
    with transaction(ctx.connection):
        platform = _hr_operation_platform(ctx)
        evidence = _hr_evidence(ctx.connection, message_key)
        if evidence["conversation_platform"] != platform:
            raise RecordError("hr_evidence_platform_mismatch")
        prior = ctx.connection.execute(
            """SELECT wd.id, wd.decision_value, wd.action_result, wd.action_taken
               FROM workflow_decisions AS wd
               JOIN operation_records AS op ON op.operation_id = wd.operation_id
               WHERE op.workflow_id = ? AND wd.workflow_id = ? AND wd.decision_type = 'hr_decision'
                 AND wd.subject_type = 'message' AND wd.subject_key = ?
               ORDER BY wd.id DESC""",
            (HR_WORKFLOW_ID, HR_WORKFLOW_ID, message_key),
        ).fetchall()
        for row in prior:
            previous = _decode_record_json(row["decision_value"])
            previous_semantic = {key: previous.get(key) for key in semantic}
            if (previous.get("state") == "recorded" and previous_semantic == semantic
                    and row["action_result"] == "not_performed" and not row["action_taken"]):
                return int(row["id"])
        record = WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=HR_WORKFLOW_ID,
            decision_type="hr_decision",
            subject_type="message",
            subject_key=message_key,
            decision_value=encoded,
            authorized=decision.authorized,
            authorization_source=ctx.authorization_source("replies", decision.authorized),
            authorization_note="user_confirmed_hr_intent_and_reply" if decision.authorized else "hr_decision_not_authorized",
            action_taken=False,
            action_result="not_performed",
            created_at=now,
            updated_at=now,
        )
        return int(insert_model(ctx.connection, record))


def reserve_hr_reply(
    ctx: RunContext,
    message_key: str,
    hr_decision_id: int,
    *,
    allow_holding_recovery: bool = False,
) -> tuple[int, bool]:
    """绑定消息键并预留发送意图；inflight/unknown/sent 绝不新建可执行重放。

    ``allow_holding_recovery`` 仅由显式目标恢复路径在新决定带 ``holding_recovery``
    审计标记时传入：允许在唯一既有已发送 holding 回复之后为同一入站追加一次固定
    确认句预留；其它已发送回复仍按原合同拒绝，重复恢复后的再次预留同样拒绝。
    """

    message_key = _validate_record_key(message_key, "hr_message_key_invalid")
    now = ctx.now_local()
    with transaction(ctx.connection):
        platform = _hr_operation_platform(ctx)
        evidence = _hr_evidence(ctx.connection, message_key)
        if evidence["conversation_platform"] != platform:
            raise RecordError("hr_evidence_platform_mismatch")
        decision_row = ctx.connection.execute(
            """SELECT * FROM workflow_decisions WHERE id = ? AND workflow_id = ?
                 AND decision_type = 'hr_decision' AND subject_type = 'message' AND subject_key = ?""",
            (hr_decision_id, HR_WORKFLOW_ID, message_key),
        ).fetchone()
        if decision_row is None:
            raise RecordError("hr_decision_message_mismatch")
        decision_payload = _decode_record_json(decision_row["decision_value"])
        if (decision_payload.get("state") != "recorded" or decision_payload.get("authorized") is not True
                or not decision_row["authorized"] or decision_row["action_taken"]
                or decision_row["action_result"] != "not_performed"
                or not isinstance(decision_payload.get("reply_text"), str)
                or not decision_payload["reply_text"]):
            raise RecordError("hr_reply_not_authorized")
        snippet_hash = hashlib.sha256(evidence["content"].encode("utf-8")).hexdigest()
        decision_parameters = decision_payload.get("parameters")
        holding_recovery = (
            allow_holding_recovery
            and isinstance(decision_parameters, dict)
            and decision_parameters.get("holding_recovery") is True
        )
        recovery = (
            pending_attachment_holding_recovery(ctx.connection, message_key)
            if holding_recovery else None
        )
        same_snippet = ctx.connection.execute(
            """SELECT wd.*, op.workflow_id AS operation_workflow_id FROM workflow_decisions AS wd
               JOIN operation_records AS op ON op.operation_id = wd.operation_id
               WHERE op.workflow_id = ? AND wd.workflow_id = ? AND wd.decision_type = 'hr_reply'
                 AND wd.subject_type = 'message'""",
            (HR_WORKFLOW_ID, HR_WORKFLOW_ID),
        ).fetchall()
        allowed_holding = 0
        for prior in same_snippet:
            prior_payload = _decode_record_json(prior["decision_value"])
            if prior_payload.get("snippet_sha256") != snippet_hash:
                continue
            if (prior["operation_id"] == ctx.operation_id and prior["action_result"] == "pending"
                    and prior_payload.get("state") == "inflight"
                    and prior["authorized"] and not prior["action_taken"]
                    and prior["subject_key"] == message_key
                    and prior_payload.get("hr_decision_id") == hr_decision_id):
                return int(prior["id"]), False
            if prior["subject_key"] != message_key:
                continue
            if (
                holding_recovery and recovery is not None
                and prior["action_result"] == "performed"
                and prior_payload.get("state") == "sent"
                and int(prior["id"]) == recovery["reply_decision_id"]
            ):
                allowed_holding += 1
                continue
            if prior_payload.get("state") in {"inflight", "unknown", "sent"}:
                raise RecordError("hr_reply_snippet_unresolved")
            if prior["action_result"] in {"pending", "unknown", "performed"}:
                raise RecordError("hr_reply_record_state_conflict")
        if holding_recovery and allowed_holding != 1:
            raise RecordError("hr_reply_snippet_unresolved")
        payload = {
            "version": _HR_RECORD_VERSION,
            "state": "inflight",
            "hr_decision_id": hr_decision_id,
            "snippet_sha256": snippet_hash,
            "reply_text": decision_payload["reply_text"],
        }
        record = WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=HR_WORKFLOW_ID,
            decision_type="hr_reply",
            subject_type="message",
            subject_key=message_key,
            decision_value=_record_json(payload),
            authorized=True,
            authorization_source=ctx.authorization_source("replies", True),
            authorization_note="user_confirmed_hr_reply_reserved",
            action_taken=False,
            action_result="pending",
            created_at=now,
            updated_at=now,
        )
        return int(insert_model(ctx.connection, record)), True


def record_hr_reply_result(
    ctx: RunContext,
    decision_id: int,
    result: str,
    *,
    outbound_message: HRMessage | None = None,
) -> bool:
    """核记 sent/unknown/not_performed；sent 与唯一核验证据在同一事务提交。"""

    if result not in {"sent", "unknown", "not_performed"}:
        raise RecordError("hr_reply_result_invalid")
    if outbound_message is not None and not isinstance(outbound_message, HRMessage):
        raise RecordError("hr_reply_outbound_evidence_invalid")
    if (result == "sent") != (outbound_message is not None):
        raise RecordError("hr_reply_outbound_evidence_required")
    now = ctx.now_local()
    with transaction(ctx.connection):
        platform = _hr_operation_platform(ctx)
        row = _decision_for_update(
            ctx.connection, decision_id=decision_id, operation_id=ctx.operation_id,
            workflow_id=HR_WORKFLOW_ID, decision_type="hr_reply",
            missing_reason="hr_reply_update_target_invalid", subject_type="message",
        )
        evidence = _hr_evidence(ctx.connection, row["subject_key"])
        if evidence["conversation_platform"] != platform:
            raise RecordError("hr_evidence_platform_mismatch")
        payload = _decode_record_json(row["decision_value"])
        db_result = {"sent": "performed", "unknown": "unknown", "not_performed": "not_performed"}[result]
        expected_action_taken = int(result != "not_performed")
        if row["action_result"] != "pending" or payload.get("state") != "inflight":
            if (payload.get("state") != result or row["action_result"] != db_result
                    or row["action_taken"] != expected_action_taken):
                raise RecordError("hr_reply_state_conflict")
            if result == "sent":
                assert outbound_message is not None
                if payload.get("outbound_message_key") != outbound_message.message_key:
                    raise RecordError("hr_reply_sent_evidence_conflict")
                _validate_verified_outbound(outbound_message, evidence, payload["reply_text"])
                stored = ctx.connection.execute(
                    "SELECT * FROM hr_messages WHERE message_key = ?", (outbound_message.message_key,)
                ).fetchone()
                if stored is None or not _same_verified_outbound(stored, outbound_message):
                    raise RecordError("hr_reply_sent_message_missing")
            return False
        if not row["authorized"] or row["action_taken"]:
            raise RecordError("hr_reply_state_conflict")
        if result == "sent":
            assert outbound_message is not None
            _validate_verified_outbound(outbound_message, evidence, payload["reply_text"])
            stored = ctx.connection.execute(
                "SELECT * FROM hr_messages WHERE message_key = ?", (outbound_message.message_key,)
            ).fetchone()
            if stored is None:
                insert_model(ctx.connection, outbound_message)
            elif not _same_verified_outbound(stored, outbound_message):
                raise RecordError("hr_reply_outbound_message_key_conflict")
            conversation = ctx.connection.execute(
                """UPDATE hr_conversations SET updated_at = ?
                   WHERE conversation_key = ? AND platform = ?""",
                (now, evidence["conversation_key"], platform),
            )
            if conversation.rowcount != 1:
                raise RecordError("hr_reply_conversation_update_failed")
            payload["state"] = "sent"
            payload["outbound_message_key"] = outbound_message.message_key
        else:
            payload["state"] = result
        cursor = ctx.connection.execute(
            """UPDATE workflow_decisions SET decision_value = ?, action_taken = ?, action_result = ?,
                 action_at = ?, updated_at = ? WHERE id = ? AND operation_id = ?
                 AND decision_type = 'hr_reply' AND subject_type = 'message' AND action_result = 'pending'""",
            (_record_json(payload), expected_action_taken, db_result, now, now,
             decision_id, ctx.operation_id),
        )
        if cursor.rowcount != 1:
            raise RecordError("hr_reply_update_conflict")
        return True


def reconcile_hr_reply_unknown(
    ctx: RunContext,
    decision_id: int,
    outbound_message: HRMessage,
) -> bool:
    """凭只读核对证据把已落库 unknown 的回复收敛为 sent，消息只入库一次。"""

    if not isinstance(outbound_message, HRMessage):
        raise RecordError("hr_reply_outbound_evidence_invalid")
    now = ctx.now_local()
    with transaction(ctx.connection):
        platform = _hr_operation_platform(ctx)
        row = ctx.connection.execute(
            """SELECT * FROM workflow_decisions WHERE id = ? AND operation_id = ?
                 AND workflow_id = ? AND decision_type = 'hr_reply'
                 AND subject_type = 'message'""",
            (decision_id, ctx.operation_id, HR_WORKFLOW_ID),
        ).fetchone()
        if row is None:
            raise RecordError("hr_reply_update_target_invalid")
        evidence = _hr_evidence(ctx.connection, row["subject_key"])
        if evidence["conversation_platform"] != platform:
            raise RecordError("hr_evidence_platform_mismatch")
        payload = _decode_record_json(row["decision_value"])
        if row["action_result"] == "performed" and payload.get("state") == "sent":
            if payload.get("outbound_message_key") != outbound_message.message_key:
                raise RecordError("hr_reply_sent_evidence_conflict")
            _validate_verified_outbound(outbound_message, evidence, payload["reply_text"])
            return False
        if row["action_result"] != "unknown" or payload.get("state") != "unknown":
            raise RecordError("hr_reply_state_conflict")
        _validate_verified_outbound(outbound_message, evidence, payload["reply_text"])
        stored = ctx.connection.execute(
            "SELECT * FROM hr_messages WHERE message_key = ?",
            (outbound_message.message_key,),
        ).fetchone()
        if stored is None:
            insert_model(ctx.connection, outbound_message)
        elif not _same_verified_outbound(stored, outbound_message):
            raise RecordError("hr_reply_outbound_message_key_conflict")
        conversation = ctx.connection.execute(
            """UPDATE hr_conversations SET updated_at = ?
               WHERE conversation_key = ? AND platform = ?""",
            (now, evidence["conversation_key"], platform),
        )
        if conversation.rowcount != 1:
            raise RecordError("hr_reply_conversation_update_failed")
        payload["state"] = "sent"
        payload["outbound_message_key"] = outbound_message.message_key
        payload["reconciled_from"] = "unknown"
        cursor = ctx.connection.execute(
            """UPDATE workflow_decisions SET decision_value = ?, action_taken = 1,
                 action_result = 'performed', action_at = ?, updated_at = ?
               WHERE id = ? AND operation_id = ? AND decision_type = 'hr_reply'
                 AND subject_type = 'message' AND action_result = 'unknown'""",
            (_record_json(payload), now, now, decision_id, ctx.operation_id),
        )
        if cursor.rowcount != 1:
            raise RecordError("hr_reply_update_conflict")
        return True
