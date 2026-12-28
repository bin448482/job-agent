"""读写新职位批次的职位发现/详情、决定、会话启动、招呼发送与 operation 收尾。"""

from __future__ import annotations

import sqlite3

from datetime import datetime, timedelta
from typing import Any
from database.models import (
    HRConversation,
    Job,
    JobDiscovery,
    JobListingAlias,
    LOCAL_TZ,
    WorkflowDecision,
    now_local,
)
from database.queries import insert_model, transaction
from ..context import RunContext

from .common import (
    RecordError,
    WORKFLOW_ID,
    _HR_RECORD_VERSION,
    _append_decision_transition,
    _begin_immediate,
    _contact_conversation_key,
    _conversation_key_text,
    _decode_record_json,
    _identity_key,
    _identity_payload,
    _job_conversation_key,
    _listing_alias_key,
    _normalized,
    _preview_conversation_key,
    _record_json,
)


# 新职位“与职位要求不匹配”建议弹层跳过原因；写入 conversation_start 决定后供后续批次跳过该职位。
JOB_MATCH_SKIP_REASON = "job_match_suggestion"
# 目标会话已有其它职位核验问候语时跳过重复职位；不重复开聊或发送。
DUPLICATE_GREETING_VERIFIED_REASON = "duplicate_greeting_already_verified"
# 目标会话正由其它职位处理（发送未决/会话仍活跃）时保守跳过重复职位。
DUPLICATE_JOB_CONVERSATION_REASON = "duplicate_job_conversation"
DUPLICATE_JOB_SKIP_REASONS = frozenset({
    DUPLICATE_GREETING_VERIFIED_REASON, DUPLICATE_JOB_CONVERSATION_REASON,
})
# 重复职位跳过的独立审计决定类型；不改写既有 conversation_start/send_text/unknown。
DUPLICATE_JOB_DECISION = "job_duplicate"
# 岗位方向不匹配/不确定时在打开或发送招呼前跳过的独立审计决定。
JOB_ROLE_FILTER_DECISION = "job_role_filter"
ROLE_MISMATCH_SKIP_REASON = "role_mismatch"
ROLE_UNCERTAIN_SKIP_REASON = "role_uncertain"
ROLE_FIT_SKIP_REASONS = frozenset({
    ROLE_MISMATCH_SKIP_REASON, ROLE_UNCERTAIN_SKIP_REASON,
})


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

    def _select_candidate(
        rows: list[sqlite3.Row], recruiter: str | None,
    ) -> sqlite3.Row | None:
        """从同 title/company 候选选唯一职位；已存招聘者为空时可补齐，冲突保持 ambiguous。"""

        unique: dict[int, sqlite3.Row] = {}
        for row in rows:
            unique.setdefault(int(row["id"]), row)
        if not unique:
            return None
        if recruiter is None:
            if len(unique) > 1:
                raise RecordError("job_identity_ambiguous")
            return next(iter(unique.values()))
        exact = {
            job_id: row for job_id, row in unique.items()
            if _normalized(row["recruiter"]) == recruiter
        }
        if len(exact) > 1:
            raise RecordError("job_identity_ambiguous")
        if exact:
            return next(iter(exact.values()))
        missing = {
            job_id: row for job_id, row in unique.items()
            if _normalized(row["recruiter"]) is None
        }
        if missing:
            if len(unique) == 1:
                # 唯一已存同职位且历史招聘者缺失时，当前卡片可补齐该字段。
                return next(iter(missing.values()))
            raise RecordError("job_identity_ambiguous")
        return None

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
            selected = _select_candidate(matching_aliases, recruiter)
            if selected is not None:
                candidates = [selected]
        elif not stable_id:
            same_title_company = [
                row for row in conn.execute("SELECT * FROM jobs WHERE platform = 'boss'").fetchall()
                if _normalized(row["title"]) == _normalized(values["title"])
                and _normalized(row["company"]) == _normalized(values["company"])
            ]
            recruiter = _normalized(values["recruiter"])
            selected = _select_candidate(same_title_company, recruiter)
            if selected is not None:
                candidates = [selected]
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
               recruiter = CASE WHEN recruiter IS NULL OR TRIM(recruiter) = ''
                                THEN COALESCE(?, recruiter) ELSE recruiter END,
               updated_at = ? WHERE id = ?""",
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


def _identity_conversation_key(
    *,
    company: str | None,
    contact: str | None,
    job_title: str | None,
    message_id: str | None = None,
) -> str | None:
    """按与 save_conversation_start 相同的身份规则派生会话键；身份不足返回 None。"""

    company_text = _conversation_key_text(company)
    contact_text = _conversation_key_text(contact)
    job_text = _conversation_key_text(job_title)
    if not contact_text:
        return None
    if company_text:
        return _contact_conversation_key(company_text, contact_text)
    if job_text:
        return _job_conversation_key(contact_text, job_text)
    if message_id:
        try:
            return _preview_conversation_key(contact_text, message_id)
        except RecordError:
            return None
    return None


def _decision_payload_conversation_key(value: Any) -> str | None:
    """只读解析决定载荷中的会话键；坏 JSON 或缺字段返回 None。"""

    try:
        payload = _decode_record_json(value)
    except RecordError:
        return None
    if not isinstance(payload, dict):
        return None
    key = payload.get("conversation_key")
    if not isinstance(key, str) or not key.startswith("boss:"):
        return None
    return key


def _other_job_greeting_sets(
    conn: sqlite3.Connection, job_id: int,
) -> tuple[set[int], set[int]]:
    """只读返回其它职位中已核验问候和仍活跃/未决的职位主键集合。"""

    subject = str(job_id)
    verified: set[int] = set()
    for (value,) in conn.execute(
        """SELECT id FROM jobs
           WHERE platform = 'boss' AND id != ?
             AND communication_note = 'conversation_and_greeting_verified'""",
        (job_id,),
    ):
        verified.add(int(value))
    active: set[int] = set()
    rows = conn.execute(
        """SELECT wd.subject_key, wd.decision_type, wd.action_result
           FROM workflow_decisions AS wd
           JOIN operation_records AS op ON op.operation_id = wd.operation_id
                AND op.workflow_id = ?
           WHERE wd.workflow_id = ? AND wd.subject_type = 'job'
             AND wd.decision_type IN ('conversation_start', 'send_text', 'job_completed')
             AND wd.action_result IN ('performed', 'pending', 'unknown')""",
        (WORKFLOW_ID, WORKFLOW_ID),
    ).fetchall()
    for row in rows:
        if str(row["subject_key"]) == subject:
            continue
        try:
            other_id = int(str(row["subject_key"]))
        except (TypeError, ValueError):
            continue
        if row["decision_type"] == "job_completed" and row["action_result"] == "performed":
            verified.add(other_id)
        elif row["action_result"] in {"pending", "unknown", "performed"}:
            active.add(other_id)
    return verified, active


def duplicate_job_skip_reason(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    company: str | None = None,
    contact: str | None = None,
    job_title: str | None = None,
    message_id: str | None = None,
    conversation_key: str | None = None,
) -> dict[str, Any] | None:
    """识别当前职位是否映射到其它职位已核验/正在处理的同一会话。

    只读汇总当前职位的显式身份、已保存职位身份、已有决定载荷和会话登记得到的
    候选 conversation_key，再与其它职位已核验问候（job_completed/jobs 完成字段/
    send_text performed）或仍活跃未决的发送/会话映射比对。命中返回稳定原因与
    脱敏证据（仅会话键哈希和职位主键），否则返回 None；不写库、不访问设备。
    """

    if type(job_id) is not int or job_id <= 0:
        return None
    keys: set[str] = set()
    explicit = _identity_conversation_key(
        company=company, contact=contact, job_title=job_title, message_id=message_id,
    )
    if explicit:
        keys.add(explicit)
    if isinstance(conversation_key, str) and conversation_key.startswith("boss:"):
        keys.add(conversation_key)
    job_row = conn.execute(
        "SELECT title, company, recruiter FROM jobs WHERE id = ? AND platform = 'boss'",
        (job_id,),
    ).fetchone()
    if job_row is not None:
        stored_key = _identity_conversation_key(
            company=job_row["company"], contact=job_row["recruiter"],
            job_title=job_row["title"],
        )
        if stored_key:
            keys.add(stored_key)
    for row in conn.execute(
        """SELECT decision_value FROM workflow_decisions
           WHERE workflow_id = ? AND subject_type = 'job' AND subject_key = ?
             AND decision_type IN ('conversation_start', 'send_text')""",
        (WORKFLOW_ID, str(job_id)),
    ).fetchall():
        stored_key = _decision_payload_conversation_key(row["decision_value"])
        if stored_key:
            keys.add(stored_key)
    for (key,) in conn.execute(
        """SELECT conversation_key FROM hr_conversations
           WHERE platform = 'boss' AND job_id = ?""",
        (job_id,),
    ).fetchall():
        if isinstance(key, str) and key.startswith("boss:"):
            keys.add(key)
    if not keys:
        return None

    verified_jobs, active_jobs = _other_job_greeting_sets(conn, job_id)
    verified_match: dict[str, Any] | None = None
    conflict_match: dict[str, Any] | None = None

    def _match(source: str, result: str, other_id: Any, key: str) -> dict[str, Any]:
        """构造单条脱敏命中证据，供决定载荷与结果说明复用。"""

        try:
            matched_id: Any = int(str(other_id))
        except (TypeError, ValueError):
            matched_id = str(other_id)
        return {
            "conversation_key": key,
            "matched_job_id": matched_id,
            "matched_source": source,
            "matched_action_result": result,
        }

    send_rows = conn.execute(
        """SELECT wd.subject_key, wd.action_result, wd.decision_value
           FROM workflow_decisions AS wd
           JOIN operation_records AS op ON op.operation_id = wd.operation_id
                AND op.workflow_id = ?
           WHERE wd.workflow_id = ? AND wd.subject_type = 'job'
             AND wd.decision_type = 'send_text'
             AND wd.action_result IN ('performed', 'pending', 'unknown')
           ORDER BY wd.id""",
        (WORKFLOW_ID, WORKFLOW_ID),
    ).fetchall()
    for row in send_rows:
        if str(row["subject_key"]) == str(job_id):
            continue
        key = _decision_payload_conversation_key(row["decision_value"])
        if key is None or key not in keys:
            continue
        evidence = _match("send_text", str(row["action_result"]), row["subject_key"], key)
        if row["action_result"] == "performed":
            if verified_match is None:
                verified_match = evidence
        elif conflict_match is None:
            conflict_match = evidence

    # 旧记录可能没有 send_text conversation_key 或会话行：按已核验职位自身身份映射补查。
    candidate_verified_jobs = verified_jobs
    for other_id in sorted(candidate_verified_jobs):
        row = conn.execute(
            "SELECT title, company, recruiter FROM jobs WHERE id = ? AND platform = 'boss'",
            (other_id,),
        ).fetchone()
        if row is None:
            continue
        key = _identity_conversation_key(
            company=row["company"], contact=row["recruiter"], job_title=row["title"],
        )
        if key is not None and key in keys and verified_match is None:
            verified_match = _match("job_identity", "performed", other_id, key)

    placeholders = ",".join("?" for _ in keys)
    conversation_rows = conn.execute(
        f"""SELECT conversation_key, job_id FROM hr_conversations
            WHERE platform = 'boss' AND conversation_key IN ({placeholders})""",
        tuple(sorted(keys)),
    ).fetchall()
    for row in conversation_rows:
        key = str(row["conversation_key"])
        other_id = row["job_id"]
        if other_id is None or int(other_id) == job_id:
            continue
        other_id = int(other_id)
        if other_id in verified_jobs:
            if verified_match is None:
                verified_match = _match("hr_conversation", "performed", other_id, key)
        elif other_id in active_jobs:
            if conflict_match is None:
                conflict_match = _match("hr_conversation", "active", other_id, key)

    if verified_match is not None:
        return {"reason": DUPLICATE_GREETING_VERIFIED_REASON, "evidence": verified_match}
    if conflict_match is not None:
        return {"reason": DUPLICATE_JOB_CONVERSATION_REASON, "evidence": conflict_match}
    return None


def record_duplicate_job_skip(
    ctx: RunContext,
    job_id: int,
    *,
    reason: str,
    evidence: dict[str, Any] | None = None,
) -> int:
    """幂等写入重复职位跳过审计决定，不改写原 conversation_start/send_text 记录。

    仅接受稳定重复原因码与脱敏证据；同职位已存在跳过决定时返回既有主键且零写库，
    写入失败抛 RecordError 供调用方在继续外部动作前暂停。
    """

    if type(job_id) is not int or job_id <= 0:
        raise RecordError("duplicate_job_id_invalid")
    if reason not in DUPLICATE_JOB_SKIP_REASONS:
        raise RecordError("duplicate_job_reason_invalid")
    if evidence is not None and not isinstance(evidence, dict):
        raise RecordError("duplicate_job_evidence_invalid")
    now = ctx.now_local()
    with transaction(ctx.connection):
        job = ctx.connection.execute(
            "SELECT id FROM jobs WHERE id = ? AND platform = 'boss'", (job_id,),
        ).fetchone()
        if job is None:
            raise RecordError("duplicate_job_unavailable")
        existing = ctx.connection.execute(
            """SELECT id FROM workflow_decisions
               WHERE workflow_id = ? AND subject_type = 'job' AND subject_key = ?
                 AND decision_type = ? AND action_result = 'not_performed'
               ORDER BY id LIMIT 1""",
            (WORKFLOW_ID, str(job_id), DUPLICATE_JOB_DECISION),
        ).fetchone()
        if existing is not None:
            return int(existing["id"])
        payload: dict[str, Any] = {"version": _HR_RECORD_VERSION, "reason": reason}
        if evidence is not None:
            payload["evidence"] = dict(evidence)
        decision = WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=WORKFLOW_ID,
            decision_type=DUPLICATE_JOB_DECISION,
            subject_type="job",
            subject_key=str(job_id),
            decision_value=_record_json(payload),
            authorized=True,
            authorization_source=ctx.authorization_source("job_send", True),
            authorization_note="duplicate_job_skipped",
            action_taken=False,
            action_result="not_performed",
            action_at=now,
            created_at=now,
            updated_at=now,
        )
        return int(insert_model(ctx.connection, decision))


def record_role_fit_skip(
    ctx: RunContext,
    job_id: int,
    *,
    reason: str,
    evidence: dict[str, Any] | None = None,
) -> int:
    """幂等写入岗位方向跳过审计决定，不改写原沟通/发送/unknown 记录。

    仅接受 mismatch/uncertain 稳定原因与脱敏证据；同职位已有记录时返回既有主键
    且零写库，写入失败抛 RecordError 供调用方在继续外部动作前暂停。
    """

    if type(job_id) is not int or job_id <= 0:
        raise RecordError("role_filter_job_id_invalid")
    if reason not in ROLE_FIT_SKIP_REASONS:
        raise RecordError("role_filter_reason_invalid")
    if evidence is not None and not isinstance(evidence, dict):
        raise RecordError("role_filter_evidence_invalid")
    now = ctx.now_local()
    with transaction(ctx.connection):
        job = ctx.connection.execute(
            "SELECT id FROM jobs WHERE id = ? AND platform = 'boss'", (job_id,),
        ).fetchone()
        if job is None:
            raise RecordError("role_filter_job_unavailable")
        existing = ctx.connection.execute(
            """SELECT id FROM workflow_decisions
               WHERE workflow_id = ? AND subject_type = 'job' AND subject_key = ?
                 AND decision_type = ? AND action_result = 'not_performed'
               ORDER BY id LIMIT 1""",
            (WORKFLOW_ID, str(job_id), JOB_ROLE_FILTER_DECISION),
        ).fetchone()
        if existing is not None:
            return int(existing["id"])
        payload: dict[str, Any] = {"version": _HR_RECORD_VERSION, "reason": reason}
        if evidence is not None:
            payload["evidence"] = dict(evidence)
        decision = WorkflowDecision(
            operation_id=ctx.operation_id,
            workflow_id=WORKFLOW_ID,
            decision_type=JOB_ROLE_FILTER_DECISION,
            subject_type="job",
            subject_key=str(job_id),
            decision_value=_record_json(payload),
            authorized=True,
            authorization_source=ctx.authorization_source("job_send", True),
            authorization_note="job_role_fit_skipped",
            action_taken=False,
            action_result="not_performed",
            action_at=now,
            created_at=now,
            updated_at=now,
        )
        return int(insert_model(ctx.connection, decision))


def job_decision_state(conn: sqlite3.Connection, job_id: int) -> str:
    """区分已完成、待核对、建议跳过、重复跳过、岗位方向跳过与尚未沟通职位。"""

    subject = str(job_id)
    rows = conn.execute(
        """SELECT decision_type, action_result, decision_value FROM workflow_decisions
           WHERE workflow_id = ? AND subject_type = 'job' AND subject_key = ? AND decision_type IN
             ('conversation_start', 'send_text', 'job_completed', ?, ?)""",
        (WORKFLOW_ID, subject, DUPLICATE_JOB_DECISION, JOB_ROLE_FILTER_DECISION),
    ).fetchall()
    if any(
        row[0] == DUPLICATE_JOB_DECISION and row[1] == "not_performed"
        for row in rows
    ):
        return "skipped_duplicate"
    for row in rows:
        if row[0] != JOB_ROLE_FILTER_DECISION or row[1] != "not_performed":
            continue
        try:
            payload = _decode_record_json(row[2])
        except RecordError:
            continue
        if payload.get("reason") == ROLE_MISMATCH_SKIP_REASON:
            return "skipped_role_mismatch"
        if payload.get("reason") == ROLE_UNCERTAIN_SKIP_REASON:
            return "skipped_role_uncertain"
    if any(row[0] == "job_completed" and row[1] == "performed" for row in rows):
        return "completed"
    if any(row[1] in {"pending", "unknown", "performed"} for row in rows):
        has_send_text = any(row[0] == "send_text" for row in rows)
        if has_send_text and duplicate_job_skip_reason(conn, job_id=job_id) is not None:
            return "skipped_duplicate"
        return "needs_reconciliation"
    for row in rows:
        if row[0] != "conversation_start" or row[1] != "not_performed":
            continue
        try:
            payload = _decode_record_json(row[2])
        except RecordError:
            continue
        if payload.get("reason") == JOB_MATCH_SKIP_REASON:
            return "skipped_mismatch"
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
    reason: str | None = None,
    evidence: dict[str, Any] | None = None,
) -> None:
    """写入动作实际结果；pending 或 unknown 永不伪装成未执行。

    ``device_operation_id``、``device_trace``、``reason`` 与脱敏 ``evidence``
    仅在调用方提供时写入决策 JSON 的顶层，缺省时不写该键，也从不写 null。
    """

    if device_trace is not None and not isinstance(device_trace, dict):
        raise RecordError("decision_device_trace_invalid")
    if evidence is not None and not isinstance(evidence, dict):
        raise RecordError("decision_evidence_invalid")
    now = ctx.now_local()
    with transaction(ctx.connection):
        row = ctx.connection.execute(
            """SELECT decision_value FROM workflow_decisions WHERE id = ? AND operation_id = ?""",
            (decision_id, ctx.operation_id),
        ).fetchone()
        if row is None:
            raise RecordError("decision_update_failed")
        if any(value is not None for value in (
            device_operation_id, device_trace, reason, evidence,
        )):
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
            if reason is not None:
                value["reason"] = reason
            if evidence is not None:
                value["evidence"] = dict(evidence)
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


def unknown_conversation_start_decisions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """返回新职位流程中仍为 unknown 的 conversation_start 决定及关联职位身份。"""

    rows = conn.execute(
        """SELECT wd.id AS decision_id, wd.operation_id, wd.subject_key,
                  j.id AS job_id, j.title, j.company, j.recruiter
           FROM workflow_decisions AS wd
           JOIN operation_records AS op ON op.operation_id = wd.operation_id
                  AND op.workflow_id = ?
           LEFT JOIN jobs AS j ON j.platform = 'boss'
                  AND CAST(wd.subject_key AS INTEGER) = j.id
           WHERE wd.workflow_id = ?
             AND wd.decision_type = 'conversation_start'
             AND wd.subject_type = 'job'
             AND wd.action_result = 'unknown'
           ORDER BY wd.id""",
        (WORKFLOW_ID, WORKFLOW_ID),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        try:
            job_id = int(str(row["subject_key"]).strip())
        except (TypeError, ValueError):
            job_id = 0
        if job_id <= 0 or row["job_id"] is None or int(row["job_id"]) != job_id:
            job_id = job_id if job_id > 0 else 0
        result.append({
            "decision_id": int(row["decision_id"]),
            "operation_id": str(row["operation_id"]),
            "job_id": job_id,
            "title": row["title"],
            "company": row["company"],
            "recruiter": row["recruiter"],
        })
    return result


def _conversation_start_recovery_state(
    conn: sqlite3.Connection,
    *,
    decision_id: int,
    job_id: int,
    operation_id: str | None = None,
) -> str:
    """校验 unknown conversation_start 决定身份、无已开聊/招呼冲突并返回状态。

    返回 ``ready`` 可收敛或 ``already_skipped``（已按不匹配建议跳过，幂等）。
    决定/operation/job 不匹配、非 unknown、已存在 performed/问候语/会话或其它
    冲突均抛稳定 ``RecordError``，调用方必须零写库保持 unknown。
    """

    if isinstance(decision_id, bool) or not isinstance(decision_id, int) or decision_id <= 0:
        raise RecordError("conversation_start_decision_unavailable")
    if isinstance(job_id, bool) or not isinstance(job_id, int) or job_id <= 0:
        raise RecordError("conversation_start_job_unavailable")
    row = conn.execute(
        """SELECT id, operation_id, decision_type, subject_type, subject_key,
                  decision_value, action_result
           FROM workflow_decisions WHERE id = ?""",
        (decision_id,),
    ).fetchone()
    if (
        row is None
        or row["decision_type"] != "conversation_start"
        or row["subject_type"] != "job"
        or str(row["subject_key"]) != str(job_id)
        or conn.execute(
            "SELECT 1 FROM workflow_decisions WHERE id = ? AND workflow_id = ?",
            (decision_id, WORKFLOW_ID),
        ).fetchone() is None
    ):
        raise RecordError("conversation_start_decision_mismatch")
    if operation_id is not None and str(row["operation_id"]) != str(operation_id):
        raise RecordError("conversation_start_operation_mismatch")
    operation = conn.execute(
        "SELECT workflow_id FROM operation_records WHERE operation_id = ?",
        (row["operation_id"],),
    ).fetchone()
    if operation is None or operation["workflow_id"] != WORKFLOW_ID:
        raise RecordError("conversation_start_operation_unavailable")
    job = conn.execute(
        "SELECT id, platform, title, company FROM jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    if job is None or job["platform"] != "boss" or not job["title"] or not job["company"]:
        raise RecordError("conversation_start_job_unavailable")
    subject = str(job_id)
    conflicts = conn.execute(
        """SELECT decision_type, action_result FROM workflow_decisions
           WHERE workflow_id = ? AND subject_type = 'job' AND subject_key = ?
             AND decision_type IN ('conversation_start', 'send_text', 'job_completed')""",
        (WORKFLOW_ID, subject),
    ).fetchall()
    if any(
        item["decision_type"] == "conversation_start" and item["action_result"] == "performed"
        for item in conflicts
    ):
        raise RecordError("conversation_start_already_performed")
    if any(
        item["decision_type"] == "conversation_start" and item["action_result"] == "pending"
        for item in conflicts
    ):
        raise RecordError("conversation_start_conflict")
    if any(
        item["decision_type"] == "send_text" for item in conflicts
    ) or any(
        item["decision_type"] == "job_completed" and item["action_result"] == "performed"
        for item in conflicts
    ):
        raise RecordError("conversation_start_greeting_present")
    job_state = conn.execute(
        """SELECT continue_clicked_at, communication_note FROM jobs WHERE id = ?""",
        (job_id,),
    ).fetchone()
    if job_state is not None and (
        job_state["continue_clicked_at"] or job_state["communication_note"]
    ):
        raise RecordError("conversation_start_greeting_present")
    if conn.execute(
        "SELECT 1 FROM hr_conversations WHERE platform = 'boss' AND job_id = ? LIMIT 1",
        (job_id,),
    ).fetchone() is not None:
        raise RecordError("conversation_start_already_performed")
    if row["action_result"] == "unknown":
        return "ready"
    if row["action_result"] == "not_performed":
        try:
            payload = _decode_record_json(row["decision_value"])
        except RecordError:
            payload = {}
        if payload.get("reason") == JOB_MATCH_SKIP_REASON:
            return "already_skipped"
    raise RecordError("conversation_start_not_unknown")


def conversation_start_recovery_status(
    conn: sqlite3.Connection,
    *,
    decision_id: int,
    job_id: int,
    operation_id: str | None = None,
) -> str:
    """只读核对待恢复 unknown conversation_start 的身份与冲突状态。"""

    return _conversation_start_recovery_state(
        conn, decision_id=decision_id, job_id=job_id, operation_id=operation_id,
    )


def converge_unknown_conversation_start(
    ctx: RunContext,
    *,
    decision_id: int,
    job_id: int,
    operation_id: str,
    reason: str = JOB_MATCH_SKIP_REASON,
    evidence: dict[str, Any] | None = None,
) -> str:
    """单事务把已核验的 unknown conversation_start 收敛为不匹配建议跳过。

    仅接受严格匹配的脱敏关闭/回详情证据；不修改 operation 终态或其它决定，
    重复执行已收敛记录返回 ``already_skipped`` 且零写入。
    """

    if reason != JOB_MATCH_SKIP_REASON:
        raise RecordError("conversation_start_recovery_reason_invalid")
    expected_keys = {
        "dialog", "identity_matched", "closed", "returned_to_detail", "close_clicks",
    }
    if (
        not isinstance(evidence, dict)
        or set(evidence) != expected_keys
        or evidence.get("dialog") != JOB_MATCH_SKIP_REASON
        or evidence.get("identity_matched") is not True
        or evidence.get("closed") is not True
        or evidence.get("returned_to_detail") is not True
        or type(evidence.get("close_clicks")) is not int
        or evidence.get("close_clicks") != 1
    ):
        raise RecordError("conversation_start_recovery_evidence_invalid")
    now = ctx.now_local()
    _begin_immediate(ctx.connection)
    try:
        status = _conversation_start_recovery_state(
            ctx.connection, decision_id=decision_id, job_id=job_id,
            operation_id=operation_id,
        )
        if status == "already_skipped":
            ctx.connection.commit()
            return "already_skipped"
        row = ctx.connection.execute(
            """SELECT decision_value, operation_id FROM workflow_decisions
               WHERE id = ? AND action_result = 'unknown'""",
            (decision_id,),
        ).fetchone()
        if row is None:
            raise RecordError("conversation_start_not_unknown")
        try:
            payload = _decode_record_json(row["decision_value"])
        except RecordError:
            original = row["decision_value"]
            payload = {
                "version": _HR_RECORD_VERSION,
                "original": original if isinstance(original, str) else None,
            }
        _append_decision_transition(payload, {
            "from": "unknown",
            "to": "not_performed",
            "reason": JOB_MATCH_SKIP_REASON,
            "at": now,
        })
        payload["reason"] = JOB_MATCH_SKIP_REASON
        payload["resolution"] = JOB_MATCH_SKIP_REASON
        payload["recovered_from_unknown"] = True
        payload["recovered_at"] = now
        payload["recovery_operation_id"] = ctx.operation_id
        payload["recovery_evidence"] = dict(evidence)
        encoded = _record_json(payload)
        cursor = ctx.connection.execute(
            """UPDATE workflow_decisions SET action_taken = 0, action_result = 'not_performed',
               action_at = ?, updated_at = ?, decision_value = ?
               WHERE id = ? AND operation_id = ? AND workflow_id = ?
                 AND decision_type = 'conversation_start' AND subject_type = 'job'
                 AND subject_key = ? AND action_result = 'unknown'""",
            (now, now, encoded, decision_id, operation_id, WORKFLOW_ID,
             str(job_id)),
        )
        if cursor.rowcount != 1:
            raise RecordError("conversation_start_decision_update_failed")
        ctx.connection.commit()
        return "converged"
    except RecordError:
        ctx.connection.rollback()
        raise
    except sqlite3.Error as error:
        ctx.connection.rollback()
        raise RecordError("conversation_start_recovery_failed") from error
    except Exception:
        ctx.connection.rollback()
        raise


def conversation_key_for_ref(ref: Any) -> str:
    """按当前会话引用派生稳定会话键；联系人缺失时抛稳定 RecordError。"""

    if not _conversation_key_text(getattr(ref, "contact", None)):
        raise RecordError("conversation_contact_unavailable")
    contact = _conversation_key_text(ref.contact)
    company = _conversation_key_text(ref.company)
    job_text = _conversation_key_text(ref.job)
    return (
        _contact_conversation_key(company, contact) if company
        else _job_conversation_key(contact, job_text) if job_text
        else _preview_conversation_key(contact, ref.message_id)
    )


def save_conversation_start(
    ctx: RunContext,
    job_id: int,
    start_result: object,
) -> str:
    """登记或更新新职位沟通会话，并返回其稳定会话键。"""

    ref = start_result.ref
    now = ctx.now_local()
    company = _conversation_key_text(ref.company)
    job_text = _conversation_key_text(ref.job)
    conversation_key = conversation_key_for_ref(ref)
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
