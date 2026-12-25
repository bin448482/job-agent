"""持久化未读人工审核项：复用现有七表与 workflow_decisions，不新增表或列。

审核项以稳定、脱敏的 ``unread_review`` 决策记录保存，供 Inbox 查询投影、
``inbox dismiss`` 显式关闭以及 ``auto run`` 运行级 needs_user 交接使用。
记录只保存原因码、分类与脱敏计数，不含聊天正文、身份明文或绝对路径。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from typing import Any

from database.models import now_local_iso
from database.queries import transaction

from .context import RunContext
from .records import RecordError

REVIEW_DECISION_TYPE = "unread_review"
HR_REVIEW_WORKFLOW_ID = "unread_hr"
AUTO_REVIEW_WORKFLOW_ID = "auto_supervisor"
REVIEW_RESOLUTIONS = frozenset({"dismissed", "confirmed", "answered"})


def _review_key(kind: str, reason: str, scope: str | None) -> str:
    """生成不含明文身份的稳定审核项键，便于跨运行幂等复用。"""

    material = f"{kind}|{reason}|{scope or ''}".encode("utf-8")
    return "unread-review:" + hashlib.sha256(material).hexdigest()[:32]


def _encode(payload: dict[str, Any]) -> str:
    """把审核值序列化为紧凑 JSON，保持 ASCII 转义避免敏感原文。"""

    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


def _decode(value: Any) -> dict[str, Any]:
    """解析审核值；非法或非对象值返回空字典，不抛出内容错误。"""

    if not isinstance(value, str):
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _validate_text(name: str, value: Any, reason: str) -> str:
    """校验审核项的稳定代码字段非空且为字符串。"""

    if not isinstance(value, str) or not value.strip():
        raise RecordError(reason)
    return value.strip()


def _find_pending_review(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    """查找同键的 pending 审核项，跨运行幂等复用不重复创建。"""

    return conn.execute(
        """SELECT id, operation_id, workflow_id, decision_value, created_at
           FROM workflow_decisions
           WHERE decision_type = ? AND subject_key = ? AND action_result = 'pending'
           ORDER BY id LIMIT 1""",
        (REVIEW_DECISION_TYPE, key),
    ).fetchone()


def _pending_payload(
    *, kind: str, category: str, reason: str, now: str, detail: dict[str, Any] | None,
) -> dict[str, Any]:
    """构造 pending 审核项载荷；仅在提供非空 detail 时写入该字段。"""

    payload: dict[str, Any] = {
        "version": 1,
        "state": "pending",
        "kind": kind,
        "category": category,
        "reason": reason,
        "created_at": now,
    }
    if detail:
        payload["detail"] = detail
    return payload


def save_unread_review(
    ctx: RunContext,
    *,
    kind: str,
    reason: str,
    category: str,
    conversation_key: str | None = None,
    subject_key: str | None = None,
    detail: dict[str, Any] | None = None,
    workflow_id: str = HR_REVIEW_WORKFLOW_ID,
) -> tuple[int, bool]:
    """幂等写入一条待人工审核项，返回 (decision_id, created)。

    同一 kind/reason/scope 已有 pending 项时直接复用，避免重复运行堆叠待办；
    已由用户关闭后再次出现的同类情况会创建新的待审核项。
    """

    kind = _validate_text("kind", kind, "unread_review_kind_invalid")
    reason = _validate_text("reason", reason, "unread_review_reason_invalid")
    category = _validate_text("category", category, "unread_review_category_invalid")
    if detail is not None and not isinstance(detail, dict):
        raise RecordError("unread_review_detail_invalid")
    scope = subject_key if isinstance(subject_key, str) and subject_key else conversation_key
    if scope is not None and not isinstance(scope, str):
        scope = None
    key = _review_key(kind, reason, scope)
    now = ctx.now_local()
    conn = ctx.connection
    try:
        with transaction(conn):
            existing = _find_pending_review(conn, key)
            if existing is not None:
                return int(existing["id"]), False
            payload = _pending_payload(
                kind=kind, category=category, reason=reason, now=now, detail=detail,
            )
            cursor = conn.execute(
                """INSERT INTO workflow_decisions(
                       operation_id, workflow_id, decision_type, subject_type,
                       subject_key, decision_value, authorized, authorization_source,
                       authorization_note, action_taken, action_result, action_at,
                       created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ctx.operation_id, workflow_id, REVIEW_DECISION_TYPE, "capture",
                    key, _encode(payload), 1, "none", "unread_review_pending",
                    0, "pending", None, now, now,
                ),
            )
            return int(cursor.lastrowid), True
    except RecordError:
        raise
    except sqlite3.Error as error:
        raise RecordError("unread_review_record_failed") from error


