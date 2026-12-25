"""凭只读证据收敛未读顶部入口动作与回复发送的 unknown 图动作和发现记录。"""

from __future__ import annotations

import sqlite3

from datetime import datetime
from typing import Any
from database.models import HRMessage
from database.queries import insert_model
from ..context import RunContext

from .common import (
    HR_WORKFLOW_ID,
    RecordError,
    _append_decision_transition,
    _begin_immediate,
    _decode_record_json,
    _record_json,
    _validate_record_key,
)
from .operations import _hr_evidence, _hr_operation_platform
from .holds import GRAPH_ACTION_DECISION, UNREAD_TOP_ENTRY_ACTION_TYPES
from .followups import (
    _followup_transition,
    _hr_followup_for_update,
    _same_verified_outbound,
    _validate_relative_evidence_ref,
)
from .discovery import unresolved_unread_discoveries


def _reconcile_unknown_top_action(
    ctx: RunContext,
    *,
    discovery_id: int | None,
    graph_action_id: int,
    followup_id: int,
    subject_key: str,
    action_type: str,
    result: str,
    evidence: dict[str, Any],
    note: str,
    answered_followup: bool,
    require_discovery: bool = False,
) -> bool:
    """原子收敛一条顶部入口 unknown：graph_action、followup 与可选 discovery。

    只接受 ``performed``/``not_performed``/``superseded``；三项必须属于同一
    conversation_key。superseded 把 graph_action 记为 not_performed，discovery
    记为 superseded；任一项已终态且与结果一致时跳过，其余冲突回滚。
    """

    if result not in {"performed", "not_performed", "superseded"}:
        raise RecordError("unread_reconcile_result_invalid")
    if action_type not in UNREAD_TOP_ENTRY_ACTION_TYPES:
        raise RecordError("unread_reconcile_action_type_invalid")
    if any(type(value) is not int or value <= 0
           for value in (graph_action_id, followup_id)):
        raise RecordError("unread_reconcile_target_invalid")
    if discovery_id is None:
        if require_discovery:
            raise RecordError("unread_reconcile_target_invalid")
    elif type(discovery_id) is not int or discovery_id <= 0:
        raise RecordError("unread_reconcile_target_invalid")
    if not isinstance(subject_key, str) or not subject_key.strip():
        raise RecordError("unread_reconcile_subject_invalid")
    if not isinstance(evidence, dict):
        raise RecordError("unread_reconcile_evidence_invalid")
    if not isinstance(note, str) or not note.strip():
        raise RecordError("unread_reconcile_note_invalid")
    now = ctx.now_local()
    conn = ctx.connection
    graph_result = "not_performed" if result == "superseded" else result
    _begin_immediate(conn)
    try:
        graph = conn.execute(
            """SELECT * FROM workflow_decisions WHERE id = ? AND decision_type = ?
                 AND workflow_id = ? AND subject_key = ?""",
            (graph_action_id, GRAPH_ACTION_DECISION, HR_WORKFLOW_ID, subject_key),
        ).fetchone()
        if graph is None:
            raise RecordError("unread_reconcile_graph_invalid")
        value = _decode_record_json(graph["decision_value"])
        if value.get("action_type") != action_type:
            raise RecordError("unread_reconcile_graph_conflict")
        if graph["action_result"] != graph_result:
            if (graph["action_result"] != "unknown"
                    or value.get("state") != "unknown"):
                raise RecordError("unread_reconcile_graph_conflict")
            _append_decision_transition(
                value,
                {
                    "from": "unknown", "to": graph_result, "at": now,
                    "observed": True, "evidence": dict(evidence),
                },
                state=graph_result,
            )
            value["reconcile_attempts"] = int(value.get("reconcile_attempts") or 0) + 1
            value.pop("inflight", None)
            cursor = conn.execute(
                """UPDATE workflow_decisions SET decision_value = ?, action_taken = ?,
                     action_result = ?, action_at = ?, updated_at = ?
                   WHERE id = ? AND action_result = 'unknown'""",
                (_record_json(value), int(graph_result != "not_performed"),
                 graph_result, now, now, graph_action_id),
            )
            if cursor.rowcount != 1:
                raise RecordError("unread_reconcile_graph_conflict")

        followup = _hr_followup_for_update(conn, followup_id)
        followup_payload = _decode_record_json(followup["decision_value"])
        if followup_payload.get("conversation_key") != subject_key:
            raise RecordError("unread_reconcile_followup_conflict")
        if followup["action_result"] == "pending":
            target = (
                "answered" if result == "performed" and answered_followup
                else "superseded" if result == "superseded"
                else "dismissed"
            )
            changed = _followup_transition(
                conn, followup, result=target, now=now, audit={"note": note},
            )
            conn.execute(
                """UPDATE workflow_decisions SET authorized = 1, authorization_source = ?,
                     updated_at = ? WHERE id = ?""",
                (ctx.authorization_source("inbox_reply", True), now, followup_id),
            )
            if changed and result == "performed" and answered_followup:
                updated = _decode_record_json(conn.execute(
                    "SELECT decision_value FROM workflow_decisions WHERE id = ?",
                    (followup_id,),
                ).fetchone()[0])
                updated["resolution"] = "performed"
                evidence_ref = evidence.get("evidence_ref")
                if isinstance(evidence_ref, str) and evidence_ref:
                    updated["verification_evidence_ref"] = evidence_ref
                conn.execute(
                    "UPDATE workflow_decisions SET decision_value = ? WHERE id = ?",
                    (_record_json(updated), followup_id),
                )
        elif followup["action_result"] in {"answered", "dismissed", "superseded"}:
            expected = (
                {"answered", "dismissed"} if result == "performed"
                else {"superseded"} if result == "superseded"
                else {"dismissed", "answered"}
            )
            if followup["action_result"] not in expected:
                raise RecordError("unread_reconcile_followup_conflict")
        else:
            raise RecordError("unread_reconcile_followup_conflict")

        if discovery_id is not None:
            discovery = conn.execute(
                """SELECT * FROM workflow_decisions WHERE id = ? AND workflow_id = ?
                     AND decision_type = 'unread_discovery'
                     AND subject_type IN ('capture', 'conversation')""",
                (discovery_id, HR_WORKFLOW_ID),
            ).fetchone()
            if discovery is None:
                raise RecordError("unread_reconcile_discovery_invalid")
            discovery_payload = _decode_record_json(discovery["decision_value"])
            if discovery_payload.get("conversation_key") != subject_key:
                raise RecordError("unread_reconcile_discovery_conflict")
            if discovery["action_result"] != result:
                if discovery["action_result"] not in {"pending", "unknown"}:
                    raise RecordError("unread_reconcile_discovery_conflict")
                previous = discovery["action_result"]
                discovery_payload["state"] = result
                discovery_payload["reconciled_from"] = previous
                discovery_payload["reconcile_reason"] = note
                discovery_payload["reconciling_operation_id"] = ctx.operation_id
                discovery_payload["reconcile_evidence"] = dict(evidence)
                cursor = conn.execute(
                    """UPDATE workflow_decisions SET decision_value = ?, action_result = ?,
                         action_taken = ?, action_at = ?, updated_at = ?
                       WHERE id = ? AND action_result = ?""",
                    (_record_json(discovery_payload), result,
                     int(result not in {"not_performed", "superseded"}),
                     now, now, discovery_id, previous),
                )
                if cursor.rowcount != 1:
                    raise RecordError("unread_reconcile_discovery_conflict")

        conn.commit()
        return True
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("unread_reconcile_record_failed") from error


