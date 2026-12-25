"""持久化消息清理派发预留/结果与明确拒绝后的手机端删除审计决定。"""

from __future__ import annotations

import os
import sqlite3

from dataclasses import dataclass
from typing import Any
from database.models import WorkflowDecision
from database.queries import insert_model, transaction
from ..context import RunContext

from .common import (
    HR_WORKFLOW_ID,
    RecordError,
    _HR_RECORD_VERSION,
    _append_decision_transition,
    _begin_immediate,
    _decision_for_update,
    _decode_record_json,
    _inject_device_evidence,
    _record_json,
    _validate_record_key,
)
from .operations import _hr_operation_platform


REJECTED_DELETE_DECISION = "rejected_delete"


# 明确拒绝后的手机端删除只允许这五个稳定审计终态；其它取值一律视为调用错误。
_REJECTED_DELETE_RESULTS = frozenset({
    "performed", "not_performed", "unknown",
    "not_authorized", "skipped_identity_unresolved",
})


def save_rejected_delete(
    ctx: RunContext,
    *,
    conversation_key: str,
    result: str,
    authorized: bool,
    attempt: int = 1,
    device_operation_id: str | None = None,
    evidence_ref: str | None = None,
    reason: str | None = None,
) -> int:
    """记录一次明确拒绝后的手机端会话删除审计决定；不删除任何本地记录。

    每次尝试恰写一行 ``rejected_delete`` 决定，``result`` 限定五个稳定终态，
    ``authorized`` 反映本次是否带有独立删除授权。``device_operation_id`` 与
    ``evidence_ref`` 仅在调用方实际取得时写入，缺省时不写该键，也从不写 null。
    写入失败即抛 ``RecordError``，调用方必须停止后续删除派发。
    """

    conversation_key = _validate_record_key(
        conversation_key, "rejected_delete_subject_invalid"
    )
    if result not in _REJECTED_DELETE_RESULTS:
        raise RecordError("rejected_delete_result_invalid")
    if type(authorized) is not bool:
        raise RecordError("rejected_delete_authorization_invalid")
    if type(attempt) is not int or attempt <= 0:
        raise RecordError("rejected_delete_attempt_invalid")
    if device_operation_id is not None and not isinstance(device_operation_id, str):
        raise RecordError("rejected_delete_device_operation_invalid")
    if evidence_ref is not None and not isinstance(evidence_ref, str):
        raise RecordError("rejected_delete_evidence_invalid")
    if reason is not None and not isinstance(reason, str):
        raise RecordError("rejected_delete_reason_invalid")
    value: dict[str, Any] = {
        "version": _HR_RECORD_VERSION,
        "state": result,
        "attempt": attempt,
        "authorized": authorized,
    }
    if device_operation_id is not None:
        value["device_operation_id"] = device_operation_id
    if evidence_ref is not None:
        value["evidence_ref"] = evidence_ref
    if reason is not None:
        value["reason"] = reason
    now = ctx.now_local()
    try:
        with transaction(ctx.connection):
            _hr_operation_platform(ctx)
            return int(insert_model(ctx.connection, WorkflowDecision(
                operation_id=ctx.operation_id,
                workflow_id=HR_WORKFLOW_ID,
                decision_type=REJECTED_DELETE_DECISION,
                subject_type="conversation",
                subject_key=conversation_key,
                decision_value=_record_json(value),
                authorized=authorized,
                authorization_source=ctx.authorization_source("delete_rejected", authorized),
                authorization_note=(
                    "rejected_delete_authorized" if authorized
                    else "rejected_delete_not_authorized"
                ),
                action_taken=int(result == "performed"),
                action_result=result,
                created_at=now,
                updated_at=now,
            )))
    except sqlite3.Error as error:
        raise RecordError("rejected_delete_record_failed") from error


MESSAGE_CLEANUP_WORKFLOW_ID = "message_cleanup"


_MESSAGE_CLEANUP_DECISION = "message_cleanup"


_MESSAGE_CLEANUP_RESULTS = frozenset({"performed", "unknown", "not_performed"})


# 本次运行出现 pending（reserved）或 unknown 时停止后续预留：清理一次只派发一条，
# 前一条未落可核验结果前不得派发下一条；下次显式运行重新评估才会再派发。
_MESSAGE_CLEANUP_BLOCKING = frozenset({"reserved", "unknown"})


