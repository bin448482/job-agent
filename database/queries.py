"""SQLite connection, transaction, CRUD, and reporting queries for job-agent."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from .models import (
    HRConversation,
    HRMessage,
    Job,
    ModelMixin,
    OperationRecord,
    PageSnapshot,
    TraceRecord,
    WorkflowDecision,
)


SCHEMA_PATH = Path(__file__).with_name("schema.sql")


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
    """Extract insertable model columns, omitting unset values and auto IDs."""
    data = model.as_dict()
    columns: list[str] = []
    values: list[Any] = []
    for column, value in data.items():
        if column == model.PRIMARY_KEY and value is None:
            continue
        if value is None:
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


def insert_trace(conn: sqlite3.Connection, trace: TraceRecord) -> int:
    """Insert a trace record and return its generated integer ID."""
    return int(insert_model(conn, trace))


def insert_snapshot(conn: sqlite3.Connection, snapshot: PageSnapshot) -> int:
    """Insert a page snapshot and return its generated integer ID."""
    return int(insert_model(conn, snapshot))


_JOB_FILTER_COLUMNS = {
    "id",
    "dedupe_key",
    "platform",
    "platform_job_id",
    "title",
    "company",
    "location",
    "source_item",
    "detail_complete",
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
        params.append(int(bool(value)) if key == "detail_complete" else value)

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


def get_pending_conversations(
    conn: sqlite3.Connection, platform: str | None = None
) -> list[dict[str, Any]]:
    """Return conversations with unread inbound messages or a pending draft."""
    sql = "SELECT * FROM vw_pending_conversations"
    params: list[Any] = []
    if platform is not None:
        sql += " WHERE platform = ?"
        params.append(platform)
    sql += " ORDER BY updated_at DESC"
    return _rows(conn, sql, params)


def query_pending_conversations(
    conn: sqlite3.Connection, platform: str | None = None
) -> list[dict[str, Any]]:
    """Query the pending-conversations view through an explicit view API."""
    return get_pending_conversations(conn, platform)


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


__all__ = [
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
    "insert_trace",
    "insert_snapshot",
    "list_jobs",
    "get_pending_conversations",
    "query_pending_conversations",
    "get_operation_summary",
    "query_operation_summary",
]