def reconcile_unknown_unread_resume(
    ctx: RunContext,
    *,
    discovery_id: int,
    graph_action_id: int,
    followup_id: int,
    subject_key: str,
    result: str,
    evidence: dict[str, Any],
    note: str,
) -> bool:
    """兼容入口：原子收敛 unread_resume unknown 的 graph_action、followup、discovery。"""

    return _reconcile_unknown_top_action(
        ctx,
        discovery_id=discovery_id,
        graph_action_id=graph_action_id,
        followup_id=followup_id,
        subject_key=subject_key,
        action_type="unread_resume",
        result=result,
        evidence=evidence,
        note=note,
        answered_followup=False,
        require_discovery=True,
    )


def reconcile_unknown_unread_action(
    ctx: RunContext,
    *,
    discovery_id: int | None,
    graph_action_id: int,
    followup_id: int,
    subject_key: str,
    action_type: str,
    result: str,
    evidence: dict[str, Any],
    note: str,
) -> bool:
    """只读证明顶部入口 requested/done 等结果后收敛 action、followup、discovery。

    ``performed`` 将待办记为 answered 并带 resolution=performed；``not_performed``
    /``superseded`` 分别为 dismissed/superseded。所有更新在同一事务完成并保留
    transition 审计，不重放设备动作。
    """

    return _reconcile_unknown_top_action(
        ctx,
        discovery_id=discovery_id,
        graph_action_id=graph_action_id,
        followup_id=followup_id,
        subject_key=subject_key,
        action_type=action_type,
        result=result,
        evidence=evidence,
        note=note,
        answered_followup=True,
    )


