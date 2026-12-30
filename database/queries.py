"""SQLite connection, transaction, CRUD, and reporting queries for job-agent."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from .models import (
    HRConversation,
    HRMessage,
    Job,
    ModelMixin,
    OperationRecord,
    WorkflowDecision,
    now_local_iso,
)


SCHEMA_PATH = Path(__file__).with_name("schema.sql")

INBOX_STATUSES = frozenset({
    "needs_review", "holding_sent", "auto_replied", "no_reply", "reconcile",
    "missing", "ambiguous", "unverified", "closed", "superseded",
})
_INBOX_REVIEW_STATUSES = frozenset({
    "needs_review", "holding_sent", "reconcile", "missing", "ambiguous",
})
_INBOX_DECISION_WORKFLOW = "unread_hr"


class InboxQueryError(ValueError):
    """Expose a stable reason code for invalid inbox queries or failed reads."""

    def __init__(self, reason: str) -> None:
        """Store the public reason code without including database content."""
        self.reason = reason
        super().__init__(reason)


def open_db(
    path: str | Path = ":memory:",
    *,
    initialize: bool = True,
    create: bool = True,
    timeout: float = 5.0,
) -> sqlite3.Connection:
    """Open a SQLite database with row mappings and foreign-key enforcement.

    ``initialize`` executes this module's schema when true. ``create=False``
    opens an existing file through SQLite's ``mode=rw`` URI and fails if it is
    missing, instead of silently creating a new database.
    """
    if not create and str(path) != ":memory:":
        database_uri = f"{Path(path).resolve().as_uri()}?mode=rw"
        conn = sqlite3.connect(database_uri, uri=True, timeout=timeout)
    else:
        conn = sqlite3.connect(str(path), timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if initialize:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Commit a block of writes, rolling back automatically on an exception."""
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()


# A descriptive alias used by callers that prefer an explicit database prefix.
db_transaction = transaction


def _row_dict(row: sqlite3.Row | Mapping[str, Any]) -> dict[str, Any]:
    """Convert a SQLite row or mapping into a plain dictionary."""
    return dict(row)