@dataclass(frozen=True)
class MessageCleanupLease:
    """描述一次清理派发预留的持久键、唯一执行权和可观察状态。"""

    decision_id: int
    authority: bool
    state: str
    reason: str | None = None
    subject_key: str | None = None


def _message_cleanup_state(action_result: str | None, decision_value: str | None) -> str:
    """把清理预留记录映射为可观察状态；未知格式按 unknown 保守处理。"""

    if action_result in _MESSAGE_CLEANUP_RESULTS:
        return action_result
    if action_result == "pending":
        return "reserved"
    try:
        payload = _decode_record_json(decision_value)
    except RecordError:
        return "unknown"
    state = payload.get("state")
    return state if state in ({"reserved"} | _MESSAGE_CLEANUP_RESULTS) else "unknown"


def reserve_message_cleanup(
    ctx: RunContext,
    *,
    subject_key: str,
    scan: dict[str, Any] | None = None,
) -> MessageCleanupLease:
    """按本次 operation 与会话指纹原子预留一次清理派发，返回唯一执行权。

    去重范围刻意限定在 ``ctx.operation_id`` 内：同一会话在消息列表以后可能因
    新消息重新出现，跨运行的 ``graph_action`` 永久去重不适合清理。同次运行内
    同一会话最多派发一次；一旦本次运行已有 ``reserved``（前次 pending 未落结果）
    或 ``unknown``，就停止派发下一条。事务用 ``BEGIN IMMEDIATE`` 串行化，使
    独立连接的并发派发只有一方取得执行权。下次显式运行以新 operation 重新读取
    手机现状再评估，因此不会被历史决定直接授权删除。
    """

    subject_key = _validate_record_key(subject_key, "message_cleanup_subject_invalid")
    if scan is not None and not isinstance(scan, dict):
        raise RecordError("message_cleanup_scan_invalid")
    now = ctx.now_local()
    _begin_immediate(ctx.connection)
    try:
        rows = ctx.connection.execute(
            """SELECT id, subject_key, action_result, decision_value
               FROM workflow_decisions
               WHERE operation_id = ? AND workflow_id = ? AND decision_type = ?
                 AND subject_type = 'conversation'
               ORDER BY id""",
            (ctx.operation_id, MESSAGE_CLEANUP_WORKFLOW_ID, _MESSAGE_CLEANUP_DECISION),
        ).fetchall()
        for row in rows:
            if row["subject_key"] != subject_key:
                continue
            ctx.connection.commit()
            return MessageCleanupLease(
                decision_id=int(row["id"]),
                authority=False,
                state=_message_cleanup_state(row["action_result"], row["decision_value"]),
                reason="duplicate_subject",
                subject_key=subject_key,
            )
        for row in rows:
            state = _message_cleanup_state(row["action_result"], row["decision_value"])
            if state in _MESSAGE_CLEANUP_BLOCKING:
                ctx.connection.commit()
                return MessageCleanupLease(
                    decision_id=int(row["id"]),
                    authority=False,
                    state=state,
                    reason="unresolved_predecessor",
                    subject_key=subject_key,
                )
        encoded = _record_json({
            "version": _HR_RECORD_VERSION,
            "state": "reserved",
            "workflow_id": MESSAGE_CLEANUP_WORKFLOW_ID,
            "subject_key": subject_key,
            "payload": dict(scan or {}),
            "owner_pid": os.getpid(),
            "reserved_at": now,
            "transitions": [],
        })
        decision_id = int(insert_model(ctx.connection, WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=MESSAGE_CLEANUP_WORKFLOW_ID,
            decision_type=_MESSAGE_CLEANUP_DECISION,
            subject_type="conversation",
            subject_key=subject_key,
            decision_value=encoded,
            authorized=False,
            authorization_source="none",
            authorization_note="message_cleanup_reserved",
            action_taken=False,
            action_result="pending",
            created_at=now,
            updated_at=now,
        )))
        ctx.connection.commit()
        return MessageCleanupLease(
            decision_id=decision_id,
            authority=True,
            state="reserved",
            reason=None,
            subject_key=subject_key,
        )
    except RecordError:
        ctx.connection.rollback()
        raise
    except sqlite3.Error as error:
        ctx.connection.rollback()
        raise RecordError("message_cleanup_reserve_failed") from error


