"""提供工作流记录层的错误、常量、身份去重、JSON 编码、键校验与事务辅助。"""

from __future__ import annotations

import hashlib
import json
import sqlite3

from dataclasses import dataclass
from typing import Any, Literal
from database.queries import InboxQueryError, boss_conversation_key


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
    """表示调用方数据与现有七表记录合同不匹配。"""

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


def _begin_immediate(conn: sqlite3.Connection) -> None:
    """开启串行写事务，使并发进程争同一业务键时只有一方能写入。"""

    if conn.in_transaction:
        raise RecordError("graph_transaction_conflict")
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.Error as error:
        raise RecordError("graph_transaction_unavailable") from error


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


def _valid_sha256_digest(value: Any) -> str | None:
    """校验 64 位小写十六进制 SHA-256；格式不符返回 None。"""

    if not isinstance(value, str) or len(value) != 64:
        return None
    if any(character not in "0123456789abcdef" for character in value):
        return None
    return value