def _validate_reply_send_verification(
    verification: Any,
    *,
    result: str,
    expected_text: str,
    outbound_message_key: str | None,
    outbound_text: str | None,
) -> dict[str, Any]:
    """校验 unknown_send 自动收敛所依据的只读核对证据，拒绝无证据或歧义分类。"""

    required = {
        "status", "reason_code", "observed_at", "evidence_ref", "scan_complete",
        "budget_exhausted", "target_inbound_visible", "unmatched_outbound_message_keys",
    }
    if (not isinstance(verification, dict)
            or not required.issubset(verification)
            or not set(verification) <= required | {"source", "filter_restore"}):
        raise RecordError("unread_reply_send_evidence_invalid")
    expected_reason = "outbound_unique_match" if result == "performed" else "outbound_matches_zero"
    keys = verification["unmatched_outbound_message_keys"]
    if (
        verification["status"] != "verified"
        or verification["reason_code"] != expected_reason
        or verification["target_inbound_visible"] is not True
        or type(verification["scan_complete"]) is not bool
        or verification["budget_exhausted"] is not False
        or not isinstance(keys, list)
        or any(not isinstance(key, str) or not key or key != key.strip() for key in keys)
        or verification.get("source", "inbox_verify") != "inbox_verify"
        or verification.get("filter_restore", "not_needed") not in {
            "restored", "failed", "not_needed", "not_restored_original_mode_unknown",
        }
    ):
        raise RecordError("unread_reply_send_evidence_invalid")
    try:
        datetime.fromisoformat(verification["observed_at"])
    except (TypeError, ValueError):
        raise RecordError("unread_reply_send_evidence_invalid") from None
    _validate_relative_evidence_ref(
        verification["evidence_ref"], "unread_reply_send_evidence_invalid",
    )
    if result == "performed":
        if (not isinstance(outbound_message_key, str) or not outbound_message_key
                or outbound_message_key != outbound_message_key.strip()
                or keys != [outbound_message_key]
                or not isinstance(outbound_text, str) or not outbound_text
                or outbound_text.strip() != expected_text.strip()):
            raise RecordError("unread_reply_send_evidence_invalid")
    elif keys != [] or outbound_message_key is not None or outbound_text is not None:
        raise RecordError("unread_reply_send_evidence_invalid")
    return dict(verification)


