"""提供最小可组合的临时 SQLite 脏状态夹具，供跨 operation/跨 job 场景复用。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from database.models import (
    HRConversation,
    HRMessage,
    Job,
    JobDiscovery,
    JobListingAlias,
    OperationRecord,
    WorkflowDecision,
)
from database.queries import SCHEMA_PATH, insert_model, open_db, transaction
from tests.support.database import initialized_db

DEFAULT_TIME = "2026-12-27T10:00:00+08:00"

_WORKFLOW_ID = "boss_new_jobs"
_HR_WORKFLOW_ID = "unread_hr"

_CURRENT_OPERATION_DEFAULT = (
    "    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))\n"
    ");\n"
    "CREATE INDEX IF NOT EXISTS idx_operation_records_started_at"
)
_LEGACY_OPERATION_DEFAULT = (
    "    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n"
    ");\n"
    "CREATE INDEX IF NOT EXISTS idx_operation_records_started_at"
)


def legacy_schema_sql() -> str:
    """返回把 operation_records.created_at 还原为旧 CURRENT_TIMESTAMP 默认值的 schema 文本。"""

    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    legacy = schema.replace(_CURRENT_OPERATION_DEFAULT, _LEGACY_OPERATION_DEFAULT)
    if legacy == schema:
        raise AssertionError("operation_records_time_default_not_found")
    return legacy


def _write_legacy_schema(path: Path) -> None:
    """在指定临时文件上执行旧默认值 schema，供后续夹具连接使用。"""

    raw = sqlite3.connect(path)
    try:
        raw.executescript(legacy_schema_sql())
        raw.commit()
    finally:
        raw.close()


@contextmanager
def dirty_db(
    *, legacy_operation_timestamp: bool = False,
) -> Iterator[tuple[sqlite3.Connection, Path]]:
    """创建并自动清理临时 SQLite 库；默认复用当前 schema 模板，可切换旧时间戳默认值变体。"""

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "state.sqlite3"
        if legacy_operation_timestamp:
            _write_legacy_schema(path)
            connection = open_db(path, initialize=False, create=False)
        else:
            connection = initialized_db(path)
        try:
            yield connection, path
        finally:
            connection.close()


def seed_operation(
    conn: sqlite3.Connection,
    operation_id: str,
    *,
    workflow_id: str = _WORKFLOW_ID,
    platform: str = "boss",
    started_at: str = DEFAULT_TIME,
    ended_at: str | None = None,
    final_status: str | None = None,
    final_reason: str | None = None,
    created_at: str | None = None,
) -> str:
    """写入一条 operation_records 种子行并返回运行 ID，允许显式旧行时间戳。"""

    with transaction(conn):
        insert_model(conn, OperationRecord(
            operation_id=operation_id,
            platform=platform,
            workflow_id=workflow_id,
            started_at=started_at,
            ended_at=ended_at,
            final_status=final_status,
            final_reason=final_reason,
            created_at=created_at or started_at,
        ))
    return operation_id


def seed_decision(
    conn: sqlite3.Connection,
    *,
    operation_id: str,
    decision_type: str,
    subject_type: str,
    subject_key: str,
    decision_value: str | None,
    action_result: str,
    workflow_id: str = _WORKFLOW_ID,
    action_taken: bool = False,
    authorized: bool = True,
    authorization_source: str = "policy_default",
    authorization_note: str | None = None,
    action_at: str | None = None,
    created_at: str = DEFAULT_TIME,
    updated_at: str | None = None,
) -> int:
    """写入一条 workflow_decisions 种子行并返回主键，仅填写测试需要的列。"""

    with transaction(conn):
        return int(insert_model(conn, WorkflowDecision(
            operation_id=operation_id,
            workflow_id=workflow_id,
            decision_type=decision_type,
            subject_type=subject_type,
            subject_key=subject_key,
            decision_value=decision_value,
            authorized=authorized,
            authorization_source=authorization_source,
            authorization_note=authorization_note,
            action_taken=action_taken,
            action_result=action_result,
            action_at=action_at,
            created_at=created_at,
            updated_at=updated_at or created_at,
        )))


def seed_job(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    title: str,
    company: str,
    dedupe_key: str | None = None,
    platform: str = "boss",
    recruiter: str | None = None,
    communication_note: str | None = None,
    continue_clicked_at: str | None = None,
    last_opened_at: str | None = None,
    first_seen_at: str = DEFAULT_TIME,
    last_seen_at: str | None = None,
    created_at: str | None = None,
    updated_at: str | None = None,
) -> int:
    """写入一条 jobs 种子行并返回主键，可预置已完成或待核对状态。"""

    with transaction(conn):
        insert_model(conn, Job(
            id=job_id,
            dedupe_key=dedupe_key or f"boss:platform:job-{job_id}",
            platform=platform,
            title=title,
            company=company,
            recruiter=recruiter,
            first_seen_at=first_seen_at,
            last_seen_at=last_seen_at or first_seen_at,
            last_opened_at=last_opened_at,
            continue_clicked_at=continue_clicked_at,
            communication_note=communication_note,
            created_at=created_at or first_seen_at,
            updated_at=updated_at or first_seen_at,
        ))
    return job_id


def seed_job_alias(
    conn: sqlite3.Connection,
    alias_key: str,
    *,
    job_id: int,
    listing_title: str,
    listing_company: str,
    platform: str = "boss",
    created_at: str = DEFAULT_TIME,
) -> str:
    """写入一条 job_listing_aliases 种子行并返回别名键。"""

    with transaction(conn):
        insert_model(conn, JobListingAlias(
            alias_key=alias_key,
            listing_title=listing_title,
            listing_company=listing_company,
            platform=platform,
            job_id=job_id,
            created_at=created_at,
            updated_at=created_at,
        ))
    return alias_key


def seed_job_discovery(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    operation_id: str | None,
    discovered_at: str = DEFAULT_TIME,
    source: str = "new_notice",
    created_at: str | None = None,
) -> int:
    """写入一条 job_discoveries 种子行并返回主键。"""

    with transaction(conn):
        return int(insert_model(conn, JobDiscovery(
            job_id=job_id,
            operation_id=operation_id,
            discovered_at=discovered_at,
            source=source,
            created_at=created_at or discovered_at,
        )))


def seed_conversation(
    conn: sqlite3.Connection,
    conversation_key: str,
    *,
    contact_name: str,
    company: str | None = None,
    position: str | None = None,
    recruiter_id: str | None = None,
    job_id: int | None = None,
    platform: str = "boss",
    created_at: str = DEFAULT_TIME,
    updated_at: str | None = None,
) -> str:
    """写入一条 hr_conversations 种子行并返回会话键。"""

    with transaction(conn):
        insert_model(conn, HRConversation(
            conversation_key=conversation_key,
            platform=platform,
            contact_name=contact_name,
            company=company,
            position=position,
            recruiter_id=recruiter_id,
            job_id=job_id,
            created_at=created_at,
            updated_at=updated_at or created_at,
        ))
    return conversation_key


def seed_message(
    conn: sqlite3.Connection,
    message_key: str,
    *,
    conversation_key: str,
    direction: str = "inbound",
    message_type: str = "text",
    content: str | None = None,
    classification: str | None = None,
    reason_code: str | None = None,
    observed_at: str = DEFAULT_TIME,
    platform: str = "boss",
) -> int:
    """写入一条 hr_messages 种子行并返回主键，可覆盖出站分类与观察时间。"""

    with transaction(conn):
        return int(insert_model(conn, HRMessage(
            message_key=message_key,
            conversation_key=conversation_key,
            platform=platform,
            direction=direction,
            message_type=message_type,
            content=content,
            classification=classification,
            reason_code=reason_code,
            observed_at=observed_at,
            created_at=observed_at,
            updated_at=observed_at,
        )))


def seed_followup(
    conn: sqlite3.Connection,
    *,
    operation_id: str,
    message_key: str,
    state: str = "pending",
    reason_codes: tuple[str, ...] = ("other_review_required",),
    workflow_id: str = _HR_WORKFLOW_ID,
    conversation_key: str | None = None,
    unknown_action_type: str | None = None,
    created_at: str = DEFAULT_TIME,
) -> int:
    """写入一条 hr_followup 决策种子行，状态可为 pending/answered/superseded。"""

    payload: dict[str, object] = {
        "version": 1,
        "state": state,
        "message_key": message_key,
        "original_question": "合成待办问题",
        "evidence": [{"message_key": message_key}],
        "intent": "uncertain",
        "sub_intents": [],
        "reason_codes": list(reason_codes),
        "missing_fact_keys": [],
        "suggested_reply": None,
    }
    if conversation_key is not None:
        payload["conversation_key"] = conversation_key
    if unknown_action_type is not None:
        payload["unknown_action_type"] = unknown_action_type
    return seed_decision(
        conn,
        operation_id=operation_id,
        workflow_id=workflow_id,
        decision_type="hr_followup",
        subject_type="message",
        subject_key=message_key,
        decision_value=json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ),
        action_result=state,
        action_taken=state != "pending",
        authorized=state != "pending",
        authorization_source="user_explicit" if state != "pending" else "none",
        authorization_note="synthetic_followup_seed",
        created_at=created_at,
    )


def seed_unread_review(
    conn: sqlite3.Connection,
    *,
    operation_id: str,
    kind: str = "review_required",
    reason: str = "identity_mismatch",
    category: str = "B",
    workflow_id: str = "auto_supervisor",
    scope: str = "synthetic",
    created_at: str = DEFAULT_TIME,
) -> int:
    """写入一条 pending unread_review 审核项种子行并返回主键。"""

    payload = {
        "version": 1,
        "state": "pending",
        "kind": kind,
        "category": category,
        "reason": reason,
        "created_at": created_at,
    }
    key = "unread-review:" + hashlib.sha256(
        f"{kind}|{reason}|{scope}".encode("utf-8")
    ).hexdigest()[:32]
    return seed_decision(
        conn,
        operation_id=operation_id,
        workflow_id=workflow_id,
        decision_type="unread_review",
        subject_type="operation",
        subject_key=key,
        decision_value=json.dumps(payload, ensure_ascii=True, separators=(",", ":")),
        action_result="pending",
        action_taken=False,
        authorized=True,
        authorization_source="none",
        authorization_note="unread_review_pending",
        created_at=created_at,
    )


def seed_unknown_conversation_start(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    title: str,
    company: str,
    operation_id: str = "op-old-paused",
    recruiter: str | None = None,
    dedupe_key: str | None = None,
    created_at: str = DEFAULT_TIME,
    decision_value: str = (
        '{"device_operation_id":"op-12","original":"verified_job_detail","version":1}'
    ),
) -> int:
    """写入旧 operation、目标职位与 unknown conversation_start 决定并返回决定主键。"""

    seed_operation(
        conn,
        operation_id,
        workflow_id=_WORKFLOW_ID,
        started_at=created_at,
        ended_at=created_at,
        final_status="paused",
        final_reason="timeout",
        created_at=created_at,
    )
    seed_job(
        conn,
        job_id,
        title=title,
        company=company,
        recruiter=recruiter,
        dedupe_key=dedupe_key or f"boss:platform:job-{job_id}",
        created_at=created_at,
    )
    return seed_decision(
        conn,
        operation_id=operation_id,
        workflow_id=_WORKFLOW_ID,
        decision_type="conversation_start",
        subject_type="job",
        subject_key=str(job_id),
        decision_value=decision_value,
        action_result="unknown",
        action_taken=True,
        action_at=created_at,
        created_at=created_at,
    )


__all__ = [
    "DEFAULT_TIME",
    "legacy_schema_sql",
    "dirty_db",
    "seed_operation",
    "seed_decision",
    "seed_job",
    "seed_job_alias",
    "seed_job_discovery",
    "seed_conversation",
    "seed_message",
    "seed_followup",
    "seed_unread_review",
    "seed_unknown_conversation_start",
]