def _rows(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    """Execute a read query and return all rows as dictionaries."""
    return [_row_dict(row) for row in conn.execute(sql, params).fetchall()]


def _write_values(model: ModelMixin) -> tuple[list[str], list[Any]]:
    """Extract insertable model columns, filling standard timestamps and omitting unset values."""
    data = model.as_dict()
    now = now_local_iso()
    columns: list[str] = []
    values: list[Any] = []
    for column, value in data.items():
        if column == model.PRIMARY_KEY and value is None:
            continue
        if value is None:
            # 旧库仍可能保留 CURRENT_TIMESTAMP 默认值，标准时间戳由应用显式写入。
            if column in {"created_at", "updated_at"}:
                value = now
            else:
                continue
        if column in model.BOOL_FIELDS:
            value = int(bool(value))
        columns.append(column)
        values.append(value)
    return columns, values


def insert_model(conn: sqlite3.Connection, model: ModelMixin) -> Any:
    """Insert a dataclass model and return its primary-key value."""
    columns, values = _write_values(model)
    if not columns:
        raise ValueError("model has no values to insert")
    table = model.TABLE_NAME
    placeholders = ", ".join("?" for _ in columns)
    column_sql = ", ".join(columns)
    cursor = conn.execute(
        f"INSERT INTO {table} ({column_sql}) VALUES ({placeholders})", values
    )
    if model.PRIMARY_KEY == "id" and getattr(model, "id", None) is None:
        setattr(model, "id", cursor.lastrowid)
    return getattr(model, model.PRIMARY_KEY)


def update_model(conn: sqlite3.Connection, model: ModelMixin) -> int:
    """Update all model columns for an existing primary-key value."""
    key = getattr(model, model.PRIMARY_KEY)
    if key is None:
        raise ValueError(f"{model.TABLE_NAME} model has no primary key")
    data = model.as_dict()
    assignments: list[str] = []
    values: list[Any] = []
    for column, value in data.items():
        if column == model.PRIMARY_KEY:
            continue
        if column in model.BOOL_FIELDS:
            value = int(bool(value)) if value is not None else None
        assignments.append(f"{column} = ?")
        values.append(value)
    values.append(key)
    result = conn.execute(
        f"UPDATE {model.TABLE_NAME} SET {', '.join(assignments)} WHERE {model.PRIMARY_KEY} = ?",
        values,
    )
    return result.rowcount


def delete_model(conn: sqlite3.Connection, model: ModelMixin) -> int:
    """Delete a model by its primary key and return the affected row count."""
    key = getattr(model, model.PRIMARY_KEY)
    if key is None:
        raise ValueError(f"{model.TABLE_NAME} model has no primary key")
    result = conn.execute(
        f"DELETE FROM {model.TABLE_NAME} WHERE {model.PRIMARY_KEY} = ?", (key,)
    )
    return result.rowcount


def insert_job(conn: sqlite3.Connection, job: Job) -> int:
    """Insert a job and return its generated integer ID."""
    return int(insert_model(conn, job))


def insert_conversation(conn: sqlite3.Connection, conversation: HRConversation) -> str:
    """Insert an HR conversation and return its stable key."""
    return str(insert_model(conn, conversation))


def insert_message(conn: sqlite3.Connection, message: HRMessage) -> int:
    """Insert an HR message and return its generated integer ID."""
    return int(insert_model(conn, message))


def insert_operation(conn: sqlite3.Connection, operation: OperationRecord) -> str:
    """Insert an operation record and return its operation ID."""
    return str(insert_model(conn, operation))


def insert_decision(conn: sqlite3.Connection, decision: WorkflowDecision) -> int:
    """Insert a workflow decision and return its generated integer ID."""
    return int(insert_model(conn, decision))


_JOB_FILTER_COLUMNS = {
    "id",
    "dedupe_key",
    "platform",
    "title",
    "company",
    "location",
}


def list_jobs(
    conn: sqlite3.Connection,
    filters: Mapping[str, Any] | None = None,
    *,
    limit: int | None = None,
    offset: int = 0,
    order_by: str = "last_seen_at DESC",
    **filter_kwargs: Any,
) -> list[dict[str, Any]]:
    """List jobs using exact filters and a small set of safe text searches.

    Supported special filters are ``title_contains``, ``company_contains``,
    and ``location_contains``. Other filter keys must be known job columns.
    """
    combined: dict[str, Any] = dict(filters or {})
    combined.update(filter_kwargs)
    clauses: list[str] = []
    params: list[Any] = []
    for key, value in combined.items():
        if value is None:
            continue
        if key in {"title_contains", "company_contains", "location_contains"}:
            column = key.removesuffix("_contains")
            clauses.append(f"{column} LIKE ?")
            params.append(f"%{value}%")
            continue
        if key not in _JOB_FILTER_COLUMNS:
            raise ValueError(f"unsupported job filter: {key}")
        clauses.append(f"{key} = ?")
        params.append(value)

    allowed_order = {
        "id",
        "first_seen_at",
        "last_seen_at",
        "updated_at",
        "company",
        "title",
    }
    order_column, _, direction = order_by.partition(" ")
    if order_column not in allowed_order or direction.upper() not in {"", "ASC", "DESC"}:
        raise ValueError(f"unsupported order_by: {order_by}")
    sql = "SELECT * FROM jobs"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += f" ORDER BY {order_column} {direction.upper() or 'ASC'}"
    if limit is not None:
        if limit < 0 or offset < 0:
            raise ValueError("limit and offset must be non-negative")
        sql += " LIMIT ? OFFSET ?"
        params.extend((limit, offset))
    return _rows(conn, sql, params)


def get_operation_summary(
    conn: sqlite3.Connection, operation_id: str
) -> dict[str, Any] | None:
    """Return one operation summary, or ``None`` when the operation is unknown."""
    row = conn.execute(
        "SELECT * FROM vw_operation_summary WHERE operation_id = ?", (operation_id,)
    ).fetchone()
    return None if row is None else _row_dict(row)


def query_operation_summary(
    conn: sqlite3.Connection, operation_id: str
) -> dict[str, Any] | None:
    """Query the operation-summary view through an explicit view API."""
    return get_operation_summary(conn, operation_id)


def _inbox_decode(value: str | None) -> dict[str, Any]:
    """Decode a decision payload into a mapping, treating malformed data as empty."""
    if not value:
        return {}
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _inbox_clean(value: Any) -> str | None:
    """Normalize optional identity strings using the repository's key convention."""
    if not isinstance(value, str):
        return None
    cleaned = re.sub(r"\s+", " ", value.strip())
    return cleaned or None


def _inbox_error(reason: str, error: Exception) -> InboxQueryError:
    """Build a content-free public query error from an internal failure."""
    return InboxQueryError(reason)


def _inbox_followups(conn: sqlite3.Connection, conversation_key: str) -> list[dict[str, Any]]:
    """Load followup decisions for one conversation with their target-message times."""
    rows = conn.execute(
        """SELECT wd.id, wd.subject_key, wd.decision_value, wd.authorized,
                  wd.authorization_note, wd.action_taken, wd.action_result,
                  wd.action_at, wd.created_at, wd.updated_at,
                  m.observed_at AS target_observed_at, m.id AS target_message_id
           FROM workflow_decisions AS wd
           JOIN operation_records AS op ON op.operation_id = wd.operation_id
           LEFT JOIN hr_messages AS m
             ON m.message_key = wd.subject_key AND m.conversation_key = ?
           WHERE op.workflow_id = ? AND wd.workflow_id = ?
             AND wd.decision_type = 'hr_followup'
             AND wd.subject_type = 'message' AND m.message_key IS NOT NULL
           ORDER BY COALESCE(m.observed_at, '') ASC, wd.id ASC""",
        (conversation_key, _INBOX_DECISION_WORKFLOW, _INBOX_DECISION_WORKFLOW),
    ).fetchall()
    result = []
    for row in rows:
        payload = _inbox_decode(row["decision_value"])
        result.append({
            "followup_id": int(row["id"]),
            "message_key": str(row["subject_key"]),
            "action_result": row["action_result"],
            "decision_value": payload,
            "action_taken": bool(row["action_taken"]),
            "action_at": row["action_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "target_observed_at": row["target_observed_at"],
            "target_message_id": row["target_message_id"],
            "authorized": bool(row["authorized"]),
            "authorization_note": row["authorization_note"],
        })
    return result


def has_unresolved_inbox_send(conn: sqlite3.Connection, conversation_key: str) -> bool:
    """统一核对同会话人工/自动回复和会话级图动作的未决状态。"""

    return conn.execute(
        """SELECT 1 FROM workflow_decisions AS wd WHERE
             (wd.decision_type IN ('hr_followup_reply', 'hr_reply')
              AND wd.subject_type = 'message' AND wd.action_result IN ('pending', 'unknown')
              AND wd.subject_key IN (SELECT message_key FROM hr_messages WHERE conversation_key = ?))
             OR (wd.decision_type = 'graph_action' AND wd.subject_type = 'conversation'
                 AND wd.subject_key = ? AND wd.action_result IN ('reserved', 'pending', 'unknown'))
             LIMIT 1""",
        (conversation_key, conversation_key),
    ).fetchone() is not None


def _inbox_projection(conn: sqlite3.Connection, conversation: sqlite3.Row) -> dict[str, Any]:
    """Derive one conversation's safe inbox row from its messages and decisions."""
    key = str(conversation["conversation_key"])
    messages = conn.execute(
        """SELECT id, message_key, direction, message_type, content, observed_at
           FROM hr_messages WHERE conversation_key = ? ORDER BY observed_at, id""",
        (key,),
    ).fetchall()
    inbound = [row for row in messages if row["direction"] == "inbound"]
    outbound = [row for row in messages if row["direction"] == "outbound"]
    last_inbound = inbound[-1] if inbound else None
    last_outgoing = outbound[-1] if outbound else None
    last_observed = max((row["observed_at"] for row in messages if row["observed_at"]), default=None)
    followups = _inbox_followups(conn, key)
    pending = [item for item in followups if item["action_result"] == "pending"]
    latest_followup = pending[-1] if pending else (followups[-1] if followups else None)
    target_key = latest_followup["message_key"] if latest_followup else None
    target_time = latest_followup["target_observed_at"] if latest_followup else None
    target_message_id = latest_followup.get("target_message_id") if latest_followup else None
    payload = latest_followup["decision_value"] if latest_followup else {}

    decisions = conn.execute(
        """SELECT wd.id, wd.decision_type, wd.subject_key, wd.decision_value,
                  wd.action_result, wd.action_taken, wd.created_at
           FROM workflow_decisions AS wd
           JOIN operation_records AS op ON op.operation_id = wd.operation_id
           WHERE op.workflow_id = ? AND wd.workflow_id = ?
             AND wd.subject_type = 'message' AND wd.subject_key IN
                 (SELECT message_key FROM hr_messages WHERE conversation_key = ?)
           ORDER BY wd.id""",
        (_INBOX_DECISION_WORKFLOW, _INBOX_DECISION_WORKFLOW, key),
    ).fetchall()
    parsed = [(row, _inbox_decode(row["decision_value"])) for row in decisions]
    latest_decision = next(((row, data) for row, data in reversed(parsed)
                            if row["decision_type"] == "hr_decision"), (None, {}))
    latest_parameters = latest_decision[1].get("parameters", {})
    if not isinstance(latest_parameters, dict):
        latest_parameters = {}
    waiting_sent = any(
        row["decision_type"] == "hr_reply"
        and row["action_result"] == "performed"
        and row["subject_key"] == target_key
        and isinstance(data.get("reply_text"), str)
        and data.get("outbound_message_key") in {message["message_key"] for message in outbound}
        and latest_parameters.get("response_mode") in {"human_review", "intent_and_todo_only"}
        for row, data in parsed
    )

    status = "closed"
    resolution = None
    if latest_followup and latest_followup["action_result"] == "superseded":
        status, resolution = "superseded", "superseded"
    elif latest_followup and latest_followup["action_result"] in {"answered", "dismissed"}:
        status, resolution = "closed", payload.get("resolution") or latest_followup["action_result"]
    elif pending:
        unresolved = has_unresolved_inbox_send(conn, key)
        if unresolved:
            status = "reconcile"
        else:
            verification = payload.get("verification")
            verify_status = verification.get("status") if isinstance(verification, dict) else None
            if verify_status in {"missing", "ambiguous", "unverified"}:
                status = verify_status
            else:
                sent_reply = False
                if target_time:
                    sent_reply = any(
                        row["direction"] == "outbound" and row["observed_at"]
                        and ((row["observed_at"], row["id"]) > (target_time, target_message_id)
                             if target_message_id is not None
                             else row["observed_at"] > target_time)
                        and not any(
                            drow["decision_type"] in {"hr_reply", "hr_followup_reply"}
                            and drow["action_result"] == "performed"
                            and (ddata.get("outbound_message_key") == row["message_key"]
                                 or drow["subject_key"] == row["message_key"])
                            for drow, ddata in parsed
                        )
                        for row in messages
                    )
                if sent_reply:
                    status, resolution = "closed", "answered_external"
                elif (latest_decision[0] is not None
                      and latest_parameters.get("response_mode") == "draft"
                      and any(
                          row["decision_type"] == "hr_reply"
                          and row["subject_key"] == latest_decision[0]["subject_key"]
                          and row["action_result"] == "performed"
                          for row, _ in parsed
                      )):
                    status = "auto_replied"
                else:
                    status = "holding_sent" if waiting_sent else "needs_review"
    else:
        unresolved = has_unresolved_inbox_send(conn, key)
        verification = payload.get("verification")
        verify_status = verification.get("status") if isinstance(verification, dict) else None
        if unresolved:
            status = "reconcile"
        elif verify_status in {"missing", "ambiguous", "unverified"}:
            status = verify_status
        elif (latest_decision[0] is not None
              and latest_parameters.get("response_mode") == "draft"
              and any(row["decision_type"] == "hr_reply"
                      and row["subject_key"] == latest_decision[0]["subject_key"]
                      and row["action_result"] == "performed"
                      for row, _ in parsed)):
            status = "auto_replied"
        elif latest_decision[0] is not None and latest_parameters.get("response_mode") == "none":
            status = "no_reply"

    reasons = payload.get("reason_codes", [])
    missing = payload.get("missing_fact_keys", [])
    if not isinstance(reasons, list):
        reasons = []
    if not isinstance(missing, list):
        missing = []
    item_id = target_key if pending and target_key else key
    return {
        "item_id": item_id,
        "conversation_key": key,
        "message_key": target_key,
        "followup_id": latest_followup["followup_id"] if latest_followup else None,
        "contact_name": conversation["contact_name"],
        "company": conversation["company"],
        "position": conversation["position"],
        "last_inbound_at": last_inbound["observed_at"] if last_inbound else None,
        "last_outgoing_at": last_outgoing["observed_at"] if last_outgoing else None,
        "last_observed_at": last_observed,
        "intent": payload.get("intent") or (latest_parameters.get("intent") if latest_decision[0] else None),
        "reason_codes": [item for item in reasons if isinstance(item, str)],
        "unknown_action_type": payload.get("unknown_action_type"),
        "evidence_ref": payload.get("evidence_ref"),
        "missing_fact_keys": [item for item in missing if isinstance(item, str)],
        "waiting_message_sent": bool(waiting_sent),
        "status": status,
        "resolution": resolution,
        "_latest_followup_id": latest_followup["followup_id"] if latest_followup else None,
        "_resolution": resolution,
        "_payload": payload,
        "_followups": followups,
        "_messages": messages,
        "_decisions": parsed,
    }


_UNREAD_REVIEW_DECISION_TYPE = "unread_review"


def _review_projection(row: sqlite3.Row) -> dict[str, Any]:
    """把一个 pending unread_review 决策投影为脱敏 Inbox 待审核项。

    审核项不含会话身份明文、聊天正文、证据路径或原始日志；只暴露稳定原因码、
    分类、创建时间与可由 ``inbox dismiss review:<id>`` 关闭的 item_id。
    """

    payload = _inbox_decode(row["decision_value"])
    kind = payload.get("kind") if isinstance(payload.get("kind"), str) else None
    category = payload.get("category") if isinstance(payload.get("category"), str) else None
    reason = payload.get("reason") if isinstance(payload.get("reason"), str) else None
    detail = payload.get("detail") if isinstance(payload.get("detail"), dict) else {}
    reasons: list[str] = []
    if reason:
        reasons.append(reason)
    extra_reasons = detail.get("reason_codes")
    if isinstance(extra_reasons, list):
        reasons.extend(item for item in extra_reasons if isinstance(item, str))
    created_at = row["created_at"]
    decision_id = int(row["id"])
    return {
        "item_id": f"review:{decision_id}",
        "conversation_key": None,
        "message_key": None,
        "followup_id": None,
        "contact_name": None,
        "company": None,
        "position": None,
        "last_inbound_at": None,
        "last_outgoing_at": None,
        "last_observed_at": created_at,
        "intent": kind,
        "reason_codes": reasons,
        "unknown_action_type": None,
        "evidence_ref": None,
        "missing_fact_keys": [],
        "waiting_message_sent": False,
        "status": "needs_review",
        "resolution": None,
        "review_decision_id": decision_id,
        "review_kind": kind,
        "review_category": category,
        "_operation_id": row["operation_id"],
        "_created_at": created_at,
    }


def _pending_review_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """读取所有 pending 未读审核项原始行，按创建顺序返回。"""

    return conn.execute(
        """SELECT id, operation_id, workflow_id, decision_value, created_at, updated_at
           FROM workflow_decisions
           WHERE decision_type = ? AND action_result = 'pending'
           ORDER BY created_at, id""",
        (_UNREAD_REVIEW_DECISION_TYPE,),
    ).fetchall()


def list_inbox_items(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    needs_review: bool = False,
    since: str | None = None,
    limit: int | None = None,
    operation_id: str | None = None,
) -> list[dict[str, Any]]:
    """List one safe, JSON-ready inbox projection per recorded conversation."""
    if status is not None and (not isinstance(status, str) or status not in INBOX_STATUSES):
        raise InboxQueryError("inbox_status_invalid")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
        raise InboxQueryError("inbox_limit_invalid")
    if since is not None:
        try:
            if not isinstance(since, str) or not since.strip():
                raise ValueError
            datetime.fromisoformat(since)
        except ValueError:
            raise InboxQueryError("inbox_since_invalid") from None
    if operation_id is not None and (not isinstance(operation_id, str) or not operation_id.strip()):
        raise InboxQueryError("inbox_operation_id_invalid")
    try:
        sql = """SELECT c.* FROM hr_conversations AS c
                 WHERE EXISTS (SELECT 1 FROM hr_messages AS m WHERE m.conversation_key = c.conversation_key)"""
        params: list[Any] = []
        operation_conversation_keys: set[str] | None = None
        if operation_id is not None:
            observations = conn.execute(
                """SELECT decision_type, subject_key, decision_value
                   FROM workflow_decisions WHERE operation_id = ? AND workflow_id = ?""",
                (operation_id, _INBOX_DECISION_WORKFLOW),
            ).fetchall()
            message_keys = {
                str(row["subject_key"]) for row in observations
                if row["decision_type"] in {"hr_followup", "hr_decision", "hr_reply", "hr_followup_reply"}
            }
            operation_conversation_keys = set()
            if message_keys:
                placeholders = ",".join("?" for _ in message_keys)
                operation_conversation_keys.update(
                    str(row[0]) for row in conn.execute(
                        f"SELECT DISTINCT conversation_key FROM hr_messages WHERE message_key IN ({placeholders})",
                        tuple(message_keys),
                    ).fetchall()
                )
            for row in observations:
                if row["decision_type"] == "hr_capture":
                    capture = _inbox_decode(row["decision_value"])
                    key = capture.get("conversation_key")
                    if isinstance(key, str):
                        operation_conversation_keys.add(key)
            placeholders = ",".join("?" for _ in operation_conversation_keys) or "NULL"
            sql += f" AND c.conversation_key IN ({placeholders})"
            params.extend(sorted(operation_conversation_keys))
        sql += " ORDER BY c.conversation_key"
        rows = conn.execute(sql, params).fetchall()
        result = []
        for conversation in rows:
            projection = _inbox_projection(conn, conversation)
            if since is not None and (projection["last_observed_at"] is None
                                      or projection["last_observed_at"] < since):
                continue
            if status is not None and projection["status"] != status:
                continue
            if needs_review and projection["status"] not in _INBOX_REVIEW_STATUSES:
                continue
            result.append({key: value for key, value in projection.items()
                           if not key.startswith("_")})
        # 持久未读审核项与对话投影合并：无消息会话也能在 --needs-review 与 show 中可见。
        for review in _pending_review_rows(conn):
            if operation_id is not None and review["operation_id"] != operation_id:
                continue
            projection = _review_projection(review)
            if since is not None and (projection["last_observed_at"] is None
                                      or projection["last_observed_at"] < since):
                continue
            if status is not None and projection["status"] != status:
                continue
            if needs_review and projection["status"] not in _INBOX_REVIEW_STATUSES:
                continue
            result.append({key: value for key, value in projection.items()
                           if not key.startswith("_")})
        result.sort(key=lambda row: (
            row["last_observed_at"] or "", row["conversation_key"] or row["item_id"]
        ), reverse=True)
        return result[:limit] if limit is not None else result
    except InboxQueryError:
        raise
    except sqlite3.Error as error:
        raise _inbox_error("inbox_query_failed", error) from None


def get_inbox_item(conn: sqlite3.Connection, item_id: str) -> dict[str, Any] | None:
    """Return a single exact inbox item, including its separately projected context."""
    if not isinstance(item_id, str) or not item_id.strip():
        raise InboxQueryError("inbox_item_id_invalid")
    try:
        if item_id.startswith("review:"):
            raw_id = item_id.split(":", 1)[1]
            if not (raw_id.isascii() and raw_id.isdigit()):
                raise InboxQueryError("inbox_item_id_invalid")
            review = conn.execute(
                """SELECT id, operation_id, workflow_id, decision_value, created_at, updated_at
                   FROM workflow_decisions
                   WHERE id = ? AND decision_type = ? AND action_result = 'pending'""",
                (int(raw_id), _UNREAD_REVIEW_DECISION_TYPE),
            ).fetchone()
            if review is None:
                return None
            projection = _review_projection(review)
            result = {key: value for key, value in projection.items()
                      if not key.startswith("_")}
            result.update({
                "resolution": None,
                "original_question": None,
                "context": [],
                "suggested_reply": None,
                "evidence_ref": None,
                "decision_evidence": {},
            })
            return result
        conversations = conn.execute(
            """SELECT DISTINCT c.* FROM hr_conversations AS c
               LEFT JOIN hr_messages AS m ON m.conversation_key = c.conversation_key
               LEFT JOIN workflow_decisions AS wd ON wd.subject_key = m.message_key
                 AND wd.decision_type = 'hr_followup' AND wd.action_result = 'pending'
               WHERE c.conversation_key = ? OR wd.subject_key = ?""",
            (item_id, item_id),
        ).fetchall()
        matches = []
        for conversation in conversations:
            projection = _inbox_projection(conn, conversation)
            if projection["item_id"] == item_id or projection["conversation_key"] == item_id:
                matches.append((conversation, projection))
        keys = {projection["conversation_key"] for _, projection in matches}
        if len(keys) > 1:
            raise InboxQueryError("inbox_item_id_ambiguous")
        if not matches:
            return None
        conversation, projection = matches[0]
        result = {key: value for key, value in projection.items() if not key.startswith("_")}
        followup = next((item for item in projection["_followups"]
                         if item["followup_id"] == projection["followup_id"]), None)
        payload = followup["decision_value"] if followup else projection["_payload"]
        evidence = payload.get("evidence")
        if isinstance(evidence, list):
            evidence = {"items": evidence}
        if not isinstance(evidence, dict):
            evidence = {}
        result.update({
            "resolution": projection["_resolution"],
            "original_question": payload.get("original_question"),
            "context": [dict(row) for row in projection["_messages"]],
            "suggested_reply": payload.get("suggested_reply"),
            "unknown_action_type": payload.get("unknown_action_type"),
            "evidence_ref": payload.get("evidence_ref"),
            "decision_evidence": evidence,
        })
        return result
    except InboxQueryError:
        raise
    except sqlite3.Error as error:
        raise _inbox_error("inbox_query_failed", error) from None


def pending_followups_for_conversation(
    conn: sqlite3.Connection, conversation_key: str,
) -> list[dict[str, Any]]:
    """Return pending followups in message-time order without exposing question text."""
    if not isinstance(conversation_key, str) or not conversation_key.strip():
        raise InboxQueryError("inbox_conversation_key_invalid")
    try:
        return [
            {key: item[key] for key in (
                "followup_id", "message_key", "action_result", "decision_value",
                "action_taken", "action_at", "created_at", "updated_at",
            )}
            for item in _inbox_followups(conn, conversation_key)
            if item["action_result"] == "pending"
        ]
    except sqlite3.Error as error:
        raise _inbox_error("inbox_query_failed", error) from None


def recorded_outbound_messages(
    conn: sqlite3.Connection, conversation_key: str,
) -> list[dict[str, Any]]:
    """读取同会话已记录出站列表，供 Inbox 核对识别库内发送与未记录人工出站。"""

    if not isinstance(conversation_key, str) or not conversation_key.strip():
        raise InboxQueryError("inbox_conversation_key_invalid")
    try:
        rows = conn.execute(
            """SELECT message_key, message_type, content, classification
               FROM hr_messages
               WHERE conversation_key = ? AND direction = 'outbound'
               ORDER BY observed_at, id""",
            (conversation_key,),
        ).fetchall()
    except sqlite3.Error as error:
        raise _inbox_error("inbox_query_failed", error) from None
    return [
        {
            "message_key": str(row["message_key"]),
            "message_type": row["message_type"] if isinstance(row["message_type"], str) else "",
            "content": row["content"] if isinstance(row["content"], str) else "",
            "classification": row["classification"] if isinstance(row["classification"], str) else None,
        }
        for row in rows
    ]


def recorded_history_messages(
    conn: sqlite3.Connection, conversation_key: str,
) -> list[dict[str, Any]]:
    """读取同会话全部已保存历史消息，供底部向上本地锚点比对只读使用。"""

    if not isinstance(conversation_key, str) or not conversation_key.strip():
        raise InboxQueryError("inbox_conversation_key_invalid")
    try:
        rows = conn.execute(
            """SELECT message_key, direction, message_type, content, classification
               FROM hr_messages
               WHERE conversation_key = ?
               ORDER BY observed_at, id""",
            (conversation_key,),
        ).fetchall()
    except sqlite3.Error as error:
        raise _inbox_error("inbox_query_failed", error) from None
    return [
        {
            "message_key": str(row["message_key"]),
            "direction": row["direction"] if isinstance(row["direction"], str) else "",
            "message_type": row["message_type"] if isinstance(row["message_type"], str) else "",
            "content": row["content"] if isinstance(row["content"], str) else "",
            "classification": row["classification"] if isinstance(row["classification"], str) else None,
        }
        for row in rows
    ]


def recorded_top_action_context(
    conn: sqlite3.Connection, conversation_key: str,
) -> dict[str, Any]:
    """读取同会话顶部入口图动作最新状态及同 operation 已核验回复出站键。

    只返回稳定动作类型、状态、时间、operation 键与出站消息键，不返回聊天正文
    或证据内容；坏 JSON、缺动作类型或未知状态的行跳过，不猜测结果。
    """

    if not isinstance(conversation_key, str) or not conversation_key.strip():
        raise InboxQueryError("inbox_conversation_key_invalid")
    try:
        rows = conn.execute(
            """SELECT operation_id, decision_value, action_result, action_at
               FROM workflow_decisions
               WHERE workflow_id = ? AND decision_type = 'graph_action'
                 AND subject_type = 'conversation' AND subject_key = ?
               ORDER BY id DESC""",
            (_INBOX_DECISION_WORKFLOW, conversation_key),
        ).fetchall()
        latest: dict[str, dict[str, Any]] = {}
        for row in rows:
            value = _inbox_decode(row["decision_value"])
            action_type = value.get("action_type")
            if not isinstance(action_type, str) or not action_type or action_type in latest:
                continue
            state = (
                row["action_result"] if row["action_result"] in {
                    "performed", "unknown", "not_performed",
                } else value.get("state")
            )
            if state not in {"performed", "unknown", "not_performed", "reserved"}:
                state = "unknown"
            latest[action_type] = {
                "action_type": action_type,
                "state": state,
                "operation_id": row["operation_id"] if isinstance(row["operation_id"], str) else None,
                "action_at": row["action_at"] if isinstance(row["action_at"], str) else None,
            }
        operations = sorted({
            item["operation_id"] for item in latest.values()
            if item["state"] == "performed" and item["operation_id"]
        })
        reply_keys: set[str] = set()
        if operations:
            placeholders = ",".join("?" for _ in operations)
            replies = conn.execute(
                f"""SELECT decision_value FROM workflow_decisions
                    WHERE operation_id IN ({placeholders})
                      AND decision_type IN ('hr_reply', 'hr_followup_reply')
                      AND subject_type = 'message' AND action_result = 'performed'""",
                tuple(operations),
            ).fetchall()
            for reply in replies:
                key = _inbox_decode(reply["decision_value"]).get("outbound_message_key")
                if isinstance(key, str) and key.strip():
                    reply_keys.add(key)
        inbound = conn.execute(
            """SELECT MAX(observed_at) AS latest_inbound_at FROM hr_messages
               WHERE conversation_key = ? AND direction = 'inbound'""",
            (conversation_key,),
        ).fetchone()
        latest_inbound = inbound["latest_inbound_at"] if inbound is not None else None
        return {
            "actions": list(latest.values()),
            "reply_outbound_keys": sorted(reply_keys),
            "latest_inbound_at": (
                latest_inbound if isinstance(latest_inbound, str) and latest_inbound else None
            ),
        }
    except InboxQueryError:
        raise
    except sqlite3.Error as error:
        raise _inbox_error("inbox_query_failed", error) from None


def unknown_hr_followup_reply_targets(
    conn: sqlite3.Connection,
) -> list[dict[str, Any]]:
    """只读列出仍为 unknown 的人工回复预占及会话身份，供自动只读收敛。"""

    try:
        rows = conn.execute(
            """SELECT wd.id AS decision_id, wd.subject_key AS message_key,
                      m.conversation_key AS conversation_key,
                      c.contact_name AS contact_name, c.company AS company,
                      c.position AS position
                 FROM workflow_decisions AS wd
                 JOIN hr_messages AS m ON m.message_key = wd.subject_key
                 JOIN hr_conversations AS c
                   ON c.conversation_key = m.conversation_key
                  AND c.platform = m.platform
                WHERE wd.workflow_id = ? AND wd.decision_type = 'hr_followup_reply'
                  AND wd.subject_type = 'message' AND wd.action_result = 'unknown'
                ORDER BY wd.id""",
            (_INBOX_DECISION_WORKFLOW,),
        ).fetchall()
    except sqlite3.Error as error:
        raise _inbox_error("inbox_query_failed", error) from None
    return [
        {
            "decision_id": int(row["decision_id"]),
            "message_key": row["message_key"] if isinstance(row["message_key"], str) else "",
            "conversation_key": (
                row["conversation_key"] if isinstance(row["conversation_key"], str) else ""
            ),
            "contact_name": (
                row["contact_name"] if isinstance(row["contact_name"], str) else None
            ),
            "company": row["company"] if isinstance(row["company"], str) else None,
            "position": row["position"] if isinstance(row["position"], str) else None,
        }
        for row in rows
    ]


def pending_followup_target(
    conn: sqlite3.Connection, followup_id: int,
) -> dict[str, Any] | None:
    """按 followup 主键返回可关闭目标的会话与 item 键；非 pending 返回 None。"""
    if type(followup_id) is not int or followup_id <= 0:
        raise InboxQueryError("inbox_followup_id_invalid")
    try:
        row = conn.execute(
            """SELECT wd.subject_key, m.conversation_key
               FROM workflow_decisions AS wd
               JOIN hr_messages AS m ON m.message_key = wd.subject_key
               WHERE wd.id = ? AND wd.decision_type = 'hr_followup'
                 AND wd.subject_type = 'message' AND wd.action_result = 'pending'""",
            (followup_id,),
        ).fetchone()
    except sqlite3.Error as error:
        raise _inbox_error("inbox_query_failed", error) from None
    if row is None:
        return None
    return {
        "followup_id": followup_id,
        "message_key": str(row["subject_key"]),
        "conversation_key": str(row["conversation_key"]),
        "item_id": str(row["conversation_key"]),
    }


def has_pending_followup_for_ref(
    conn: sqlite3.Connection, ref: Any,
) -> dict[str, bool | int]:
    """Count pending followups for one complete company/contact, contact/job or contact/preview identity."""
    if ref is None:
        raise InboxQueryError("inbox_ref_invalid")
    try:
        if getattr(ref, "identity_ambiguous", False):
            raise InboxQueryError("inbox_ref_invalid")
        conversation_key = boss_conversation_key(
            getattr(ref, "company", None), getattr(ref, "contact", None),
            getattr(ref, "message_id", None), job=getattr(ref, "job", None),
        )
        count = int(conn.execute(
            """SELECT COUNT(*) FROM workflow_decisions AS wd
               JOIN operation_records AS op ON op.operation_id = wd.operation_id
               JOIN hr_messages AS m ON m.message_key = wd.subject_key
               WHERE op.workflow_id = ? AND wd.workflow_id = ?
                 AND wd.decision_type = 'hr_followup' AND wd.subject_type = 'message'
                 AND wd.action_result = 'pending' AND m.conversation_key = ?""",
            (_INBOX_DECISION_WORKFLOW, _INBOX_DECISION_WORKFLOW, conversation_key),
        ).fetchone()[0])
        return {"has_pending": count > 0, "count": count}
    except InboxQueryError:
        raise
    except sqlite3.Error as error:
        raise _inbox_error("inbox_query_failed", error) from None


def boss_conversation_key(
    company: str | None, contact: str | None, preview_hash: str | None = None,
    job: str | None = None,
) -> str:
    """统一派生 BOSS 会话键：合并空白、保留大小写；有公司用公司+联系人，缺公司依次用联系人+职位、联系人+预览哈希。"""

    company = " ".join(company.split()) if isinstance(company, str) else ""
    contact = " ".join(contact.split()) if isinstance(contact, str) else ""
    job_text = " ".join(job.split()) if isinstance(job, str) else ""
    if not contact:
        raise InboxQueryError("inbox_ref_invalid")
    if company:
        identity, prefix = f"{company}\x1f{contact}", "contact"
    elif job_text:
        identity, prefix = f"{contact}\x1f{job_text}", "jobcontact"
    else:
        if not isinstance(preview_hash, str) or not preview_hash.strip():
            raise InboxQueryError("inbox_ref_identity_incomplete")
        identity, prefix = f"{contact}\x1f{preview_hash}", "message"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
    return f"boss:{prefix}:{digest}"


def cleanup_pending_followup_for_ref(conn: sqlite3.Connection, ref: Any) -> str | None:
    """返回清理保护原因；精确未命中仍按联系人保守保护历史键，查询失败也跳过。"""

    contact = _inbox_clean(getattr(ref, "contact", None))
    conservative = "pending_followup_contact" if contact else "pending_followup_exact"
    try:
        try:
            if has_pending_followup_for_ref(conn, ref)["has_pending"]:
                return "pending_followup_exact"
        except InboxQueryError as error:
            if error.reason != "inbox_ref_identity_incomplete":
                return conservative
        if contact:
            rows = conn.execute(
                """SELECT DISTINCT c.contact_name FROM workflow_decisions AS wd
                   JOIN operation_records AS op ON op.operation_id = wd.operation_id
                   JOIN hr_messages AS m ON m.message_key = wd.subject_key
                   JOIN hr_conversations AS c ON c.conversation_key = m.conversation_key
                   WHERE op.workflow_id = ? AND wd.workflow_id = ?
                     AND wd.decision_type = 'hr_followup' AND wd.subject_type = 'message'
                     AND wd.action_result = 'pending' AND c.platform = 'boss'""",
                (_INBOX_DECISION_WORKFLOW, _INBOX_DECISION_WORKFLOW),
            ).fetchall()
            if any(_inbox_clean(row[0]) == contact for row in rows):
                return "pending_followup_contact"
        return None
    except sqlite3.Error:
        return conservative


__all__ = [
    "has_unresolved_inbox_send",
    "recorded_outbound_messages",
    "recorded_history_messages",
    "recorded_top_action_context",
    "boss_conversation_key",
    "cleanup_pending_followup_for_ref",
    "SCHEMA_PATH",
    "open_db",
    "transaction",
    "db_transaction",
    "insert_model",
    "update_model",
    "delete_model",
    "insert_job",
    "insert_conversation",
    "insert_message",
    "insert_operation",
    "insert_decision",
    "list_jobs",
    "get_operation_summary",
    "query_operation_summary",
]