def record_message_cleanup_result(
    ctx: RunContext,
    decision_id: int,
    result: str,
    *,
    subject_key: str,
    evidence: dict[str, Any] | None = None,
    device_operation_id: str | None = None,
    device_trace: dict[str, Any] | None = None,
) -> bool:
    """幂等记录一次清理派发结果，拒绝把已终态改成不同结果。

    ``reserved`` 只能凭一次派发结果转为 ``performed``/``unknown``/
    ``not_performed``；不同结果覆盖视为冲突。同一结果且证据相同的重放是
    真正的无操作（整行不变，含 ``updated_at``），返回 ``False``。同一结果
    但提供新的不同证据时，仅追加一条观察 transition，既有证据与终态保持不变。
    写入失败即抛错，调用方必须停止后续外部动作。

    ``device_operation_id`` 与 ``device_trace`` 仅在调用方提供时写入决策 JSON 的
    顶层，缺省时不写该键，也从不写 null。
    """

    if result not in _MESSAGE_CLEANUP_RESULTS:
        raise RecordError("message_cleanup_result_invalid")
    if evidence is not None and not isinstance(evidence, dict):
        raise RecordError("message_cleanup_evidence_invalid")
    if device_operation_id is not None and not isinstance(device_operation_id, str):
        raise RecordError("message_cleanup_device_operation_id_invalid")
    if device_trace is not None and not isinstance(device_trace, dict):
        raise RecordError("message_cleanup_device_trace_invalid")
    subject_key = _validate_record_key(subject_key, "message_cleanup_subject_invalid")
    now = ctx.now_local()
    _begin_immediate(ctx.connection)
    try:
        row = _decision_for_update(
            ctx.connection, decision_id=decision_id, operation_id=ctx.operation_id,
            workflow_id=MESSAGE_CLEANUP_WORKFLOW_ID,
            decision_type=_MESSAGE_CLEANUP_DECISION,
            missing_reason="message_cleanup_update_target_invalid",
            subject_type="conversation", subject_key=subject_key,
        )
        current = _message_cleanup_state(row["action_result"], row["decision_value"])
        value = _decode_record_json(row["decision_value"])
        _inject_device_evidence(value, device_operation_id, device_trace)
        provided = None if evidence is None else dict(evidence)
        transition: dict[str, Any] = {"from": current, "to": result, "at": now}
        if provided is not None:
            transition["evidence"] = provided
        if current == result:
            if provided is None:
                ctx.connection.commit()
                return False
            existing = value.get("transitions") or []
            if any(
                isinstance(item, dict)
                and item.get("to") == result
                and item.get("evidence") == provided
                for item in existing
            ):
                ctx.connection.commit()
                return False
            _append_decision_transition(value, transition)
            cursor = ctx.connection.execute(
                """UPDATE workflow_decisions SET decision_value = ?, updated_at = ?
                   WHERE id = ? AND operation_id = ? AND workflow_id = ?
                     AND decision_type = ? AND subject_key = ? AND action_result = ?""",
                (_record_json(value), now, decision_id, ctx.operation_id,
                 MESSAGE_CLEANUP_WORKFLOW_ID, _MESSAGE_CLEANUP_DECISION, subject_key,
                 row["action_result"]),
            )
            if cursor.rowcount != 1:
                raise RecordError("message_cleanup_update_conflict")
            ctx.connection.commit()
            return False
        if current != "reserved":
            raise RecordError("message_cleanup_state_conflict")
        _append_decision_transition(value, transition, state=result)
        cursor = ctx.connection.execute(
            """UPDATE workflow_decisions SET decision_value = ?, action_taken = ?,
                 action_result = ?, action_at = ?, updated_at = ?
               WHERE id = ? AND operation_id = ? AND workflow_id = ?
                 AND decision_type = ? AND subject_key = ? AND action_result = 'pending'""",
            (_record_json(value), int(result != "not_performed"), result, now, now,
             decision_id, ctx.operation_id, MESSAGE_CLEANUP_WORKFLOW_ID,
             _MESSAGE_CLEANUP_DECISION, subject_key),
        )
        if cursor.rowcount != 1:
            raise RecordError("message_cleanup_update_conflict")
        ctx.connection.commit()
        return True
    except RecordError:
        ctx.connection.rollback()
        raise
    except sqlite3.Error as error:
        ctx.connection.rollback()
        raise RecordError("message_cleanup_record_failed") from error
