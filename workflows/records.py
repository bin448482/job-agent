"""把职位批次与未读 HR 的观察、动作意图和结果写入现有 SQLite 九表。"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import Any, Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from actions.boss.messages import ConversationRef

from database.models import (
    HRConversation,
    HRMessage,
    Job,
    JobDiscovery,
    JobListingAlias,
    LOCAL_TZ,
    OperationRecord,
    WorkflowDecision,
    now_local,
    now_local_iso,
)
from database.queries import (
    InboxQueryError, boss_conversation_key, has_unresolved_inbox_send, insert_model, transaction,
)

from .context import RunContext
from .decision import WorkflowDecision as HRWorkflowDecision


WORKFLOW_ID = "boss_new_jobs"
HR_WORKFLOW_ID = "unread_hr"
_IDENTITY_FIELDS = ("title", "company", "recruiter", "salary", "location")
_HR_RECORD_VERSION = 1


@dataclass(frozen=True)
class VerifiedOutbound:
    """描述一条已经在同一聊天中核验的新人工文本出站。"""

    message_key: str
    conversation_key: str
    platform: Literal["boss"]
    direction: Literal["outbound"]
    message_type: Literal["text"]
    content: str
    observed_at: str
    classification: Literal["new_outbound_verified"]


class RecordError(Exception):
    """表示调用方数据与现有九表记录合同不匹配。"""

    def __init__(self, reason: str) -> None:
        """只保存稳定原因码，避免错误消息泄漏业务内容。"""

        self.reason = reason
        super().__init__(reason)


def _normalized(value: str | None) -> str | None:
    """把明确字段折叠空白和大小写，用于精确等价身份比较。"""

    return " ".join(value.casefold().split()) if value and value.strip() else None


def _identity_payload(summary: object) -> dict[str, str | None]:
    """从职位卡片抽取身份字段，不使用坐标、顺序或消息正文。"""

    ref = getattr(summary, "ref")
    values = {
        "title": getattr(ref, "title", None),
        "company": getattr(ref, "company", None),
        "recruiter": getattr(ref, "recruiter", None),
        "salary": getattr(summary, "salary", None),
        "location": getattr(summary, "location", None),
    }
    return {name: value.strip() if isinstance(value, str) and value.strip() else None for name, value in values.items()}


def _identity_key(values: dict[str, str | None]) -> str:
    """以稳定 ID 优先，否则对完整职位身份元组生成本机去重键。"""

    payload = json.dumps([_normalized(values[name]) for name in _IDENTITY_FIELDS], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _listing_alias_key(values: dict[str, str | None], stable_id: str | None = None) -> str:
    """构造忽略易变字段、且保留招聘者和平台稳定 ID 的列表别名键。"""

    payload = json.dumps(
        ["boss", _normalized(stable_id), _normalized(values["title"]), _normalized(values["company"]),
         _normalized(values["recruiter"])],
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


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


def _require_capture_subject_type(conn: sqlite3.Connection) -> None:
    """要求现有库的 workflow_decisions 已允许 capture 主体；旧库不静默降级。"""

    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'workflow_decisions'"
    ).fetchone()
    statement = str(row[0] or "").casefold() if row is not None else ""
    if "'capture'" not in statement:
        raise RecordError("hr_capture_schema_unsupported")


def require_hr_capture_schema(conn: sqlite3.Connection) -> None:
    """对外暴露未读快照表约束检查，供图运行时建库前复用同一规则。"""

    _require_capture_subject_type(conn)


def _validate_record_key(value: str | None, reason: str) -> str:
    """校验数据库关系键必须是无首尾空白的非空字符串。"""

    if not isinstance(value, str) or not value or value != value.strip():
        raise RecordError(reason)
    return value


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


def _record_json(payload: dict[str, Any]) -> str:
    """按稳定键顺序编码带版本的工作流记录；拒绝不可序列化决定参数。"""

    try:
        return json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError, RecursionError) as error:
        raise RecordError("hr_record_not_json_serializable") from error


def _decode_record_json(value: str | None) -> dict[str, Any]:
    """读取本 helper 的版本化 JSON；未知格式保持未解决而不猜测状态。"""

    try:
        payload = json.loads(value or "")
    except (TypeError, ValueError) as error:
        raise RecordError("hr_record_json_invalid") from error
    if not isinstance(payload, dict) or payload.get("version") != _HR_RECORD_VERSION:
        raise RecordError("hr_record_version_unsupported")
    return payload


def _decision_for_update(
    conn: sqlite3.Connection,
    *,
    decision_id: int,
    workflow_id: str,
    decision_type: str,
    missing_reason: str,
    operation_id: str | None = None,
    subject_type: str | None = None,
    subject_key: str | None = None,
) -> sqlite3.Row:
    """按提供的决定身份字段读取待更新行，并保留调用方的领域错误码。"""

    clauses = ["id = ?", "workflow_id = ?", "decision_type = ?"]
    values: list[Any] = [decision_id, workflow_id, decision_type]
    if operation_id is not None:
        clauses.append("operation_id = ?")
        values.append(operation_id)
    if subject_type is not None:
        clauses.append("subject_type = ?")
        values.append(subject_type)
    if subject_key is not None:
        clauses.append("subject_key = ?")
        values.append(subject_key)
    row = conn.execute(
        f"SELECT * FROM workflow_decisions WHERE {' AND '.join(clauses)}",
        values,
    ).fetchone()
    if row is None:
        raise RecordError(missing_reason)
    return row


def _inject_device_evidence(
    payload: dict[str, Any],
    device_operation_id: str | None,
    device_trace: dict[str, Any] | None,
) -> None:
    """仅在调用方提供时将设备操作和 trace 注入决定 JSON 顶层。"""

    if device_operation_id is not None:
        payload["device_operation_id"] = device_operation_id
    if device_trace is not None:
        payload["device_trace"] = dict(device_trace)


def _append_decision_transition(
    payload: dict[str, Any], transition: dict[str, Any], *, state: str | None = None,
) -> None:
    """按既有顺序更新可选状态并追加一条审计 transition。"""

    if state is not None:
        payload["state"] = state
    payload.setdefault("transitions", []).append(transition)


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
    )


def _begin_immediate(conn: sqlite3.Connection) -> None:
    """开启串行写事务，使并发进程争同一业务键时只有一方能写入。"""

    if conn.in_transaction:
        raise RecordError("graph_transaction_conflict")
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.Error as error:
        raise RecordError("graph_transaction_unavailable") from error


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
) -> GraphActionLease:
    """按 workflow+主体键+动作类型原子预留，并把独占权与可观察记录绑定。

    业务键包含动作类型，同一会话的微信、电话和文本回复各自独立；已有
    同类型记录只返回观察状态。新建记录在同一数据库写事务内取得本机执行
    锁后才提交，避免"预留已提交但尚未上锁"的竞争窗口。
    """

    workflow_id = _validate_record_key(workflow_id, "graph_action_workflow_invalid")
    action_type = _validate_record_key(action_type, "graph_action_type_invalid")
    subject_key = _validate_record_key(subject_key, "graph_action_subject_invalid")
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
            if value.get("action_type") == action_type:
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
        encoded = _record_json({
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
        })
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
) -> GraphActionLease | None:
    """读取根 operation 的图动作记录，作为恢复时的业务库事实来源。

    传入 ``action_type`` 时只绑定同一步骤；传入 ``subject_key`` 时只绑定同一
    目标会话/消息，避免把上一会话的动作结果当成当前目标。同一会话的简历、
    微信、电话互不代替。
    """

    workflow_id = _validate_record_key(workflow_id, "graph_action_workflow_invalid")
    operation_id = _validate_record_key(operation_id, "graph_action_operation_invalid")
    if subject_key is not None:
        subject_key = _validate_record_key(subject_key, "graph_action_subject_invalid")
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
        if action_type is None:
            return _lease_from_row(row)
        try:
            value = _decode_record_json(row["decision_value"])
        except RecordError:
            continue
        if value.get("action_type") == action_type:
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


def has_unresolved_graph_action(
    conn: sqlite3.Connection,
    *,
    workflow_id: str,
    operation_id: str,
) -> bool:
    """判断根 operation 是否仍有未决动作；有则不得结束该批次。"""

    return unresolved_root_graph_action(
        conn, workflow_id=workflow_id, operation_id=operation_id,
    ) is not None


def graph_action_by_id(
    conn: sqlite3.Connection,
    decision_id: int,
    *,
    workflow_id: str,
    subject_key: str,
) -> GraphActionLease | None:
    """按持久键重新读取预留；用于取得本机执行锁后确认最新业务状态。"""

    workflow_id = _validate_record_key(workflow_id, "graph_action_workflow_invalid")
    subject_key = _validate_record_key(subject_key, "graph_action_subject_invalid")
    row = conn.execute(
        """SELECT id, decision_value, action_result, subject_key
           FROM workflow_decisions
           WHERE id = ? AND decision_type = ? AND workflow_id = ?
             AND subject_key = ?""",
        (decision_id, GRAPH_ACTION_DECISION, workflow_id, subject_key),
    ).fetchone()
    if row is None:
        return None
    return _lease_from_row(row)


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


def _conversation_key_text(value: str | None) -> str:
    """裁剪首尾空白并合并内部连续空白，用于派生相对稳定的会话键。"""

    return " ".join(value.split()) if isinstance(value, str) else ""


def _contact_conversation_key(company: str, contact: str) -> str:
    """按规范化公司与联系人派生会话键；同公司同名联系人碰撞时直接复用。"""

    return boss_conversation_key(company, contact)


def _job_conversation_key(contact: str, job: str) -> str:
    """缺公司时按联系人和职位派生会话键；职位不随新消息变化，可跨预览复用。"""

    try:
        return boss_conversation_key(None, contact, job=job)
    except InboxQueryError:
        raise RecordError("conversation_identity_unavailable")


def _preview_conversation_key(contact: str, message_id: str | None) -> str:
    """缺公司且无职位时按联系人和列表预览哈希派生会话键；缺预览不伪造身份。"""

    try:
        return boss_conversation_key(None, contact, message_id)
    except InboxQueryError:
        raise RecordError("conversation_identity_unavailable")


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


def save_hr_evidence(
    ctx: RunContext,
    conversation_key: str,
    message_key: str,
    content: str,
    *,
    observed_at: str | None = None,
    _in_transaction: bool = False,
) -> int:
    """追加不可变入站消息证据；同键重放仅在所有身份字段一致时复用。"""

    return _save_hr_message(
        ctx, conversation_key, message_key, content,
        direction="inbound", message_type="text", observed_at=observed_at,
        match_observed_at=observed_at is not None, _in_transaction=_in_transaction,
    )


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
            if actual != values:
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
    """读取会话已有消息、最近快照回填行及关联职位，不写业务库。"""

    stored = [dict(row) for row in conn.execute(
        """SELECT message_key, direction, message_type, content, observed_at, classification, id
           FROM hr_messages WHERE conversation_key = ? ORDER BY observed_at, id""",
        (conversation_key,),
    ).fetchall()]
    job = conn.execute(
        """SELECT j.title, j.company, j.detail_text FROM hr_conversations AS c
           LEFT JOIN jobs AS j ON j.id = c.job_id WHERE c.conversation_key = ?""",
        (conversation_key,),
    ).fetchone()
    job_context = None
    if job is not None and (job["title"] is not None or job["company"] is not None or job["detail_text"] is not None):
        job_context = {"title": job["title"], "company": job["company"],
                       "description": (job["detail_text"] or "")[:2_000]}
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


def visual_review_records(
    conn: sqlite3.Connection,
    operation_id: str,
) -> list[dict[str, Any]]:
    """按根 operation 读取视觉审核记录，供合成验收核对点/阶段/次序。"""

    operation_id = _validate_record_key(operation_id, "visual_review_operation_invalid")
    rows = conn.execute(
        """SELECT id, subject_key, decision_value FROM workflow_decisions
           WHERE operation_id = ? AND workflow_id = ? AND decision_type = 'visual_review'
           ORDER BY id""",
        (operation_id, HR_WORKFLOW_ID),
    ).fetchall()
    records: list[dict[str, Any]] = []
    for row in rows:
        payload = _decode_record_json(row["decision_value"])
        payload.setdefault("capture_ref", row["subject_key"])
        records.append(payload)
    return records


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


def _valid_sha256_digest(value: Any) -> str | None:
    """校验 64 位小写十六进制 SHA-256；格式不符返回 None。"""

    if not isinstance(value, str) or len(value) != 64:
        return None
    if any(character not in "0123456789abcdef" for character in value):
        return None
    return value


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


def _begin_hr_followup_write(conn: sqlite3.Connection) -> None:
    """以收件箱稳定原因码开启序列化写事务。"""

    try:
        _begin_immediate(conn)
    except RecordError as error:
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
    _begin_hr_followup_write(conn)
    try:
        _hr_operation_platform(ctx)
        row = _decision_for_update(
            conn, decision_id=decision_id, workflow_id=HR_WORKFLOW_ID,
            decision_type="hr_followup", missing_reason="hr_followup_not_found",
            subject_type="message",
        )
        if row["action_result"] != "pending":
            conn.commit()
            return False
        payload = _decode_record_json(row["decision_value"])
        if payload.get("verification") == verification:
            conn.commit()
            return False
        payload["verification"] = verification
        conn.execute(
            "UPDATE workflow_decisions SET decision_value = ?, updated_at = ? WHERE id = ?",
            (_record_json(payload), ctx.now_local(), decision_id),
        )
        conn.commit()
        return True
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error:
        conn.rollback()
        raise RecordError("hr_followup_record_failed") from None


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
    _begin_hr_followup_write(conn)
    try:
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
        conn.commit()
        return changed
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("hr_followup_record_failed") from error


def resolve_unknown_followup(
    ctx: RunContext, decision_id: int, *, evidence_ref: str,
) -> bool:
    """以只读核对证据把 unknown 动作待办升级为 performed 并关闭。"""

    if not isinstance(evidence_ref, str) or not evidence_ref or Path(evidence_ref).is_absolute():
        raise RecordError("hr_unknown_action_evidence_invalid")
    now = ctx.now_local()
    conn = ctx.connection
    _begin_hr_followup_write(conn)
    try:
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
        conn.commit()
        return changed
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error:
        conn.rollback()
        raise RecordError("hr_followup_record_failed") from None


def mark_followup_superseded(ctx: RunContext, decision_id: int, *, reason: str) -> bool:
    """以新入站或成功答复为由，将一条仍待处理的旧片段标记 superseded。"""

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("hr_followup_id_invalid")
    if not isinstance(reason, str) or not reason.strip():
        raise RecordError("hr_followup_supersede_reason_invalid")
    now = ctx.now_local()
    conn = ctx.connection
    _begin_hr_followup_write(conn)
    try:
        _hr_operation_platform(ctx)
        row = _hr_followup_for_update(conn, decision_id)
        changed = _followup_transition(conn, row, result="superseded", now=now, audit={"reason": reason})
        conn.commit()
        return changed
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("hr_followup_record_failed") from error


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
    _begin_hr_followup_write(conn)
    try:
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
                    conn.commit()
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
        conn.commit()
        return decision_id, True
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("hr_followup_record_failed") from error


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
    _begin_hr_followup_write(conn)
    try:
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
                conn.commit()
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
            stored = conn.execute("SELECT * FROM hr_messages WHERE message_key = ?", (evidence.message_key,)).fetchone()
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
        conn.commit()
        return True
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("hr_followup_record_failed") from error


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
    _begin_hr_followup_write(conn)
    try:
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
            conn.commit()
            return True
        if (
            row["action_result"] == "not_performed"
            and payload.get("state") == "not_performed"
            and payload.get("resolution") == "confirmed_not_sent"
        ):
            conn.commit()
            return False
        raise RecordError("hr_followup_reply_not_unknown")
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("hr_followup_record_failed") from error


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
    _begin_hr_followup_write(conn)
    try:
        _hr_operation_platform(ctx)
        closed = _close_followups_after_reply(
            conn, conversation_key, outbound_observed_at, outbound_message_key, 0,
            ctx.now_local(), reconciled=True,
        )
        conn.commit()
        return closed
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("hr_followup_record_failed") from error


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


def pending_hr_followup_count(conn: sqlite3.Connection) -> int:
    """统计仍处于 pending 的 HR 人工待办，不读取或返回待办正文。"""

    return int(conn.execute(
        """SELECT COUNT(*) FROM workflow_decisions AS wd JOIN operation_records AS op
             ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.workflow_id = ? AND wd.decision_type = 'hr_followup'
             AND wd.subject_type = 'message' AND wd.action_result = 'pending'""",
        (HR_WORKFLOW_ID, HR_WORKFLOW_ID),
    ).fetchone()[0])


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
) -> tuple[int, bool]:
    """绑定消息键并预留发送意图；inflight/unknown/sent 绝不新建可执行重放。"""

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
        same_snippet = ctx.connection.execute(
            """SELECT wd.*, op.workflow_id AS operation_workflow_id FROM workflow_decisions AS wd
               JOIN operation_records AS op ON op.operation_id = wd.operation_id
               WHERE op.workflow_id = ? AND wd.workflow_id = ? AND wd.decision_type = 'hr_reply'
                 AND wd.subject_type = 'message'""",
            (HR_WORKFLOW_ID, HR_WORKFLOW_ID),
        ).fetchall()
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
            if prior_payload.get("state") in {"inflight", "unknown", "sent"}:
                raise RecordError("hr_reply_snippet_unresolved")
            if prior["action_result"] in {"pending", "unknown", "performed"}:
                raise RecordError("hr_reply_record_state_conflict")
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


def unresolved_hr_replies(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """列出跨 operation 未决回复，保留 unknown/inflight 供人工核对且不重放。"""

    rows = conn.execute(
        """SELECT wd.id AS decision_id, wd.operation_id, wd.subject_key AS message_key,
                  wd.action_result, wd.decision_value
           FROM workflow_decisions AS wd JOIN operation_records AS op
             ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.workflow_id = ? AND wd.decision_type = 'hr_reply'
             AND wd.subject_type = 'message' AND wd.action_result IN ('pending', 'unknown')
           ORDER BY wd.created_at, wd.id""",
        (HR_WORKFLOW_ID, HR_WORKFLOW_ID),
    ).fetchall()
    return [dict(row) for row in rows]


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


def pending_operation_ids(conn: sqlite3.Connection) -> list[str]:
    """找出崩溃后尚无终态的职位批次运行。"""

    return [row[0] for row in conn.execute(
        "SELECT operation_id FROM operation_records WHERE workflow_id = ? AND final_status IS NULL",
        (WORKFLOW_ID,),
    )]


def unresolved_job_decisions(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """找出跨运行未核对的沟通/发送决定，避免自动重做外部动作。"""

    pending = conn.execute(
        """SELECT wd.operation_id, wd.subject_key, wd.decision_type
           FROM workflow_decisions AS wd
           JOIN operation_records AS op ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.action_result IN ('pending', 'unknown')""",
        (WORKFLOW_ID,),
    ).fetchall()
    rows = [dict(row) for row in pending]
    unfinished = conn.execute(
        """SELECT wd.operation_id, wd.subject_key, wd.decision_type
           FROM workflow_decisions AS wd
           JOIN operation_records AS op ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.decision_type IN ('conversation_start', 'send_text')
             AND wd.action_result = 'performed'
             AND NOT EXISTS (
                 SELECT 1 FROM workflow_decisions AS done
                 WHERE done.operation_id = wd.operation_id
                   AND done.subject_type = wd.subject_type
                   AND done.subject_key = wd.subject_key
                   AND (done.decision_type = 'job_completed' OR
                        (wd.decision_type = 'conversation_start'
                         AND done.decision_type = 'conversation_resume_no_send'))
                   AND done.action_result = 'performed'
             )""",
        (WORKFLOW_ID,),
    ).fetchall()
    rows.extend(dict(row) for row in unfinished)
    return rows


def completed_at_local_day(conn: sqlite3.Connection, now: datetime | None = None) -> int:
    """统计本机当前自然日内已核实完成的职位沟通数。"""

    moment = now or now_local()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=LOCAL_TZ)
    count = 0
    rows = conn.execute(
        """SELECT action_at FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = 'job_completed' AND action_result = 'performed'
             AND action_taken = 1 AND action_at IS NOT NULL""",
        (WORKFLOW_ID,),
    ).fetchall()
    for (value,) in rows:
        try:
            recorded = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if recorded.astimezone(LOCAL_TZ).date() == moment.date():
                count += 1
        except (AttributeError, ValueError):
            continue
    return count


def cooldown_remaining_seconds(
    conn: sqlite3.Connection,
    cooldown_minutes: int,
    now: datetime | None = None,
) -> int:
    """以已完成职位的批次完成/安全停止时刻计算剩余冷却。"""

    moment = now or now_local()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=LOCAL_TZ)
    rows = conn.execute(
        """SELECT operation_id, ended_at, final_reason FROM operation_records
           WHERE workflow_id = ? AND (final_status = 'completed'
             OR (final_status = 'closed' AND final_reason = 'time_budget_reached'))
             AND ended_at IS NOT NULL ORDER BY ended_at DESC""",
        (WORKFLOW_ID,),
    ).fetchall()
    for operation_id, ended_at, reason in rows:
        if reason == "no_more_jobs":
            continue
        count = conn.execute(
            """SELECT COUNT(*) FROM workflow_decisions
               WHERE operation_id = ? AND decision_type = 'job_completed'
                 AND action_result = 'performed'""",
            (operation_id,),
        ).fetchone()[0]
        if not count:
            continue
        try:
            end = datetime.fromisoformat(ended_at.replace("Z", "+00:00")).astimezone(LOCAL_TZ)
        except (AttributeError, ValueError):
            continue
        remaining = (end + timedelta(minutes=cooldown_minutes) - moment).total_seconds()
        return max(0, int(remaining + 0.999))
    return 0


def _resolve_job_id(
    conn: sqlite3.Connection,
    summary: object,
    operation_id: str,
    now: str,
) -> tuple[int, bool]:
    """按平台 ID、已保存列表别名或可见身份复用职位，不合并不同招聘者。"""

    values = _identity_payload(summary)
    ref = getattr(summary, "ref")
    stable_id = getattr(ref, "stable_id", None)
    if not values["title"] or not values["company"]:
        raise RecordError("job_identity_unavailable")
    candidates: list[sqlite3.Row] = []
    if stable_id:
        candidates = conn.execute(
            "SELECT * FROM jobs WHERE platform = 'boss' AND dedupe_key = ?",
            (f"boss:platform:{stable_id}",),
        ).fetchall()
        if len(candidates) > 1:
            raise RecordError("job_identity_ambiguous")
    if not candidates:
        alias_rows = conn.execute(
            """SELECT j.*, a.alias_key, a.listing_title, a.listing_company
               FROM job_listing_aliases AS a JOIN jobs AS j ON j.id = a.job_id
               WHERE a.platform = 'boss'"""
        ).fetchall()
        matching_aliases = [
            row for row in alias_rows
            if _normalized(row["listing_title"]) == _normalized(values["title"])
            and _normalized(row["listing_company"]) == _normalized(values["company"])
        ]
        if stable_id:
            stable_key = f"boss:platform:{stable_id}"
            matching_aliases = [
                row for row in matching_aliases
                if not str(row["dedupe_key"]).startswith("boss:platform:")
                or row["dedupe_key"] == stable_key
            ]
        if matching_aliases:
            recruiter = _normalized(values["recruiter"])
            compatible: dict[int, sqlite3.Row] = {}
            for row in matching_aliases:
                stored_recruiter = _normalized(row["recruiter"])
                if recruiter and stored_recruiter != recruiter:
                    continue
                compatible[int(row["id"])] = row
            candidates = list(compatible.values())
            if not candidates and recruiter and any(
                _normalized(row["recruiter"]) is None for row in matching_aliases
            ):
                raise RecordError("job_identity_ambiguous")
            if len(candidates) > 1:
                raise RecordError("job_identity_ambiguous")
        elif not stable_id:
            same_title_company = [
                row for row in conn.execute("SELECT * FROM jobs WHERE platform = 'boss'").fetchall()
                if _normalized(row["title"]) == _normalized(values["title"])
                and _normalized(row["company"]) == _normalized(values["company"])
            ]
            recruiter = _normalized(values["recruiter"])
            if recruiter:
                candidates = [row for row in same_title_company
                              if _normalized(row["recruiter"]) == recruiter]
            elif len(same_title_company) == 1:
                # 缺失招聘者字段时，唯一已存同职位仍是可用的身份事实。
                candidates = same_title_company
            elif len(same_title_company) > 1:
                raise RecordError("job_identity_ambiguous")
        if len(candidates) > 1:
            raise RecordError("job_identity_ambiguous")
        if candidates and values["recruiter"]:
            stored_recruiter = _normalized(candidates[0]["recruiter"])
            if stored_recruiter and stored_recruiter != _normalized(values["recruiter"]):
                raise RecordError("job_recruiter_mismatch")
    if candidates:
        job_id = int(candidates[0]["id"])
        conn.execute(
            """UPDATE jobs SET last_seen_at = ?,
               salary = COALESCE(?, salary), location = COALESCE(?, location),
               recruiter = COALESCE(?, recruiter), updated_at = ? WHERE id = ?""",
            (now, values["salary"], values["location"], values["recruiter"], now, job_id),
        )
        return job_id, False

    identity_key = _identity_key(values)
    dedupe_key = f"boss:platform:{stable_id}" if stable_id else f"boss:identity:{identity_key}"
    job = Job(
        dedupe_key=dedupe_key,
        platform="boss",
        title=values["title"],
        company=values["company"],
        salary=values["salary"],
        location=values["location"],
        recruiter=values["recruiter"],
        first_seen_at=now,
        last_seen_at=now,
    )
    try:
        return int(insert_model(conn, job)), True
    except sqlite3.IntegrityError as error:
        conflict_codes = {
            sqlite3.SQLITE_CONSTRAINT_UNIQUE,
            sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY,
        }
        reason = "job_identity_conflict" if error.sqlite_errorcode in conflict_codes else "job_save_failed"
        raise RecordError(reason) from error


def save_job_discovery(
    ctx: RunContext,
    summary: object,
    discovered_jobs: dict[str, int],
) -> tuple[int, bool]:
    """在打开详情前持久化职位摘要、别名和本次运行发现记录。"""

    values = _identity_payload(summary)
    ref = getattr(summary, "ref")
    stable_id = getattr(ref, "stable_id", None)
    identity = f"id:{stable_id}" if stable_id else f"identity:{_identity_key(values)}"
    if identity in discovered_jobs:
        return discovered_jobs[identity], False
    now = ctx.now_local()
    with transaction(ctx.connection):
        job_id, inserted = _resolve_job_id(ctx.connection, summary, ctx.operation_id, now)
        alias_key = _listing_alias_key(values, stable_id)
        alias = ctx.connection.execute(
            "SELECT job_id FROM job_listing_aliases WHERE alias_key = ?", (alias_key,)
        ).fetchone()
        if alias is not None and int(alias[0]) != job_id:
            raise RecordError("job_alias_conflict")
        if alias is None:
            # 招聘者或稳定 ID 由空变有时键随之变化，但仍是同一职位同一列表身份：
            # 迁移既有别名行的键，不为其新增第二行。
            reusable = next(
                (row for row in ctx.connection.execute(
                    "SELECT alias_key, listing_title, listing_company "
                    "FROM job_listing_aliases WHERE job_id = ? AND platform = 'boss' "
                    "ORDER BY created_at, alias_key",
                    (job_id,),
                ) if _normalized(row["listing_title"]) == _normalized(values["title"])
                and _normalized(row["listing_company"]) == _normalized(values["company"])),
                None,
            )
            if reusable is None:
                insert_model(ctx.connection, JobListingAlias(
                    alias_key=alias_key,
                    listing_title=values["title"],
                    listing_company=values["company"],
                    platform="boss",
                    job_id=job_id,
                    created_at=now,
                    updated_at=now,
                ))
            else:
                ctx.connection.execute(
                    "UPDATE job_listing_aliases SET alias_key = ?, updated_at = ? WHERE alias_key = ?",
                    (alias_key, now, reusable["alias_key"]),
                )
        else:
            ctx.connection.execute(
                "UPDATE job_listing_aliases SET updated_at = ? WHERE alias_key = ?",
                (now, alias_key),
            )
        discovery = ctx.connection.execute(
            "SELECT 1 FROM job_discoveries WHERE job_id = ? AND operation_id = ?",
            (job_id, ctx.operation_id),
        ).fetchone()
        if discovery is None:
            insert_model(ctx.connection, JobDiscovery(
                job_id=job_id,
                operation_id=ctx.operation_id,
                discovered_at=now,
                source="new_notice",
            ))
    discovered_jobs[identity] = job_id
    return job_id, inserted


def save_job_detail(
    ctx: RunContext,
    job_id: int,
    detail: object,
) -> None:
    """把已核验详情写回职位记录，提交失败时调用方不得继续沟通。"""

    ref = getattr(detail, "ref")
    now = ctx.now_local()
    with transaction(ctx.connection):
        result = ctx.connection.execute(
            """UPDATE jobs SET title = ?, company = ?, salary = ?, location = ?, recruiter = ?,
               detail_text = ?, last_opened_at = ?, last_seen_at = ?, updated_at = ?
               WHERE id = ? AND platform = 'boss'""",
            (
                ref.title, ref.company, detail.salary, detail.location, ref.recruiter,
                detail.description, now, now, now, job_id,
            ),
        )
        if result.rowcount != 1:
            raise RecordError("job_detail_save_failed")


def job_decision_state(conn: sqlite3.Connection, job_id: int) -> str:
    """区分已完成、待核对和仅保存过但尚未沟通的职位。"""

    subject = str(job_id)
    rows = conn.execute(
        """SELECT decision_type, action_result FROM workflow_decisions
           WHERE workflow_id = ? AND subject_type = 'job' AND subject_key = ? AND decision_type IN
             ('conversation_start', 'send_text', 'job_completed')""",
        (WORKFLOW_ID, subject),
    ).fetchall()
    if any(row[0] == "job_completed" and row[1] == "performed" for row in rows):
        return "completed"
    if any(row[1] in {"pending", "unknown", "performed"} for row in rows):
        return "needs_reconciliation"
    return "not_contacted"


def create_decision(
    ctx: RunContext,
    job_id: int,
    decision_type: str,
    decision_value: str,
) -> int:
    """在沟通或发送前先持久化对应职位的待执行意图。"""

    now = ctx.now_local()
    with transaction(ctx.connection):
        decision = WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=WORKFLOW_ID,
            decision_type=decision_type,
            subject_type="job",
            subject_key=str(job_id),
            decision_value=decision_value,
            authorized=True,
            authorization_source=ctx.authorization_source("job_send", True),
            authorization_note="user_requested_new_job_batch",
            action_taken=False,
            action_result="pending",
            created_at=now,
            updated_at=now,
        )
        return int(insert_model(ctx.connection, decision))


def finish_decision(
    ctx: RunContext,
    decision_id: int,
    result: str,
    *,
    action_taken: bool,
    device_operation_id: str | None = None,
    device_trace: dict[str, Any] | None = None,
) -> None:
    """写入动作实际结果；pending 或 unknown 永不伪装成未执行。

    ``device_operation_id`` 与 ``device_trace`` 仅在调用方提供时写入决策 JSON 的
    顶层，缺省时不写该键，也从不写 null。
    """

    if device_trace is not None and not isinstance(device_trace, dict):
        raise RecordError("decision_device_trace_invalid")
    now = ctx.now_local()
    with transaction(ctx.connection):
        row = ctx.connection.execute(
            """SELECT decision_value FROM workflow_decisions WHERE id = ? AND operation_id = ?""",
            (decision_id, ctx.operation_id),
        ).fetchone()
        if row is None:
            raise RecordError("decision_update_failed")
        if device_operation_id is not None or device_trace is not None:
            try:
                value = _decode_record_json(row["decision_value"])
            except RecordError:
                value = None
            if value is None:
                original = row["decision_value"]
                value = {
                    "version": _HR_RECORD_VERSION,
                    "original": original if isinstance(original, str) else None,
                }
            if device_operation_id is not None:
                value["device_operation_id"] = device_operation_id
            if device_trace is not None:
                value["device_trace"] = dict(device_trace)
            encoded = _record_json(value)
        else:
            encoded = row["decision_value"]
        cursor = ctx.connection.execute(
            """UPDATE workflow_decisions SET action_taken = ?, action_result = ?,
               action_at = ?, updated_at = ?, decision_value = ? WHERE id = ? AND operation_id = ?""",
            (int(action_taken), result, now, now, encoded,
             decision_id, ctx.operation_id),
        )
        if cursor.rowcount != 1:
            raise RecordError("decision_update_failed")


def save_conversation_start(
    ctx: RunContext,
    job_id: int,
    start_result: object,
) -> str:
    """登记或更新新职位沟通会话，并返回其稳定会话键。"""

    ref = start_result.ref
    if not _conversation_key_text(ref.contact):
        raise RecordError("conversation_contact_unavailable")
    now = ctx.now_local()
    contact = _conversation_key_text(ref.contact)
    company = _conversation_key_text(ref.company)
    job_text = _conversation_key_text(ref.job)
    conversation_key = (
        _contact_conversation_key(company, contact) if company
        else _job_conversation_key(contact, job_text) if job_text
        else _preview_conversation_key(contact, ref.message_id)
    )
    with transaction(ctx.connection):
        candidates = ctx.connection.execute(
            """SELECT * FROM hr_conversations
               WHERE platform = 'boss' AND conversation_key = ?""",
            (conversation_key,),
        ).fetchall()
        if not candidates:
            observed = ctx.connection.execute(
                "SELECT * FROM hr_conversations WHERE platform = 'boss'"
            ).fetchall()
            candidates = [
                row for row in observed
                if _normalized(row["contact_name"]) == _normalized(ref.contact)
                and (
                    (company and _normalized(row["company"]) == _normalized(company))
                    or (
                        not company and job_text
                        and not _normalized(row["company"])
                        and _normalized(row["position"]) == _normalized(job_text)
                    )
                )
            ]
        if len(candidates) > 1:
            raise RecordError("conversation_identity_ambiguous")
        existing = candidates[0] if candidates else None
        if existing is not None:
            conversation_key = str(existing["conversation_key"])
            ctx.connection.execute(
                """UPDATE hr_conversations SET company = COALESCE(?, company), position = COALESCE(?, position),
                   updated_at = ? WHERE conversation_key = ?""",
                (ref.company, ref.job, now, conversation_key),
            )
        else:
            insert_model(ctx.connection, HRConversation(
                conversation_key=conversation_key,
                platform="boss",
                contact_name=ref.contact,
                company=ref.company,
                position=ref.job,
                job_id=job_id,
                created_at=now,
                updated_at=now,
            ))
    return conversation_key


def cleanup_unconfirmed_observations(
    ctx: RunContext, job_id: int, conversation_key: str, *, backup_path: str,
) -> dict[str, object]:
    """授权备份后事务清理未确认候选和同职位重复发现，审计且不改运行/冷却记录。"""
    conn = ctx.connection
    now = ctx.now_local()
    with transaction(conn):
        conversation = conn.execute(
            "SELECT job_id FROM hr_conversations WHERE conversation_key=? AND platform='boss'",
            (conversation_key,),
        ).fetchone()
        if not backup_path or conversation is None or conversation['job_id'] != job_id:
            raise RecordError('cleanup_target_unverified')
        candidates = conn.execute(
            """SELECT id,message_type FROM hr_messages WHERE conversation_key=? AND platform='boss'
               AND direction='unknown' AND classification IN
               ('unconfirmed_view_candidate','visible_at_conversation_start') ORDER BY id""",
            (conversation_key,),
        ).fetchall()
        discoveries = conn.execute(
            'SELECT id FROM job_discoveries WHERE job_id=? ORDER BY discovered_at,id', (job_id,),
        ).fetchall()
        candidate_ids = [row['id'] for row in candidates]
        duplicate_ids = [row['id'] for row in discoveries[1:]]
        type_counts: dict[str, int] = {}
        for row in candidates:
            type_counts[row['message_type']] = type_counts.get(row['message_type'], 0) + 1
        audit = {
            'reason':'user_requested_remove_unconfirmed_view_candidates_and_duplicate_discoveries',
            'backup_path':backup_path, 'deleted_message_ids':candidate_ids,
            'deleted_messages':len(candidate_ids), 'deleted_messages_by_type':type_counts,
            'retained_discovery_id':discoveries[0]['id'] if discoveries else None,
            'deleted_discovery_ids':duplicate_ids, 'deleted_discoveries':len(duplicate_ids),
        }
        for message_id in candidate_ids:
            conn.execute('DELETE FROM hr_messages WHERE id=?', (message_id,))
        for discovery_id in duplicate_ids:
            conn.execute('DELETE FROM job_discoveries WHERE id=?', (discovery_id,))
        insert_model(conn, WorkflowDecision(
            operation_id=ctx.operation_id, workflow_id=WORKFLOW_ID,
            decision_type='unconfirmed_observation_cleanup', subject_type='conversation', subject_key=conversation_key,
            decision_value=json.dumps(audit), authorized=True, authorization_source="user_explicit",
            authorization_note='user_requested_official_database_cleanup_after_backup',
            action_taken=bool(candidate_ids or duplicate_ids), action_result='performed',
            action_at=now, created_at=now, updated_at=now,
        ))
    return audit


def reconcile_unsent_conversation(ctx: RunContext, previous_operation_id: str, job_id: int) -> dict[str, int]:
    """审计已沟通但明确未发送的续接；保留候选/重复发现原记录和沟通事实。"""
    conn = ctx.connection
    now = ctx.now_local()
    with transaction(conn):
        rows = conn.execute("SELECT * FROM workflow_decisions WHERE operation_id = ? AND subject_type = 'job' AND subject_key = ?",
                            (previous_operation_id, str(job_id))).fetchall()
        sends = [row for row in rows if row['decision_type'] == 'send_text']
        if (not sends or any(row['action_result'] != 'failed' or row['action_taken'] for row in sends)
                or any(row['action_result'] in {'unknown', 'pending'} for row in rows)
                or not any(row['decision_type'] == 'conversation_start' and row['action_result'] == 'performed' for row in rows)):
            raise RecordError('unsent_reconciliation_unproven')
        candidates = conn.execute("""UPDATE hr_messages SET classification = 'unconfirmed_view_candidate',
            reason_code = 'audited_unconfirmed_direction', updated_at = ? WHERE direction = 'unknown'
            AND classification = 'visible_at_conversation_start' AND conversation_key IN
            (SELECT conversation_key FROM hr_conversations WHERE job_id = ?)""", (now, job_id)).rowcount
        discoveries = [row[0] for row in conn.execute('SELECT id FROM job_discoveries WHERE job_id = ? ORDER BY id', (job_id,))]
        audit = {'unconfirmed_candidates': candidates, 'canonical_discovery_id': discoveries[0] if discoveries else None,
                 'duplicate_observation_ids': discoveries[1:], 'continued_in_operation': ctx.operation_id,
                 'send_effect': False, 'contact_effect': True}
        insert_model(conn, WorkflowDecision(
            operation_id=previous_operation_id, workflow_id=WORKFLOW_ID,
            decision_type='conversation_resume_no_send', subject_type='job', subject_key=str(job_id),
            decision_value=json.dumps(audit), authorized=True, authorization_source="user_explicit",
            authorization_note='user_authorized_current_chat_resume_and_audit',
            action_taken=False, action_result='performed', action_at=now, created_at=now, updated_at=now))
    return {'unconfirmed_candidates': candidates, 'duplicate_observations': max(0, len(discoveries)-1)}


def reconcile_input_only_attempt(ctx: RunContext, previous_operation_id: str, job_id: int, evidence_path: str) -> None:
    """用户核实旧trace未点发送后审计收尾输入未知，原unknown及证据保留在审计决定。"""
    conn = ctx.connection
    now = ctx.now_local()
    with transaction(conn):
        operation = conn.execute('SELECT * FROM operation_records WHERE operation_id = ?', (previous_operation_id,)).fetchone()
        rows = conn.execute("SELECT * FROM workflow_decisions WHERE operation_id=? AND subject_type='job' AND subject_key=? AND decision_type='send_text'",
                            (previous_operation_id, str(job_id))).fetchall()
        if (not evidence_path or operation is None or operation['workflow_id'] != WORKFLOW_ID or operation['final_reason'] != 'input_text_unconfirmed'
                or operation['final_status'] != 'paused' or len(rows) != 1 or rows[0]['action_result'] != 'unknown'):
            raise RecordError('input_only_reconciliation_unproven')
        row = rows[0]
        insert_model(conn, WorkflowDecision(
            operation_id=previous_operation_id, workflow_id=WORKFLOW_ID, decision_type='input_attempt_audit',
            subject_type='job', subject_key=str(job_id),
            decision_value=json.dumps({'original_decision_id':row['id'], 'original_action_result':row['action_result'],
                                       'original_action_taken':row['action_taken'], 'evidence':evidence_path,
                                       'send_dispatched':False, 'resumed_in':ctx.operation_id}),
            authorized=True, authorization_source="user_explicit",
            authorization_note='user_verified_no_send_and_authorized_current_chat_input_retry',
            action_taken=False, action_result='performed', action_at=now, created_at=now, updated_at=now))
        conn.execute("UPDATE workflow_decisions SET action_result='failed',action_taken=0,updated_at=? WHERE id=?",(now,row['id']))
        conn.execute("""UPDATE operation_records SET final_status='completed',final_reason='audited_input_only_no_send',ended_at=?,
                     action_count=(SELECT COUNT(*) FROM workflow_decisions WHERE operation_id=? AND action_taken=1),
                     decisions_count=(SELECT COUNT(*) FROM workflow_decisions WHERE operation_id=?) WHERE operation_id=?""",
                     (now,previous_operation_id,previous_operation_id,previous_operation_id))


def save_sent_greeting(
    ctx: RunContext,
    job_id: int,
    conversation_key: str,
    greeting: str,
    send_decision_id: int,
) -> None:
    """原子记录已核验发送结果和职位批次完成事实，不保存招呼消息行。"""

    now = ctx.now_local()
    with transaction(ctx.connection):
        cursor = ctx.connection.execute(
            """UPDATE workflow_decisions SET action_taken = 1, action_result = 'performed',
               action_at = ?, updated_at = ? WHERE id = ? AND operation_id = ?
                 AND decision_type = 'send_text' AND action_result = 'pending'""",
            (now, now, send_decision_id, ctx.operation_id),
        )
        if cursor.rowcount != 1:
            raise RecordError("send_decision_update_failed")
        insert_model(ctx.connection, WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=WORKFLOW_ID,
            decision_type="job_completed",
            subject_type="job",
            subject_key=str(job_id),
            decision_value="verified_outbound_message",
            authorized=True,
            authorization_source=ctx.authorization_source("job_send", True),
            authorization_note="user_requested_new_job_batch",
            action_taken=True,
            action_result="performed",
            action_at=now,
            created_at=now,
            updated_at=now,
        ))
        updated = ctx.connection.execute(
            """UPDATE jobs SET continue_clicked_at = ?, communication_note = ?, updated_at = ?
               WHERE id = ? AND platform = 'boss'""",
            (now, "conversation_and_greeting_verified", now, job_id),
        )
        if updated.rowcount != 1:
            raise RecordError("job_completion_update_failed")
        conversation = ctx.connection.execute(
            """UPDATE hr_conversations SET updated_at = ?
               WHERE conversation_key = ? AND platform = 'boss'""",
            (now, conversation_key),
        )
        if conversation.rowcount != 1:
            raise RecordError("conversation_completion_update_failed")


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