def _reconcile_reply_send_graph_action(
    conn: sqlite3.Connection,
    *,
    message_key: str,
    action_type: str,
    target: str,
    now: str,
    note: str,
    operation_id: str,
    evidence: dict[str, Any],
    allow_performed_terminal: bool = False,
) -> tuple[bool, str | None]:
    """按消息键原子收敛回复输入/发送图动作，返回是否变更及原 operation 键。"""

    rows = conn.execute(
        """SELECT * FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = ? AND subject_type = 'message'
             AND subject_key = ? ORDER BY id DESC""",
        (HR_WORKFLOW_ID, GRAPH_ACTION_DECISION, message_key),
    ).fetchall()
    row = None
    payload: dict[str, Any] | None = None
    for candidate in rows:
        try:
            value = _decode_record_json(candidate["decision_value"])
        except RecordError:
            continue
        if value.get("action_type") == action_type:
            row = candidate
            payload = value
            break
    if row is None or payload is None:
        return False, None
    row_operation = row["operation_id"] if isinstance(row["operation_id"], str) else None
    current_db = row["action_result"]
    current_state = payload.get("state")
    if current_db == target:
        return False, row_operation
    if (
        current_db in {"performed", "not_performed"}
        or current_state in {"performed", "not_performed"}
    ):
        if allow_performed_terminal and (
            current_db == "performed" or current_state == "performed"
        ):
            return False, row_operation
        raise RecordError("unread_reply_send_graph_conflict")
    transitions = payload.get("transitions")
    last_state = current_state if isinstance(current_state, str) else current_db
    if (
        isinstance(transitions, list) and transitions
        and isinstance(transitions[-1], dict)
        and isinstance(transitions[-1].get("to"), str)
    ):
        last_state = transitions[-1]["to"]
    _append_decision_transition(
        payload,
        {
            "from": last_state, "to": target, "at": now,
            "observed": True, "evidence": dict(evidence),
        },
        state=target,
    )
    payload["reconcile_attempts"] = int(payload.get("reconcile_attempts") or 0) + 1
    payload["reconcile_reason"] = note
    payload["reconciling_operation_id"] = operation_id
    payload.pop("inflight", None)
    cursor = conn.execute(
        """UPDATE workflow_decisions SET decision_value = ?, action_taken = ?,
             action_result = ?, action_at = ?, updated_at = ?
           WHERE id = ? AND action_result = ?""",
        (_record_json(payload), int(target != "not_performed"), target,
         now, now, row["id"], current_db),
    )
    if cursor.rowcount != 1:
        raise RecordError("unread_reply_send_graph_conflict")
    return True, row_operation


def _reconcile_reply_send_discovery(
    conn: sqlite3.Connection,
    *,
    conversation_key: str,
    result: str,
    evidence: dict[str, Any],
    note: str,
    operation_id: str,
    now: str,
    preferred_operations: list[str],
) -> bool:
    """收敛与 unknown_send 同会话、同 operation 优先的 unknown discovery。"""

    chosen: tuple[sqlite3.Row, dict[str, Any]] | None = None
    fallback = None
    for row in unresolved_unread_discoveries(conn):
        if row["action_result"] != "unknown":
            continue
        try:
            payload = _decode_record_json(row["decision_value"])
        except RecordError:
            continue
        if payload.get("conversation_key") != conversation_key:
            continue
        candidate = (row, payload)
        if fallback is None:
            fallback = candidate
        if isinstance(row["operation_id"], str) and row["operation_id"] in preferred_operations:
            chosen = candidate
            break
    if chosen is None:
        chosen = fallback
    if chosen is None:
        return False
    row, payload = chosen
    previous = row["action_result"]
    payload["state"] = result
    payload["reconciled_from"] = previous
    payload["reconcile_reason"] = note
    payload["reconciling_operation_id"] = operation_id
    payload["reconcile_evidence"] = dict(evidence)
    cursor = conn.execute(
        """UPDATE workflow_decisions SET decision_value = ?, action_result = ?,
             action_taken = ?, action_at = ?, updated_at = ?
           WHERE id = ? AND action_result = ?""",
        (_record_json(payload), result, int(result != "not_performed"),
         now, now, row["decision_id"], previous),
    )
    if cursor.rowcount != 1:
        raise RecordError("unread_reply_send_discovery_conflict")
    return True


