"""把职位批次的真实观察、动作意图和终态写入现有 SQLite 九表。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import Any

from database.models import (
    HRConversation,
    HRMessage,
    Job,
    JobDiscovery,
    JobListingAlias,
    OperationRecord,
    WorkflowDecision,
)
from database.queries import insert_model, transaction

from .context import RunContext


WORKFLOW_ID = "boss_new_jobs"
_IDENTITY_FIELDS = ("title", "company", "recruiter", "salary", "location")


class RecordError(Exception):
    """表示职位身份无法无歧义映射到现有记录。"""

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

    moment = now or datetime.now().astimezone()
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
            if recorded.astimezone().date() == moment.astimezone().date():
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

    moment = now or datetime.now().astimezone()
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
            end = datetime.fromisoformat(ended_at.replace("Z", "+00:00")).astimezone()
        except (AttributeError, ValueError):
            continue
        remaining = (end + timedelta(minutes=cooldown_minutes) - moment.astimezone()).total_seconds()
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
            "SELECT * FROM jobs WHERE platform = 'boss' AND platform_job_id = ?",
            (stable_id,),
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
            matching_aliases = [
                row for row in matching_aliases
                if row["platform_job_id"] in {None, stable_id}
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
               platform_job_id = COALESCE(platform_job_id, ?), source_item = 'new_notice',
               salary = COALESCE(?, salary), location = COALESCE(?, location),
               recruiter = COALESCE(?, recruiter), updated_at = ? WHERE id = ?""",
            (now, stable_id, values["salary"], values["location"], values["recruiter"], now, job_id),
        )
        return job_id, False

    identity_key = _identity_key(values)
    dedupe_key = f"boss:platform:{stable_id}" if stable_id else f"boss:identity:{identity_key}"
    source_item = "new_notice"
    job = Job(
        dedupe_key=dedupe_key,
        platform="boss",
        platform_job_id=stable_id,
        title=values["title"],
        company=values["company"],
        salary=values["salary"],
        location=values["location"],
        recruiter=values["recruiter"],
        detail_complete=False,
        source_item=source_item,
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
               detail_text = ?, detail_complete = 0, last_opened_at = ?, last_seen_at = ?, updated_at = ?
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
) -> None:
    """写入动作实际结果；pending 或 unknown 永不伪装成未执行。"""

    now = ctx.now_local()
    with transaction(ctx.connection):
        cursor = ctx.connection.execute(
            """UPDATE workflow_decisions SET action_taken = ?, action_result = ?,
               action_at = ?, updated_at = ? WHERE id = ? AND operation_id = ?""",
            (int(action_taken), result, now, now, decision_id, ctx.operation_id),
        )
        if cursor.rowcount != 1:
            raise RecordError("decision_update_failed")


def save_conversation_start(
    ctx: RunContext,
    job_id: int,
    start_result: object,
) -> str:
    """保存已核验会话及方向明确的可见消息；未知方向和系统候选不入正式消息表。"""

    ref = start_result.ref
    if not ref.contact:
        raise RecordError("conversation_contact_unavailable")
    now = ctx.now_local()
    stable_key = f"boss:id:{ref.stable_id}" if ref.stable_id else None
    conversation_key = stable_key or f"boss:observed:{uuid.uuid4().hex}"
    with transaction(ctx.connection):
        candidates = ctx.connection.execute(
            """SELECT * FROM hr_conversations
               WHERE platform = 'boss' AND (conversation_key = ? OR recruiter_id = ?)""",
            (stable_key, ref.stable_id),
        ).fetchall() if stable_key else []
        if not candidates:
            observed = ctx.connection.execute(
                "SELECT * FROM hr_conversations WHERE platform = 'boss'"
            ).fetchall()
            candidates = [
                row for row in observed
                if _normalized(row["contact_name"]) == _normalized(ref.contact)
                and (
                    ref.company and _normalized(row["company"]) == _normalized(ref.company)
                    or not ref.company and row["job_id"] == job_id
                )
                and (not ref.stable_id or row["recruiter_id"] in {None, ref.stable_id})
            ]
        if len(candidates) > 1:
            raise RecordError("conversation_identity_ambiguous")
        existing = candidates[0] if candidates else None
        if existing is not None:
            conversation_key = str(existing["conversation_key"])
            ctx.connection.execute(
                """UPDATE hr_conversations SET company = COALESCE(?, company), position = COALESCE(?, position),
                   recruiter_id = COALESCE(?, recruiter_id),
                   last_intent = ?, updated_at = ? WHERE conversation_key = ?""",
                (ref.company, ref.job, ref.stable_id, start_result.mode, now, conversation_key),
            )
        else:
            insert_model(ctx.connection, HRConversation(
                conversation_key=conversation_key,
                platform="boss",
                contact_name=ref.contact,
                company=ref.company,
                position=ref.job,
                recruiter_id=ref.stable_id,
                job_id=job_id,
                last_intent=start_result.mode,
                created_at=now,
                updated_at=now,
            ))
        for message in start_result.initial_messages:
            if message.direction.value not in {"inbound", "outbound"}:
                continue
            stable_id = message.message_id
            message_key = (
                f"boss:{conversation_key}:id:{stable_id}"
                if stable_id else f"boss:{conversation_key}:observed:{uuid.uuid4().hex}"
            )
            if stable_id and ctx.connection.execute(
                "SELECT 1 FROM hr_messages WHERE message_key = ?", (message_key,)
            ).fetchone():
                continue
            insert_model(ctx.connection, HRMessage(
                message_key=message_key,
                conversation_key=conversation_key,
                platform="boss",
                direction=message.direction.value,
                message_type=message.type.value,
                content=message.content,
                classification="visible_at_conversation_start",
                reason_code="conversation_start_message_observation",
                observed_at=now,
                message_index=message.order,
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
            decision_value=json.dumps(audit), authorized=True,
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
            decision_value=json.dumps(audit), authorized=True, authorization_note='user_authorized_current_chat_resume_and_audit',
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
            authorized=True, authorization_note='user_verified_no_send_and_authorized_current_chat_input_retry',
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
    """原子记录已核验新增招呼、发送结果和职位批次完成事实。"""

    now = ctx.now_local()
    with transaction(ctx.connection):
        insert_model(ctx.connection, HRMessage(
            message_key=f"boss:{conversation_key}:sent:{uuid.uuid4().hex}",
            conversation_key=conversation_key,
            platform="boss",
            direction="outbound",
            message_type="text",
            content=greeting,
            classification="new_outbound_verified",
            reason_code="new_message_after_single_send",
            observed_at=now,
        ))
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
            """UPDATE hr_conversations SET last_outgoing_text = ?, last_outgoing_at = ?,
               pending_outgoing_text = NULL, pending_outgoing_at = NULL, updated_at = ?
               WHERE conversation_key = ? AND platform = 'boss'""",
            (greeting, now, now, conversation_key),
        )
        if conversation.rowcount != 1:
            raise RecordError("conversation_completion_update_failed")


def finalize_operation(
    ctx: RunContext,
    *,
    status: str,
    reason: str | None,
    completed: int,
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
               final_status = ?, final_reason = ?, error_detail = ? WHERE operation_id = ?""",
            (now, action_count, decision_count, status, reason, json.dumps({"jobs_completed": completed}),
             ctx.operation_id),
        )
        if cursor.rowcount != 1:
            raise RecordError("operation_finalize_failed")