def resolve_unread_review(
    ctx: RunContext, decision_id: int, *, resolution: str, note: str,
) -> bool:
    """把一条 pending 审核项收敛为 dismissed/confirmed 并保留审计。

    非 pending 或已关闭时不反转、返回 False；未找到抛 RecordError。
    """

    if type(decision_id) is not int or decision_id <= 0:
        raise RecordError("unread_review_id_invalid")
    if not isinstance(resolution, str) or resolution not in REVIEW_RESOLUTIONS:
        raise RecordError("unread_review_resolution_invalid")
    if not isinstance(note, str) or not note.strip():
        raise RecordError("unread_review_note_invalid")
    now = ctx.now_local()
    conn = ctx.connection
    try:
        row = conn.execute(
            """SELECT id, action_result, decision_value FROM workflow_decisions
               WHERE id = ? AND decision_type = ?""",
            (decision_id, REVIEW_DECISION_TYPE),
        ).fetchone()
        if row is None:
            raise RecordError("unread_review_not_found")
        if row["action_result"] != "pending":
            return False
        payload = _decode(row["decision_value"])
        payload["state"] = resolution
        payload["resolution"] = resolution
        payload["audit"] = {"note": note, "at": now}
        cursor = conn.execute(
            """UPDATE workflow_decisions
                  SET decision_value = ?, action_result = ?, action_taken = 1,
                      action_at = ?, authorized = 1, authorization_source = ?,
                      updated_at = ?
                WHERE id = ? AND decision_type = ? AND action_result = 'pending'""",
            (
                _encode(payload), resolution, now,
                ctx.authorization_source("inbox_reply", True), now,
                decision_id, REVIEW_DECISION_TYPE,
            ),
        )
        conn.commit()
        return cursor.rowcount == 1
    except RecordError:
        conn.rollback()
        raise
    except sqlite3.Error as error:
        conn.rollback()
        raise RecordError("unread_review_record_failed") from error


def list_pending_unread_reviews(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """列出所有 pending 审核项，按创建顺序返回脱敏记录。"""

    rows = conn.execute(
        """SELECT id, operation_id, workflow_id, decision_value, created_at, updated_at
           FROM workflow_decisions
           WHERE decision_type = ? AND action_result = 'pending'
           ORDER BY created_at, id""",
        (REVIEW_DECISION_TYPE,),
    ).fetchall()
    return [
        {
            "decision_id": int(row["id"]),
            "operation_id": row["operation_id"],
            "workflow_id": row["workflow_id"],
            "decision_value": _decode(row["decision_value"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        for row in rows
    ]


def count_pending_unread_reviews(conn: sqlite3.Connection) -> int:
    """统计 pending 审核项数；调度层据此非静默停机等待用户处理。"""

    row = conn.execute(
        """SELECT COUNT(*) FROM workflow_decisions
           WHERE decision_type = ? AND action_result = 'pending'""",
        (REVIEW_DECISION_TYPE,),
    ).fetchone()
    return int(row[0]) if row else 0


def record_run_review(
    db_path: Any,
    *,
    kind: str,
    reason: str,
    category: str,
    detail: dict[str, Any] | None = None,
    workflow_id: str = AUTO_REVIEW_WORKFLOW_ID,
) -> dict[str, Any] | None:
    """为 auto run 的 needs_user 停机写入持久审核项；失败或库结构不可用返回 None。

    这是最佳努力交接：即使持久化失败，调用方仍输出单行 JSON 与 journal 的
    needs_user 字段。同样按 kind/reason/scope 幂等，不重复堆叠 pending。
    操作与决定的时间均显式写入本地 +08:00 ISO，避免旧库默认值引入旧时间格式。
    """

    try:
        kind = _validate_text("kind", kind, "unread_review_kind_invalid")
        reason = _validate_text("reason", reason, "unread_review_reason_invalid")
        category = _validate_text("category", category, "unread_review_category_invalid")
    except RecordError:
        return None
    if detail is not None and not isinstance(detail, dict):
        detail = None
    try:
        conn = sqlite3.connect(str(db_path))
    except (sqlite3.Error, OSError):
        return None
    try:
        conn.row_factory = sqlite3.Row
        tables = {
            str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if not {"operation_records", "workflow_decisions"} <= tables:
            return None
        key = _review_key(kind, reason, "auto")
        existing = _find_pending_review(conn, key)
        if existing is not None:
            return {
                "review_id": f"review:{int(existing['id'])}",
                "decision_id": int(existing["id"]),
                "created": False,
            }
        now = now_local_iso()
        operation_id = f"auto-review-{uuid.uuid4().hex}"
        payload = _pending_payload(
            kind=kind, category=category, reason=reason, now=now, detail=detail,
        )
        with transaction(conn):
            conn.execute(
                """INSERT INTO operation_records(
                       operation_id, platform, workflow_id, started_at, ended_at,
                       final_status, final_reason, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    operation_id, "boss", workflow_id, now, now,
                    "completed", "review_recorded", now,
                ),
            )
            cursor = conn.execute(
                """INSERT INTO workflow_decisions(
                       operation_id, workflow_id, decision_type, subject_type,
                       subject_key, decision_value, authorized, authorization_source,
                       authorization_note, action_taken, action_result, action_at,
                       created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    operation_id, workflow_id, REVIEW_DECISION_TYPE, "operation",
                    key, _encode(payload), 1, "none", "unread_review_pending",
                    0, "pending", None, now, now,
                ),
            )
            decision_id = int(cursor.lastrowid)
        return {
            "review_id": f"review:{decision_id}",
            "decision_id": decision_id,
            "created": True,
        }
    except (sqlite3.Error, RecordError):
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        return None
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


__all__ = [
    "REVIEW_DECISION_TYPE",
    "REVIEW_RESOLUTIONS",
    "count_pending_unread_reviews",
    "list_pending_unread_reviews",
    "record_run_review",
    "resolve_unread_review",
    "save_unread_review",
]