def reconcile_unknown_unread_reply_send(
    ctx: RunContext,
    *,
    conversation_key: str,
    message_key: str,
    followup_id: int,
    result: str,
    verification: dict[str, Any],
    outbound_message_key: str | None = None,
    outbound_text: str | None = None,
    note: str = "unknown_send_verified",
) -> bool:
    """凭只读核对证据原子收敛 unknown_send 的 hr_reply、图动作、待办与 discovery。

    ``performed`` 要求唯一匹配原回复原文的未记录出站，保存已核验消息并关闭为
    answered；``not_performed`` 要求尾部/目标范围完整且目标入站后无匹配出站，
    关闭为 dismissed/not_performed 且不写消息、不发送。任一项已处于一致终态时
    幂等跳过，其余冲突整体回滚；不修改无关联记录。
    """

    if not isinstance(result, str) or result not in {"performed", "not_performed"}:
        raise RecordError("unread_reconcile_result_invalid")
    if not isinstance(note, str) or not note.strip():
        raise RecordError("unread_reconcile_note_invalid")
    conversation_key = _validate_record_key(
        conversation_key, "hr_conversation_key_invalid",
    )
    message_key = _validate_record_key(message_key, "hr_message_key_invalid")
    if type(followup_id) is not int or followup_id <= 0:
        raise RecordError("hr_followup_id_invalid")
    if not isinstance(verification, dict):
        raise RecordError("unread_reply_send_evidence_invalid")
    now = ctx.now_local()
    conn = ctx.connection
    _begin_immediate(conn)
    try:
        platform = _hr_operation_platform(ctx)
        evidence_row = _hr_evidence(conn, message_key)
        if (evidence_row["conversation_platform"] != platform
                or evidence_row["conversation_key"] != conversation_key):
            raise RecordError("hr_evidence_conversation_mismatch")
        followup = _hr_followup_for_update(conn, followup_id)
        followup_payload = _decode_record_json(followup["decision_value"])
        if (followup["subject_key"] != message_key
                or followup_payload.get("conversation_key") != conversation_key
                or followup_payload.get("unknown_action_type") != "unread_reply_send"):
            raise RecordError("unread_reconcile_followup_conflict")
        reply_row = conn.execute(
            """SELECT wd.* FROM workflow_decisions AS wd
               JOIN operation_records AS op ON op.operation_id = wd.operation_id
               WHERE op.workflow_id = ? AND wd.workflow_id = ?
                 AND wd.decision_type = 'hr_reply' AND wd.subject_type = 'message'
                 AND wd.subject_key = ? ORDER BY wd.id DESC LIMIT 1""",
            (HR_WORKFLOW_ID, HR_WORKFLOW_ID, message_key),
        ).fetchone()
        if reply_row is None:
            raise RecordError("unread_reply_send_reply_unavailable")
        reply_payload = _decode_record_json(reply_row["decision_value"])
        if reply_payload.get("conversation_key") not in {None, conversation_key}:
            raise RecordError("unread_reply_send_reply_conflict")
        expected_text = reply_payload.get("reply_text")
        if not isinstance(expected_text, str) or not expected_text.strip():
            raise RecordError("unread_reply_send_reply_text_unavailable")
        checked = _validate_reply_send_verification(
            verification, result=result, expected_text=expected_text,
            outbound_message_key=outbound_message_key, outbound_text=outbound_text,
        )
        expected_db = "performed" if result == "performed" else "not_performed"
        expected_state = "sent" if result == "performed" else "not_performed"
        if reply_row["action_result"] == expected_db and reply_payload.get("state") == expected_state:
            if result == "performed":
                stored_key = reply_payload.get("outbound_message_key")
                if (isinstance(stored_key, str) and stored_key
                        and stored_key != outbound_message_key):
                    raise RecordError("hr_reply_sent_evidence_conflict")
        elif reply_row["action_result"] == "unknown" and reply_payload.get("state") == "unknown":
            payload = dict(reply_payload)
            payload["reconciled_from"] = "unknown"
            payload["reconcile_reason"] = note
            payload["reconciling_operation_id"] = ctx.operation_id
            payload["reconcile_evidence"] = dict(checked)
            if result == "performed":
                assert outbound_message_key is not None
                payload["state"] = "sent"
                payload["outbound_message_key"] = outbound_message_key
                observed = (
                    reply_row["action_at"] if isinstance(reply_row["action_at"], str)
                    and reply_row["action_at"] else
                    reply_row["updated_at"] if isinstance(reply_row["updated_at"], str)
                    and reply_row["updated_at"] else now
                )
                message = HRMessage(
                    message_key=outbound_message_key, conversation_key=conversation_key,
                    platform=platform, direction="outbound", message_type="text",
                    content=expected_text, classification="new_outbound_verified",
                    reason_code="unread_hr_reply_verified", observed_at=observed,
                )
                stored = conn.execute(
                    "SELECT * FROM hr_messages WHERE message_key = ?",
                    (outbound_message_key,),
                ).fetchone()
                if stored is None:
                    insert_model(conn, message)
                elif not _same_verified_outbound(stored, message):
                    raise RecordError("hr_reply_outbound_message_key_conflict")
                conversation = conn.execute(
                    """UPDATE hr_conversations SET updated_at = ?
                       WHERE conversation_key = ? AND platform = ?""",
                    (now, conversation_key, platform),
                )
                if conversation.rowcount != 1:
                    raise RecordError("hr_reply_conversation_update_failed")
            else:
                payload["state"] = "not_performed"
                payload["resolution"] = "not_performed"
            transitions = payload.get("transitions")
            if not isinstance(transitions, list):
                transitions = []
                payload["transitions"] = transitions
            transitions.append({
                "from": "unknown", "to": payload["state"], "at": now,
                "observed": True, "evidence_ref": checked["evidence_ref"],
            })
            cursor = conn.execute(
                """UPDATE workflow_decisions SET decision_value = ?, action_taken = ?,
                     action_result = ?, action_at = ?, updated_at = ?
                   WHERE id = ? AND action_result = 'unknown'""",
                (_record_json(payload), int(result == "performed"), expected_db,
                 now, now, reply_row["id"]),
            )
            if cursor.rowcount != 1:
                raise RecordError("unread_reply_send_reply_conflict")
        else:
            raise RecordError("unread_reply_send_reply_conflict")
        graph_target = "performed" if result == "performed" else "not_performed"
        _, send_operation = _reconcile_reply_send_graph_action(
            conn, message_key=message_key, action_type="unread_reply_send",
            target=graph_target, now=now, note=note,
            operation_id=ctx.operation_id, evidence=checked,
        )
        _reconcile_reply_send_graph_action(
            conn, message_key=message_key, action_type="unread_reply_input",
            target=graph_target, now=now, note=note,
            operation_id=ctx.operation_id, evidence=checked,
            allow_performed_terminal=result != "performed",
        )
        if followup["action_result"] == "pending":
            target = "answered" if result == "performed" else "dismissed"
            changed = _followup_transition(
                conn, followup, result=target, now=now, audit={"note": note},
            )
            conn.execute(
                """UPDATE workflow_decisions SET authorized = 1, authorization_source = ?,
                     updated_at = ? WHERE id = ?""",
                (ctx.authorization_source("inbox_reply", True), now, followup_id),
            )
            if changed:
                updated = _decode_record_json(conn.execute(
                    "SELECT decision_value FROM workflow_decisions WHERE id = ?",
                    (followup_id,),
                ).fetchone()[0])
                updated["resolution"] = (
                    "performed" if result == "performed" else "not_performed"
                )
                updated["verification_evidence_ref"] = checked["evidence_ref"]
                conn.execute(
                    "UPDATE workflow_decisions SET decision_value = ? WHERE id = ?",
                    (_record_json(updated), followup_id),
                )
        else:
            expected_followup = (
                {"answered", "dismissed"} if result == "performed"
                else {"dismissed", "answered"}
            )
            if followup["action_result"] not in expected_followup:
                raise RecordError("unread_reconcile_followup_conflict")
        preferred = [
            item for item in (
                send_operation,
                reply_row["operation_id"] if isinstance(reply_row["operation_id"], str) else None,
                followup["operation_id"] if isinstance(followup["operation_id"], str) else None,
            ) if item
        ]
        _reconcile_reply_send_discovery(
            conn, conversation_key=conversation_key, result=graph_target,
            evidence=checked, note=note, operation_id=ctx.operation_id,
            now=now, preferred_operations=preferred,
        )
        conn.commit()
        return True
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("unread_reconcile_record_failed") from error
