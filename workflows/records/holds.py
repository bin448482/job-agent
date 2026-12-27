"""提供图动作与设备串行 OS 文件锁的预留、持有、核验及状态查询持久化接口。"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import uuid

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from database.models import WorkflowDecision
from database.queries import insert_model
from ..context import RunContext

from .common import (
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


GRAPH_ACTION_DECISION = "graph_action"


_GRAPH_ACTION_SUBJECT_TYPES = frozenset({"conversation", "job", "message", "capture"})


_GRAPH_ACTION_STATES = frozenset({"reserved", "performed", "unknown", "not_performed"})


# 顶部入口动作的只读核对可凭同一会话的 graph_action/unknown 记录结清 discovery。
UNREAD_TOP_ENTRY_ACTION_TYPES = frozenset({
    "unread_resume", "unread_wechat_entry", "unread_wechat_confirm",
    "unread_phone_entry", "unread_phone_confirm",
})


@dataclass(frozen=True)
class GraphActionLease:
    """描述一次图动作预留的持久化记录、唯一执行权和本机持有状态。"""

    decision_id: int
    authority: bool
    state: str
    action_type: str | None = None
    subject_key: str | None = None
    target: dict[str, Any] | None = None
    page_kind: str | None = None
    owner_pid: int | None = None
    reconcile_attempts: int = 0
    holder_active: bool = False
    hold: Any | None = None
    inflight: bool = False
    scope: str | None = None


def _connection_main_path(conn: sqlite3.Connection) -> str:
    """返回业务库主文件绝对路径；本机执行锁按该路径隔离。"""

    for _, name, path in conn.execute("PRAGMA database_list").fetchall():
        if name == "main" and path:
            return str(Path(path).resolve())
    raise RecordError("graph_hold_db_unavailable")


class GraphActionHold:
    """持有图动作或设备的 OS 文件锁句柄；进程退出时由操作系统释放。"""

    def __init__(self, handle: Any) -> None:
        """保存已取得 OS 文件锁的句柄。"""

        self._handle = handle

    def release(self) -> None:
        """释放并关闭执行锁。"""

        handle = self._handle
        if handle is None:
            return
        self._handle = None
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def acquire_device_hold(serial: str) -> GraphActionHold | None:
    """按去除首尾空白的 serial 非阻塞锁定同机设备，跨库、工作树和 CLI 进程共享。"""

    if not isinstance(serial, str) or not serial.strip():
        raise RecordError("serial_required")
    key = hashlib.sha256(serial.strip().encode("utf-8")).hexdigest()
    root = Path(tempfile.gettempdir()) / "job-agent-device-holds"
    try:
        root.mkdir(parents=True, exist_ok=True)
        handle = open(root / f"{key}.hold", "a+b")
    except OSError:
        raise RecordError("device_lock_unavailable") from None
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"1")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        handle.close()
        import errno

        if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
            return None
        raise RecordError("device_lock_unavailable") from None
    return GraphActionHold(handle)


def acquire_graph_action_hold(
    conn: sqlite3.Connection,
    decision_id: int,
) -> GraphActionHold | None:
    """非阻塞取得本机执行锁；返回 None 表示另一进程正在执行该动作。"""

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("graph_hold_decision_invalid")
    database = _connection_main_path(conn)
    key = hashlib.sha256(database.encode("utf-8")).hexdigest()[:24]
    root = Path(tempfile.gettempdir()) / "job-agent-graph-holds" / key
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"action-{decision_id}.hold"
    handle = open(path, "a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"1")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return GraphActionHold(handle)
    except OSError:
        handle.close()
        return None


def _lease_from_row(row: sqlite3.Row) -> GraphActionLease:
    """把数据库行转换为只读锁定记录；持有状态由本机执行锁判断。"""

    payload = _decode_record_json(row["decision_value"])
    state = _graph_action_state(row["action_result"], row["decision_value"])
    inner = payload.get("payload")
    inner = inner if isinstance(inner, dict) else {}
    target = inner.get("target")
    page_kind = inner.get("page_kind")
    owner_pid = payload.get("owner_pid")
    scope = payload.get("scope")
    return GraphActionLease(
        decision_id=int(row["id"]),
        authority=False,
        state=state,
        action_type=payload.get("action_type") if isinstance(payload.get("action_type"), str) else None,
        subject_key=str(row["subject_key"]),
        target=target if isinstance(target, dict) else None,
        page_kind=page_kind if isinstance(page_kind, str) else None,
        owner_pid=owner_pid if type(owner_pid) is int else None,
        reconcile_attempts=int(payload.get("reconcile_attempts") or 0),
        holder_active=False,
        inflight=bool(payload.get("inflight")),
        scope=scope if isinstance(scope, str) and scope else None,
    )


def _graph_action_state(action_result: str | None, decision_value: str | None) -> str:
    """把已存在的图动作记录映射为可观察状态，未知格式按未决处理。"""

    if action_result in {"performed", "unknown", "not_performed"}:
        return action_result
    try:
        payload = _decode_record_json(decision_value)
    except RecordError:
        return "unknown"
    state = payload.get("state")
    return state if state in _GRAPH_ACTION_STATES else "unknown"


def reserve_graph_action(
    ctx: RunContext,
    *,
    workflow_id: str,
    action_type: str,
    subject_type: str,
    subject_key: str,
    payload: dict[str, Any] | None = None,
    scope: str | None = None,
) -> GraphActionLease:
    """按 workflow+主体键+动作类型(+可选作用域)原子预留并绑定独占记录。

    业务键包含动作类型，同一会话的微信、电话和文本回复各自独立；可选
    ``scope`` 用于同一入站键跨回复阶段（例如旧 holding 与新确认句）隔离
    输入/发送租约，未传时保持既有业务键与记录格式。已有同类型同作用域
    记录只返回观察状态。新建记录在同一数据库写事务内取得本机执行锁后才
    提交，避免"预留已提交但尚未上锁"的竞争窗口。
    """

    workflow_id = _validate_record_key(workflow_id, "graph_action_workflow_invalid")
    action_type = _validate_record_key(action_type, "graph_action_type_invalid")
    subject_key = _validate_record_key(subject_key, "graph_action_subject_invalid")
    if scope is not None:
        scope = _validate_record_key(scope, "graph_action_scope_invalid")
    if subject_type not in _GRAPH_ACTION_SUBJECT_TYPES:
        raise RecordError("graph_action_subject_type_invalid")
    now = ctx.now_local()
    hold = None
    _begin_immediate(ctx.connection)
    try:
        rows = ctx.connection.execute(
            """SELECT id, decision_value, action_result, subject_key
               FROM workflow_decisions
               WHERE workflow_id = ? AND decision_type = ? AND subject_type = ?
                 AND subject_key = ?
               ORDER BY id DESC""",
            (workflow_id, GRAPH_ACTION_DECISION, subject_type, subject_key),
        ).fetchall()
        existing = None
        for row in rows:
            try:
                value = _decode_record_json(row["decision_value"])
            except RecordError:
                continue
            if value.get("action_type") != action_type:
                continue
            row_scope = value.get("scope")
            row_scope = row_scope if isinstance(row_scope, str) and row_scope else None
            if row_scope != scope:
                continue
            existing = row
            break
        if existing is not None:
            lease = _lease_from_row(existing)
            if lease.state in {"performed", "not_performed"}:
                ctx.connection.commit()
                return lease
            hold = acquire_graph_action_hold(ctx.connection, lease.decision_id)
            if hold is None:
                lease = replace(lease, holder_active=True)
            else:
                lease = replace(lease, hold=hold, holder_active=False)
            ctx.connection.commit()
            return lease
        encoded_payload = {
            "version": _HR_RECORD_VERSION,
            "state": "reserved",
            "action_type": action_type,
            "subject_type": subject_type,
            "subject_key": subject_key,
            "payload": dict(payload or {}),
            "owner_pid": os.getpid(),
            "owner_token": uuid.uuid4().hex,
            "claimed_at": now,
            "reconcile_attempts": 0,
            "transitions": [],
        }
        if scope is not None:
            encoded_payload["scope"] = scope
        encoded = _record_json(encoded_payload)
        decision_id = int(insert_model(ctx.connection, WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=workflow_id,
            decision_type=GRAPH_ACTION_DECISION,
            subject_type=subject_type,
            subject_key=subject_key,
            decision_value=encoded,
            authorized=False,
            authorization_source="none",
            authorization_note="graph_action_reserved",
            action_taken=False,
            action_result="pending",
            created_at=now,
            updated_at=now,
        )))
        hold = acquire_graph_action_hold(ctx.connection, decision_id)
        if hold is None:
            raise RecordError("graph_action_hold_conflict")
        ctx.connection.commit()
        inner = dict(payload or {})
        return GraphActionLease(
            decision_id=decision_id,
            authority=True,
            state="reserved",
            action_type=action_type,
            subject_key=subject_key,
            target=inner.get("target") if isinstance(inner.get("target"), dict) else None,
            page_kind=inner.get("page_kind") if isinstance(inner.get("page_kind"), str) else None,
            owner_pid=os.getpid(),
            reconcile_attempts=0,
            holder_active=False,
            hold=hold,
            scope=scope,
        )
    except RecordError:
        if hold is not None:
            hold.release()
        ctx.connection.rollback()
        raise
    except sqlite3.Error as error:
        if hold is not None:
            hold.release()
        ctx.connection.rollback()
        raise RecordError("graph_action_reserve_failed") from error
    except BaseException:
        if hold is not None:
            hold.release()
        ctx.connection.rollback()
        raise


def latest_root_graph_action(
    conn: sqlite3.Connection,
    *,
    workflow_id: str,
    operation_id: str,
    action_type: str | None = None,
    subject_key: str | None = None,
    scope: str | None = None,
    any_scope: bool = False,
) -> GraphActionLease | None:
    """读取根 operation 的图动作记录，作为恢复时的业务库事实来源。

    传入 ``action_type`` 时只绑定同一步骤；传入 ``subject_key`` 时只绑定同一
    目标会话/消息，避免把上一会话的动作结果当成当前目标。同一会话的简历、
    微信、电话互不代替。默认只匹配未设置作用域的既有业务键；指定
    ``scope`` 时匹配同作用域记录，``any_scope=True`` 时忽略作用域选择最新
    同动作类型记录（供未决检查发现跨阶段的新租约）。
    """

    workflow_id = _validate_record_key(workflow_id, "graph_action_workflow_invalid")
    operation_id = _validate_record_key(operation_id, "graph_action_operation_invalid")
    if subject_key is not None:
        subject_key = _validate_record_key(subject_key, "graph_action_subject_invalid")
    if scope is not None:
        scope = _validate_record_key(scope, "graph_action_scope_invalid")
    rows = conn.execute(
        """SELECT id, decision_value, action_result, subject_key
           FROM workflow_decisions
           WHERE operation_id = ? AND workflow_id = ? AND decision_type = ?
           ORDER BY id DESC""",
        (operation_id, workflow_id, GRAPH_ACTION_DECISION),
    ).fetchall()
    for row in rows:
        if subject_key is not None and row["subject_key"] != subject_key:
            continue
        try:
            value = _decode_record_json(row["decision_value"])
        except RecordError:
            continue
        if action_type is not None and value.get("action_type") != action_type:
            continue
        if not any_scope:
            row_scope = value.get("scope")
            row_scope = row_scope if isinstance(row_scope, str) and row_scope else None
            if row_scope != scope:
                continue
        return _lease_from_row(row)
    return None


def latest_graph_action_states(
    conn: sqlite3.Connection,
    *,
    workflow_id: str,
    subject_type: str,
    subject_key: str,
) -> dict[str, str]:
    """只读返回同一主体各图动作类型的最新可观察状态。

    查询范围与 ``reserve_graph_action`` 的去重条件一致：同一 workflow、主体类型和
    主体键，按写入顺序倒序读取；每个动作类型只取最新一行。坏 JSON、缺动作类型或
    非字符串动作类型的行直接跳过，不猜测状态，也不写库或开事务。
    """

    workflow_id = _validate_record_key(workflow_id, "graph_action_workflow_invalid")
    subject_key = _validate_record_key(subject_key, "graph_action_subject_invalid")
    if subject_type not in _GRAPH_ACTION_SUBJECT_TYPES:
        raise RecordError("graph_action_subject_type_invalid")
    rows = conn.execute(
        """SELECT decision_value, action_result
           FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = ? AND subject_type = ?
             AND subject_key = ?
           ORDER BY id DESC""",
        (workflow_id, GRAPH_ACTION_DECISION, subject_type, subject_key),
    ).fetchall()
    states: dict[str, str] = {}
    for row in rows:
        try:
            value = _decode_record_json(row["decision_value"])
        except RecordError:
            continue
        action_type = value.get("action_type")
        if not isinstance(action_type, str) or not action_type or action_type in states:
            continue
        states[action_type] = _graph_action_state(row["action_result"], row["decision_value"])
    return states


def unresolved_root_graph_action(
    conn: sqlite3.Connection,
    *,
    workflow_id: str,
    operation_id: str,
) -> GraphActionLease | None:
    """返回根 operation 最新未决动作，用于阻止新计划绕过开放动作。"""

    workflow_id = _validate_record_key(workflow_id, "graph_action_workflow_invalid")
    operation_id = _validate_record_key(operation_id, "graph_action_operation_invalid")
    rows = conn.execute(
        """SELECT id, decision_value, action_result, subject_key
           FROM workflow_decisions
           WHERE operation_id = ? AND workflow_id = ? AND decision_type = ?
           ORDER BY id DESC""",
        (operation_id, workflow_id, GRAPH_ACTION_DECISION),
    ).fetchall()
    for row in rows:
        state = _graph_action_state(row["action_result"], row["decision_value"])
        if state in {"reserved", "unknown", "not_performed"}:
            return _lease_from_row(row)
    return None


def record_graph_action_result(
    ctx: RunContext,
    decision_id: int,
    result: str,
    *,
    workflow_id: str,
    subject_key: str,
    evidence: dict[str, Any] | None = None,
    observed: bool = False,
    device_operation_id: str | None = None,
    device_trace: dict[str, Any] | None = None,
) -> bool:
    """幂等记录图动作结果，并允许 ``unknown`` 凭新证据升级为终态。

    ``unknown`` 每次只读取证都写入审计与尝试计数；只有同时满足业务证据时
    才可升级为 ``performed``/``not_performed``。已终态记录不因重复写入而
    改变，也不允许在无新证据时反转。

    ``device_operation_id`` 与 ``device_trace`` 仅在调用方提供时写入决策 JSON 的
    顶层，缺省时不写该键，也从不写 null。
    """

    if result not in {"performed", "unknown", "not_performed"}:
        raise RecordError("graph_action_result_invalid")
    if evidence is not None and not isinstance(evidence, dict):
        raise RecordError("graph_action_evidence_invalid")
    if device_operation_id is not None and not isinstance(device_operation_id, str):
        raise RecordError("graph_action_device_operation_id_invalid")
    if device_trace is not None and not isinstance(device_trace, dict):
        raise RecordError("graph_action_device_trace_invalid")
    workflow_id = _validate_record_key(workflow_id, "graph_action_workflow_invalid")
    subject_key = _validate_record_key(subject_key, "graph_action_subject_invalid")
    now = ctx.now_local()
    _begin_immediate(ctx.connection)
    try:
        row = _decision_for_update(
            ctx.connection, decision_id=decision_id, workflow_id=workflow_id,
            decision_type=GRAPH_ACTION_DECISION,
            missing_reason="graph_action_update_target_invalid", subject_key=subject_key,
        )
        value = _decode_record_json(row["decision_value"])
        _inject_device_evidence(value, device_operation_id, device_trace)
        current_state = value.get("state")
        db_state = row["action_result"]
        prior = value.get("transitions")
        prior = prior if isinstance(prior, list) else []
        last_state = (
            prior[-1].get("to")
            if prior and isinstance(prior[-1], dict) and isinstance(prior[-1].get("to"), str)
            else current_state
        )
        transition = {
            "from": last_state,
            "to": result,
            "at": now,
            "observed": bool(observed),
        }
        if evidence is not None:
            transition["evidence"] = dict(evidence)
        changed = False
        if db_state == "pending":
            _append_decision_transition(value, transition, state=result)
            changed = True
        elif db_state == current_state:
            if current_state != result:
                # 只允许 unknown 在以新鲜只读证据观察后升级；其余反转保持冲突。
                if (
                    current_state != "unknown"
                    or result not in {"performed", "not_performed"}
                    or not observed
                ):
                    raise RecordError("graph_action_state_conflict")
                value["state"] = result
                changed = True
            if observed or evidence is not None:
                value.setdefault("transitions", []).append(transition)
                changed = True
            if not changed:
                ctx.connection.commit()
                return False
        else:
            raise RecordError("graph_action_state_conflict")
        if observed:
            value["reconcile_attempts"] = int(value.get("reconcile_attempts") or 0) + 1
        value.pop("inflight", None)
        state_after = value.get("state") or result
        cursor = ctx.connection.execute(
            """UPDATE workflow_decisions SET decision_value = ?, action_taken = ?,
                 action_result = ?, action_at = ?, updated_at = ?
               WHERE id = ? AND decision_type = ? AND workflow_id = ?
                 AND subject_key = ? AND action_result = ?""",
            (_record_json(value), int(state_after != "not_performed"), state_after,
             now, now, decision_id, GRAPH_ACTION_DECISION, workflow_id, subject_key,
             db_state),
        )
        if cursor.rowcount != 1:
            raise RecordError("graph_action_update_conflict")
        ctx.connection.commit()
        return True
    except RecordError:
        ctx.connection.rollback()
        raise
    except sqlite3.Error as error:
        ctx.connection.rollback()
        raise RecordError("graph_action_record_failed") from error


def mark_graph_action_inflight(
    ctx: RunContext,
    decision_id: int,
    *,
    workflow_id: str,
    subject_key: str,
    stage: str,
    evidence: dict[str, Any] | None = None,
) -> None:
    """在真正执行外部动作前写入 inflight 标记，使重启可区分“未点”与“已点未记”。

    ``reserve_graph_action`` 只证明唯一执行权，无法区分进程在点击前还是点击后
    退出。点击前把 inflight 写入同一记录的版本化 JSON；恢复读取到 inflight
    时只做只读观察，绝不重放点击。调用方可在点击前把原帧引用等证据一并绑定，
    使“已点未记结果”的中断仍能凭原发送前证据核对。
    """

    workflow_id = _validate_record_key(workflow_id, "graph_action_workflow_invalid")
    subject_key = _validate_record_key(subject_key, "graph_action_subject_invalid")
    if not isinstance(stage, str) or not stage.strip():
        raise RecordError("graph_action_stage_invalid")
    if evidence is not None and not isinstance(evidence, dict):
        raise RecordError("graph_action_evidence_invalid")
    now = ctx.now_local()
    _begin_immediate(ctx.connection)
    try:
        row = ctx.connection.execute(
            """SELECT decision_value, action_result FROM workflow_decisions
               WHERE id = ? AND decision_type = ? AND workflow_id = ?
                 AND subject_key = ?""",
            (decision_id, GRAPH_ACTION_DECISION, workflow_id, subject_key),
        ).fetchone()
        if row is None:
            raise RecordError("graph_action_update_target_invalid")
        if row["action_result"] != "pending":
            ctx.connection.commit()
            return
        value = _decode_record_json(row["decision_value"])
        value["inflight"] = True
        prior = value.get("transitions")
        prior = prior if isinstance(prior, list) else []
        last_state = (
            prior[-1].get("to")
            if prior and isinstance(prior[-1], dict) and isinstance(prior[-1].get("to"), str)
            else value.get("state")
        )
        transition = {
            "from": last_state, "to": "inflight", "at": now, "stage": stage,
        }
        if evidence is not None:
            transition["evidence"] = dict(evidence)
        value.setdefault("transitions", []).append(transition)
        ctx.connection.execute(
            """UPDATE workflow_decisions SET decision_value = ?, updated_at = ?
               WHERE id = ? AND decision_type = ? AND workflow_id = ?
                 AND subject_key = ? AND action_result = 'pending'""",
            (_record_json(value), now, decision_id, GRAPH_ACTION_DECISION,
             workflow_id, subject_key),
        )
        ctx.connection.commit()
    except RecordError:
        ctx.connection.rollback()
        raise
    except sqlite3.Error as error:
        ctx.connection.rollback()
        raise RecordError("graph_action_record_failed") from error


def graph_action_frame_reference(
    conn: sqlite3.Connection,
    decision_id: int,
) -> str | None:
    """读取该动作在点击前或结果中绑定的原发送前帧引用，不取任意最新截图。"""

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("graph_action_evidence_id_invalid")
    row = conn.execute(
        "SELECT decision_value FROM workflow_decisions WHERE id = ? AND decision_type = ?",
        (decision_id, GRAPH_ACTION_DECISION),
    ).fetchone()
    if row is None:
        raise RecordError("graph_action_evidence_unavailable")
    payload = _decode_record_json(row["decision_value"])
    for transition in reversed(payload.get("transitions") or []):
        evidence = transition.get("evidence")
        if isinstance(evidence, dict):
            reference = evidence.get("frame_ref")
            if isinstance(reference, str) and reference:
                return reference
    return None


def graph_action_counts(conn: sqlite3.Connection, operation_id: str) -> dict[str, int]:
    """按根 operation 汇总图动作计数，不跨历史批次累计。"""

    operation_id = _validate_record_key(operation_id, "graph_action_operation_invalid")
    counts = {"total": 0, "pending": 0, "performed": 0, "unknown": 0, "not_performed": 0}
    rows = conn.execute(
        """SELECT action_result, COUNT(*) FROM workflow_decisions
           WHERE operation_id = ? AND decision_type = ?
           GROUP BY action_result""",
        (operation_id, GRAPH_ACTION_DECISION),
    ).fetchall()
    for action_result, count in rows:
        key = action_result if action_result in counts else "pending"
        counts[key] += int(count)
        counts["total"] += int(count)
    return counts
