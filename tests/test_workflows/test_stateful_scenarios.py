"""跨 operation/跨 job 持久化脏状态场景回归：旧库时间戳、遗留 unknown、重复会话、出站同键复用与披露去重。"""

from __future__ import annotations

import hashlib
import json

from types import SimpleNamespace
from unittest.mock import patch

from actions.boss import (
    BossActionError,
    ConversationStartResult,
    JobDetail,
    JobMatchSuggestionRecoveryResult,
    JobRef,
    JobSummary,
    JobsSource,
    ListPage,
    PageKind,
    PageState,
    SendTextResult,
)
from actions.boss.messages import (
    ConversationRef,
    ConversationView,
    Message,
    MessageDirection,
    MessageType,
)
from actions.device.interface import DeviceState
from config.settings import Settings
from database.queries import boss_conversation_key
from llm.schemas import Profile, ProfileIdentity, ProfileSource
from scripts.init_database import validate_schema_report
from tests.support.clock import ClockTestCase
from tests.support.state import (
    DEFAULT_TIME,
    dirty_db,
    legacy_schema_sql,
    seed_conversation,
    seed_decision,
    seed_job,
    seed_job_alias,
    seed_job_discovery,
    seed_message,
    seed_operation,
    seed_unread_review,
    seed_unknown_conversation_start,
)
from tests.test_workflows.workflow_test_helpers import (
    DEFAULT_DISCLOSURE_TEXT,
    DEFAULT_GREETING_TEXT,
)
from workflows import records
from workflows.boss import unread_capture
from workflows.boss.hr_decision import decide_hr_intent
from workflows.boss.new_jobs import NEW_JOB_CHAIN_RESERVE_SECONDS, run_new_job_batch
from workflows.boss.unread_messages import (
    _disclosure_status,
    _recorded_outbound_for_conversation,
)
from workflows.context import RunContext
from workflows.unread_review import record_run_review

_TS = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$"


def _raw_decision(conn, decision_id: int) -> dict:
    """读取决定行全部列，供零写库与旧记录保留断言。"""

    row = conn.execute(
        "SELECT * FROM workflow_decisions WHERE id = ?", (decision_id,),
    ).fetchone()
    return dict(row) if row is not None else {}


def _raw_operation(conn, operation_id: str) -> dict:
    """读取 operation 行全部列，供旧运行终态保留断言。"""

    row = conn.execute(
        "SELECT * FROM operation_records WHERE operation_id = ?", (operation_id,),
    ).fetchone()
    return dict(row) if row is not None else {}


def _job_id(conn, stable_id: str) -> int:
    """按平台稳定 ID 读取已保存职位主键。"""

    row = conn.execute(
        "SELECT id FROM jobs WHERE dedupe_key = ?", (f"boss:platform:{stable_id}",),
    ).fetchone()
    return int(row[0])


def _summary(
    stable_id: str,
    *,
    title: str = "合成职位",
    company: str = "合成公司",
    recruiter: str | None = "合成招聘者",
    salary: str = "20-30K",
) -> JobSummary:
    """构造带平台稳定 ID 的合成职位摘要，合法覆盖列表可见身份。"""

    return JobSummary(
        ref=JobRef(
            stable_id=stable_id,
            title=title,
            company=company,
            recruiter=recruiter,
            source=JobsSource.NEW_NOTICE,
        ),
        salary=salary,
        location="深圳",
        experience=None,
        education=None,
        visible_attributes=(),
        missing_fields=(),
        unresolved_fields=(),
    )


def _detail(
    summary: JobSummary,
    *,
    ref: JobRef | None = None,
    description: str = "合成职位描述",
) -> JobDetail:
    """构造与摘要身份一致的合成详情，允许覆盖详情页可见身份字段。"""

    return JobDetail(
        ref=ref or summary.ref,
        salary=summary.salary,
        location="深圳",
        experience=None,
        education=None,
        description=description,
        communication_action="立即沟通",
        visible_text=(),
        missing_fields=(),
        field_conflicts=(),
        completeness="partial",
        completeness_evidence=(),
        scroll_attempted=False,
        scroll_changed=None,
        expanded=None,
    )


def _started_result(
    summary: JobSummary, *, mode: str = "new_job_contact",
) -> ConversationStartResult:
    """构造新职位或已有会话的合成沟通成功结果。"""

    ref = summary.ref
    return ConversationStartResult(
        ref=ConversationRef(
            contact=ref.recruiter or "合成招聘者",
            company=ref.company,
            job=ref.title,
        ),
        mode=mode,
        initial_messages=(),
        page=PageState(PageKind.CHAT, package="com.hpbr.bosszhipin"),
    )


def _dismissed_recovery() -> JobMatchSuggestionRecoveryResult:
    """构造动作层已关闭唯一不匹配建议层的稳定结果。"""

    return JobMatchSuggestionRecoveryResult(
        status="dismissed",
        reason="job_match_suggestion",
        page=PageState(PageKind.JOB_DETAIL, package="com.hpbr.bosszhipin"),
        close_clicks=1,
        identity_matched=True,
        dialog_present=True,
        returned_to_detail=True,
    )


def _recovery_error(reason: str) -> BossActionError:
    """构造带稳定原因且未标记副作用的恢复动作错误。"""

    return BossActionError(
        reason=reason, page=None, trace_id=None, operation_id="synthetic-recovery",
    )


class _PausedActions:
    """按脚本返回列表/详情/沟通/发送/恢复的新职位假动作，不接触设备。"""

    def __init__(
        self,
        summaries,
        details,
        *,
        started_by_stable=None,
        recover_outcomes=None,
        device_state=DeviceState.READY,
    ) -> None:
        """保存脚本化列表、详情、开聊结果与恢复结果，并记录调用顺序。"""

        self.summaries = tuple(summaries)
        self.details = dict(details)
        self.started_by_stable = dict(started_by_stable or {})
        self.recover_outcomes = dict(recover_outcomes or {})
        self.device_state = device_state
        self.calls: list[str] = []
        self.sent_texts: list[str] = []
        self.opened_stable_ids: list[str | None] = []
        self.started_stable_ids: list[str | None] = []
        self.recovered_refs: list[JobRef] = []
        self.device = SimpleNamespace(
            trace=SimpleNamespace(available=True),
            get_state=self._get_state,
        )

    def _get_state(self, *, timeout_s):
        """返回脚本化设备状态。"""

        return self.device_state

    def open_jobs(self, source, *, timeout_s):
        """返回新职位列表页。"""

        self.calls.append("open_jobs")
        return PageState(
            PageKind.JOBS, package="com.hpbr.bosszhipin", source=JobsSource.NEW_NOTICE,
        )

    def read_job_list(self, *, timeout_s):
        """返回脚本化职位摘要列表。"""

        self.calls.append("read_job_list")
        return ListPage(
            items=self.summaries, status="ready",
            source=JobsSource.NEW_NOTICE, changed=True,
        )

    def scroll_jobs(self, direction, *, timeout_s):
        """列表已到末尾，返回空的未变化页。"""

        self.calls.append("scroll_jobs")
        return ListPage(
            items=(), status="ready", source=JobsSource.NEW_NOTICE, changed=False,
        )

    def open_job(self, ref, *, timeout_s, **kwargs):
        """记录打开详情并按稳定 ID 返回脚本化详情。"""

        self.calls.append("open_job")
        self.opened_stable_ids.append(ref.stable_id)
        return self.details[ref.stable_id]

    def recover_job_match_suggestion(self, ref, *, timeout_s):
        """记录遗留 unknown 恢复动作，并按标题返回脚本结果或异常。"""

        self.calls.append("recover_job_match_suggestion")
        self.recovered_refs.append(ref)
        outcome = self.recover_outcomes.get(ref.title, self.recover_outcomes.get("*"))
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome is None:
            raise AssertionError("unexpected recovery call")
        return outcome

    def start_conversation(self, ref, *, timeout_s):
        """记录开聊动作，按脚本返回已有会话结果或默认新沟通结果。"""

        self.calls.append("start_conversation")
        self.started_stable_ids.append(ref.stable_id)
        outcome = self.started_by_stable.get(ref.stable_id)
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome is not None:
            return outcome
        return ConversationStartResult(
            ref=ConversationRef(
                contact=ref.recruiter or "合成招聘者",
                company=ref.company,
                job=ref.title,
            ),
            mode="new_job_contact",
            initial_messages=(),
            page=PageState(PageKind.CHAT, package="com.hpbr.bosszhipin"),
        )

    def send_text(
        self, ref, text, *, keyboard_package, timeout_s, verify_identity,
        replace_verified_draft_sha256=(),
    ):
        """记录发送动作并返回唯一新增出站核验成功结果。"""

        self.calls.append("send_text")
        self.sent_texts.append(text)
        return SendTextResult(
            "performed", None, 1, "not_needed", "not_needed",
            PageState(PageKind.CHAT, package="com.hpbr.bosszhipin"),
        )

    def return_to(self, target, *, timeout_s):
        """记录返回列表动作并返回新职位列表页。"""

        self.calls.append("return_to")
        return PageState(
            PageKind.JOBS, package="com.hpbr.bosszhipin", source=JobsSource.NEW_NOTICE,
        )


def _new_ctx(conn, operation_id: str) -> RunContext:
    """建立预算足够完成一次职位链路的新职位运行上下文。"""

    return RunContext(
        connection=conn,
        operation_id=operation_id,
        max_seconds=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
    )


def _run_batch(
    ctx: RunContext,
    actions: _PausedActions,
    *,
    batch_size: int = 1,
    greeting: str = "您好，这是合成招呼。",
):
    """用固定合成招呼运行新职位批次，冷却由 manual 跳过。"""

    return run_new_job_batch(
        ctx,
        actions,
        compose_greeting=lambda detail: greeting,
        keyboard_package="synthetic.ime",
        batch_size=batch_size,
        daily_job_limit=10,
        cooldown_minutes=30,
        manual_authorized=True,
    )


def _seed_completed_greeting(
    conn,
    *,
    job_id: int,
    title: str,
    company: str,
    recruiter: str,
    greeting: str = "您好，这是合成招呼。",
    alias_key: str | None = None,
) -> str:
    """写入其它职位已核验开聊加招呼完成的持久化现场，返回会话键。"""

    now = "2026-12-27T11:27:00+08:00"
    operation_id = f"op-old-completed-{job_id}"
    conversation_key = boss_conversation_key(company, recruiter)
    digest = hashlib.sha256(greeting.encode("utf-8")).hexdigest()
    seed_operation(
        conn, operation_id, started_at=now, ended_at=now,
        final_status="completed", final_reason="batch_size_reached", created_at=now,
    )
    seed_job(
        conn, job_id, dedupe_key=f"boss:platform:job-{job_id}", title=title,
        company=company, recruiter=recruiter, continue_clicked_at=now,
        communication_note="conversation_and_greeting_verified",
        first_seen_at=now, created_at=now, updated_at=now,
    )
    if alias_key is not None:
        seed_job_alias(
            conn, alias_key, job_id=job_id, listing_title=title,
            listing_company=company, created_at=now,
        )
    seed_job_discovery(
        conn, job_id=job_id, operation_id=operation_id,
        discovered_at=now, created_at=now,
    )
    seed_conversation(
        conn, conversation_key, contact_name=recruiter, company=company,
        position=title, job_id=job_id, created_at=now, updated_at=now,
    )
    seed_decision(
        conn, operation_id=operation_id, decision_type="conversation_start",
        subject_type="job", subject_key=str(job_id), decision_value="verified_job_detail",
        action_result="performed", action_taken=True, action_at=now, created_at=now,
    )
    seed_decision(
        conn, operation_id=operation_id, decision_type="send_text",
        subject_type="job", subject_key=str(job_id),
        decision_value=json.dumps({
            "sha256": digest, "characters": len(greeting),
            "conversation_key": conversation_key,
        }, sort_keys=True),
        action_result="performed", action_taken=True, action_at=now, created_at=now,
    )
    seed_decision(
        conn, operation_id=operation_id, decision_type="job_completed",
        subject_type="job", subject_key=str(job_id),
        decision_value="verified_outbound_message", action_result="performed",
        action_taken=True, action_at=now, created_at=now,
    )
    return conversation_key


def _seed_existing_unknown_send_job(
    conn,
    *,
    job_id: int,
    title: str,
    company: str,
    recruiter: str,
    conversation_key: str,
    greeting: str = "您好，这是合成招呼。",
) -> int:
    """写入重复职位已开聊但 send_text unknown 的遗留现场，返回决定主键。"""

    now = "2026-12-27T11:29:16+08:00"
    operation_id = f"op-old-ambiguous-{job_id}"
    digest = hashlib.sha256(greeting.encode("utf-8")).hexdigest()
    seed_operation(
        conn, operation_id, started_at=now, ended_at=now, final_status="paused",
        final_reason="new_outbound_message_ambiguous", created_at=now,
    )
    seed_job(
        conn, job_id, dedupe_key=f"boss:platform:job-{job_id}", title=title,
        company=company, recruiter=recruiter, last_opened_at=now,
        first_seen_at=now, created_at=now, updated_at=now,
    )
    seed_decision(
        conn, operation_id=operation_id, decision_type="conversation_start",
        subject_type="job", subject_key=str(job_id), decision_value="verified_job_detail",
        action_result="performed", action_taken=True, action_at=now, created_at=now,
    )
    return seed_decision(
        conn, operation_id=operation_id, decision_type="send_text",
        subject_type="job", subject_key=str(job_id),
        decision_value=json.dumps({
            "sha256": digest, "characters": len(greeting),
            "conversation_key": conversation_key,
        }, sort_keys=True),
        action_result="unknown", action_taken=True, action_at=now, created_at=now,
    )


def _chat_message(
    message_id: str | None,
    direction: MessageDirection,
    content: str,
    *,
    message_type: MessageType = MessageType.TEXT,
    order: int = 0,
) -> Message:
    """构造合成会话消息，供采集视口与披露状态场景使用。"""

    return Message(
        message_id=message_id,
        direction=direction,
        type=message_type,
        content=content,
        order=order,
    )


def _profile(disclosure: str = DEFAULT_DISCLOSURE_TEXT) -> Profile:
    """构造只含合成配置的最小画像，不读取本机画像或 .env。"""

    return Profile(
        schema_version=1,
        source=ProfileSource(kind="fact_list_markdown", revision=0),
        identity=ProfileIdentity(
            disclosure=disclosure,
            first_reply_order="answer_then_disclose",
        ),
        new_job_greeting=None,
        keeps_contact=False,
        facts=[],
    )


def _settings() -> Settings:
    """构造带合成模型配置的设置，不读取 .env 或真实模型。"""

    return Settings(
        llm_base_url="http://synthetic.test/v1",
        llm_model="synthetic-model",
        llm_api_key="synthetic-key",
    )


def _target_view() -> ConversationView:
    """构造单条 HR 文本入站视口作为 HR 决策目标。"""

    target = "方便介绍一下相关经历吗？"
    return ConversationView(
        ref=None,
        messages=(
            Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),
        ),
        read_scope="current_viewport",
        latest_tail_visible=True,
    )


def _decision_transport(reply_text: str):
    """构造返回固定合成草稿的传输替身，不访问网络或模型。"""

    output = {
        "intent": "interested",
        "response_mode": "draft",
        "sub_intents": [],
        "evidence": [{"message_key": "hr-1", "quote": "方便介绍一下相关经历吗？"}],
        "reply_text": reply_text,
        "human_reason": "",
        "human_reason_codes": [],
        "used_fact_keys": [],
        "missing_fact_keys": [],
    }

    def transport(_url, _headers, _body, _timeout):
        """返回预设合成草稿的 JSON 封套。"""

        content = json.dumps(output, ensure_ascii=False)
        envelope = json.dumps(
            {"choices": [{"message": {"content": content}}]},
            ensure_ascii=False,
        ).encode("utf-8")
        return 200, envelope

    return transport


def _decide(reply_text: str, profile: Profile, disclosure_status: str):
    """用固定合成草稿调用 HR 决策，不访问网络或真实模型。"""

    return decide_hr_intent(
        _target_view(),
        profile,
        _settings(),
        disclosure_status=disclosure_status,
        transport=_decision_transport(reply_text),
    )


def _seed_conversation_history(
    conn,
    index: int,
    *,
    outbound: str | None = None,
    contact_prefix: str = "合成联系人",
) -> str:
    """为披露状态场景创建独立会话及入站/可选出站记录，返回会话键。"""

    contact = f"{contact_prefix}{index}"
    company = f"合成公司{index}"
    key = boss_conversation_key(company, contact)
    seed_conversation(
        conn, key, contact_name=contact, company=company,
        position="合成职位", created_at=DEFAULT_TIME,
    )
    seed_message(
        conn, f"synthetic-in-{index}", conversation_key=key, direction="inbound",
        message_type="text", content="合成问题", classification="unread_hr_evidence_v1",
        reason_code="unread_inbound_message_evidence", observed_at=DEFAULT_TIME,
    )
    if outbound is not None:
        seed_message(
            conn, f"synthetic-out-{index}", conversation_key=key, direction="outbound",
            message_type="text", content=outbound,
            classification="unread_capture_outbound_v1",
            reason_code="unread_visible_outbound_message", observed_at=DEFAULT_TIME,
        )
    return key


def _status_from_db(
    conn, conversation_key: str, profile: Profile, *, history_start_visible: bool = True,
) -> str:
    """从真实数据库已记录出站计算披露状态，不访问设备或模型。"""

    recorded = _recorded_outbound_for_conversation(
        conn, {"conversation_key": conversation_key},
    )
    capture = {
        "conversation_key": conversation_key,
        "messages": [{"direction": "inbound", "content": "合成问题"}],
        "history_start_visible": history_start_visible,
    }
    return _disclosure_status(capture, profile, recorded_outbound=recorded)


class LegacySchemaReviewTimestampTests(ClockTestCase):
    """旧库 CURRENT_TIMESTAMP 默认值下多轮运行审核仍显式写本地 ISO 并保留旧行。"""

    def test_legacy_default_review_rounds_keep_schema_valid_and_old_rows(self) -> None:
        """旧默认值库多轮 record_run_review 写本地 ISO、幂等、旧 operation 保留且 schema 校验通过。"""

        self.assertIn("DEFAULT CURRENT_TIMESTAMP", legacy_schema_sql())
        existing = "2026-12-24T10:00:00+08:00"
        with dirty_db(legacy_operation_timestamp=True) as (conn, db_path):
            table_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'operation_records'",
            ).fetchone()["sql"]
            self.assertIn("DEFAULT CURRENT_TIMESTAMP", table_sql)

            seed_operation(
                conn, "op-existing", workflow_id=records.HR_WORKFLOW_ID,
                started_at=existing, ended_at=existing, final_status="completed",
                final_reason="existing", created_at=existing,
            )
            old_operation = _raw_operation(conn, "op-existing")

            first = record_run_review(
                db_path, kind="review_required", reason="identity_mismatch", category="B",
            )
            repeated = record_run_review(
                db_path, kind="review_required", reason="identity_mismatch", category="B",
            )
            second = record_run_review(
                db_path, kind="unknown_quarantine", reason="unread_messages_unknown",
                category="unknown",
            )

            operations = conn.execute(
                "SELECT * FROM operation_records ORDER BY rowid"
            ).fetchall()
            decisions = conn.execute(
                "SELECT operation_id, decision_value, created_at, updated_at"
                " FROM workflow_decisions WHERE decision_type = 'unread_review' ORDER BY id"
            ).fetchall()
            report = validate_schema_report(db_path)

            self.assertTrue(first["created"])
            self.assertFalse(repeated["created"])
            self.assertEqual(repeated["decision_id"], first["decision_id"])
            self.assertTrue(second["created"])
            self.assertNotEqual(second["decision_id"], first["decision_id"])
            self.assertEqual(len(operations), 3)
            self.assertEqual(dict(operations[0]), old_operation)
            self.assertEqual(operations[0]["operation_id"], "op-existing")
            for row in operations[1:]:
                self.assertEqual(row["workflow_id"], "auto_supervisor")
                self.assertEqual(row["final_status"], "completed")
                self.assertEqual(row["final_reason"], "review_recorded")
                self.assertEqual(row["started_at"], row["ended_at"])
                self.assertEqual(row["started_at"], row["created_at"])
                for key in ("started_at", "ended_at", "created_at"):
                    self.assertRegex(row[key], _TS)
            self.assertEqual(len(decisions), 2)
            self.assertEqual(len({row["operation_id"] for row in decisions}), 2)
            for row in decisions:
                self.assertRegex(row["created_at"], _TS)
                self.assertRegex(row["updated_at"], _TS)
                self.assertEqual(
                    json.loads(row["decision_value"])["created_at"], row["created_at"],
                )
            self.assertTrue(report["valid"], report["reason_codes"])
            self.assertNotIn("timestamp_format_mixed", report["reason_codes"])
            for column in ("started_at", "ended_at", "created_at"):
                formats = report["timestamp_formats"][f"operation_records.{column}"]
                self.assertEqual(formats["legacy_space_count"], 0)
                self.assertEqual(formats["local_iso_0800_count"], 3)
            for column in ("created_at", "updated_at"):
                formats = report["timestamp_formats"][f"workflow_decisions.{column}"]
                self.assertEqual(formats["legacy_space_count"], 0)
                self.assertEqual(formats["local_iso_0800_count"], 2)


class LegacyUnknownConversationStartScenarioTests(ClockTestCase):
    """遗留 unknown conversation_start 入口在可恢复/不可恢复/记录冲突下收敛或保持 unknown 并继续。"""

    def test_recoverable_unknown_converges_and_continues_batch(self) -> None:
        """现场核对关闭不匹配建议层后原子收敛为跳过，旧 operation 保留且下一职位正常发送。"""

        first = _summary("job-42", title="合成不匹配职位")
        second = _summary(
            "job-2", title="合成第二职位", company="合成第二公司",
            recruiter="合成第二招聘者",
        )
        with dirty_db() as (conn, _):
            decision_id = seed_unknown_conversation_start(
                conn, job_id=42, title=first.ref.title,
                company=first.ref.company, recruiter=first.ref.recruiter,
                dedupe_key="boss:platform:job-42",
            )
            old_operation = _raw_operation(conn, "op-old-paused")
            before = _raw_decision(conn, decision_id)
            ctx = _new_ctx(conn, "op-recoverable-run")
            actions = _PausedActions(
                [first, second],
                {
                    "job-42": _detail(first),
                    "job-2": _detail(second),
                },
                recover_outcomes={first.ref.title: _dismissed_recovery()},
            )
            result = _run_batch(ctx, actions, batch_size=1)

            self.assertEqual(result.status, "completed")
            self.assertEqual(result.reason, "batch_size_reached")
            self.assertEqual(result.errors, ())
            self.assertEqual(result.recovered_conversation_start, 1)
            self.assertEqual(result.skipped_mismatch, 1)
            self.assertEqual(result.greetings_sent, 1)
            self.assertEqual(actions.calls[0], "recover_job_match_suggestion")
            self.assertEqual(actions.recovered_refs[0].title, first.ref.title)
            self.assertEqual(actions.opened_stable_ids, ["job-2"])
            self.assertEqual(actions.started_stable_ids, ["job-2"])
            self.assertEqual(actions.calls.count("start_conversation"), 1)
            self.assertEqual(actions.calls.count("send_text"), 1)
            self.assertEqual(actions.sent_texts, ["您好，这是合成招呼。"])
            row = _raw_decision(conn, decision_id)
            self.assertNotEqual(row, before)
            self.assertEqual(row["operation_id"], "op-old-paused")
            self.assertEqual(row["action_result"], "not_performed")
            self.assertEqual(row["action_taken"], 0)
            payload = json.loads(row["decision_value"])
            self.assertEqual(payload["version"], 1)
            self.assertEqual(payload["original"], "verified_job_detail")
            self.assertEqual(payload["device_operation_id"], "op-12")
            self.assertEqual(payload["reason"], "job_match_suggestion")
            self.assertEqual(payload["resolution"], "job_match_suggestion")
            self.assertTrue(payload["recovered_from_unknown"])
            self.assertEqual(payload["recovery_operation_id"], ctx.operation_id)
            self.assertEqual(payload["recovery_evidence"], {
                "dialog": "job_match_suggestion", "identity_matched": True,
                "closed": True, "returned_to_detail": True, "close_clicks": 1,
            })
            self.assertEqual(payload["transitions"][-1]["from"], "unknown")
            self.assertEqual(payload["transitions"][-1]["to"], "not_performed")
            self.assertEqual(_raw_operation(conn, "op-old-paused"), old_operation)
            self.assertEqual(records.job_decision_state(conn, 42), "skipped_mismatch")
            self.assertEqual(
                records.job_decision_state(conn, _job_id(conn, "job-2")), "completed",
            )
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0], 0)

    def test_unrecoverable_unknown_scene_and_identity_failures_keep_unknown_and_continue(self) -> None:
        """聊天页现场或身份不符等恢复失败保持 unknown 零写库不重放，跳过该职位后继续下一职位。"""

        reasons = (
            "job_match_suggestion_page_mismatch",
            "job_match_suggestion_identity_mismatch",
            "unsupported_page",
            "job_match_suggestion_ambiguous",
        )
        for reason in reasons:
            with self.subTest(reason=reason):
                unknown = _summary("job-42", title="合成不匹配职位")
                eligible = _summary(
                    "job-99", title="合成后续职位", company="合成后续公司",
                    recruiter="合成后续招聘者",
                )
                with dirty_db() as (conn, _):
                    decision_id = seed_unknown_conversation_start(
                        conn, job_id=42, title=unknown.ref.title,
                        company=unknown.ref.company, recruiter=unknown.ref.recruiter,
                        dedupe_key="boss:platform:job-42",
                    )
                    old_operation = _raw_operation(conn, "op-old-paused")
                    before = _raw_decision(conn, decision_id)
                    ctx = _new_ctx(conn, f"op-recovery-fail-{reason}")
                    actions = _PausedActions(
                        [unknown, eligible],
                        {
                            "job-42": _detail(unknown),
                            "job-99": _detail(eligible),
                        },
                        recover_outcomes={unknown.ref.title: _recovery_error(reason)},
                    )
                    result = _run_batch(ctx, actions, batch_size=1)

                    self.assertEqual(result.status, "completed")
                    self.assertEqual(result.reason, "batch_size_reached")
                    self.assertEqual(result.errors, ())
                    self.assertFalse(result.effect_may_have_occurred)
                    self.assertEqual(result.recovered_conversation_start, 0)
                    self.assertEqual(result.skipped_reconciliation, 1)
                    self.assertEqual(result.greetings_sent, 1)
                    self.assertEqual(actions.sent_texts, ["您好，这是合成招呼。"])
                    self.assertEqual(actions.calls[0], "recover_job_match_suggestion")
                    self.assertEqual(actions.opened_stable_ids, ["job-99"])
                    self.assertEqual(actions.calls.count("start_conversation"), 1)
                    self.assertEqual(actions.calls.count("send_text"), 1)
                    self.assertEqual(_raw_decision(conn, decision_id), before)
                    self.assertEqual(_raw_operation(conn, "op-old-paused"), old_operation)
                    self.assertEqual(
                        records.job_decision_state(conn, 42), "needs_reconciliation",
                    )
                    self.assertEqual(
                        records.job_decision_state(conn, _job_id(conn, "job-99")),
                        "completed",
                    )
                    self.assertEqual(
                        conn.execute(
                            "SELECT COUNT(*) FROM workflow_decisions"
                            " WHERE subject_type = 'job' AND subject_key = '42'"
                            " AND action_result = 'performed'",
                        ).fetchone()[0],
                        0,
                    )
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0], 0,
                    )

    def test_unknown_record_conflict_skips_device_recovery_and_keeps_unknown(self) -> None:
        """已有 greeting/发送等身份冲突时不调用恢复动作、保持 unknown 零写库并继续后续职位。"""

        unknown = _summary("job-42", title="合成不匹配职位")
        eligible = _summary(
            "job-99", title="合成后续职位", company="合成后续公司",
            recruiter="合成后续招聘者",
        )
        with dirty_db() as (conn, _):
            decision_id = seed_unknown_conversation_start(
                conn, job_id=42, title=unknown.ref.title,
                company=unknown.ref.company, recruiter=unknown.ref.recruiter,
                dedupe_key="boss:platform:job-42",
            )
            conflicting_send_id = seed_decision(
                conn, operation_id="op-old-paused", decision_type="send_text",
                subject_type="job", subject_key="42", decision_value="synthetic",
                action_result="performed", action_taken=True,
                action_at=DEFAULT_TIME, created_at=DEFAULT_TIME,
            )
            old_operation = _raw_operation(conn, "op-old-paused")
            before_unknown = _raw_decision(conn, decision_id)
            before_send = _raw_decision(conn, conflicting_send_id)
            ctx = _new_ctx(conn, "op-recovery-conflict")
            actions = _PausedActions(
                [unknown, eligible],
                {
                    "job-42": _detail(unknown),
                    "job-99": _detail(eligible),
                },
                recover_outcomes={unknown.ref.title: _dismissed_recovery()},
            )
            result = _run_batch(ctx, actions, batch_size=1)

            self.assertEqual(result.status, "completed")
            self.assertEqual(result.reason, "batch_size_reached")
            self.assertEqual(result.errors, ())
            self.assertEqual(result.recovered_conversation_start, 0)
            self.assertEqual(result.skipped_reconciliation, 1)
            self.assertEqual(result.greetings_sent, 1)
            self.assertNotIn("recover_job_match_suggestion", actions.calls)
            self.assertEqual(actions.opened_stable_ids, ["job-99"])
            self.assertEqual(actions.sent_texts, ["您好，这是合成招呼。"])
            self.assertEqual(_raw_decision(conn, decision_id), before_unknown)
            self.assertEqual(_raw_decision(conn, conflicting_send_id), before_send)
            self.assertEqual(_raw_operation(conn, "op-old-paused"), old_operation)
            self.assertEqual(records.job_decision_state(conn, 42), "needs_reconciliation")
            self.assertEqual(
                records.job_decision_state(conn, _job_id(conn, "job-99")), "completed",
            )


class DuplicateConversationStatefulScenarioTests(ClockTestCase):
    """多个 job_id 映射同一 conversation_key 时在打开/开聊/发送前跳过并保留既有 unknown 记录。"""

    def test_duplicate_job_skips_before_open_records_audit_and_is_idempotent(self) -> None:
        """打开前识别同一会话已核验招呼，写 job_duplicate 审计、跳过不打开并可重复运行不重试。"""

        duplicate = _summary("job-199", title="重复职位")
        other = _summary(
            "job-200", title="另一职位", company="另一家公司", recruiter="另一位招聘者",
        )
        with dirty_db() as (conn, _):
            conversation_key = _seed_completed_greeting(
                conn, job_id=198, title="重复职位", company="合成公司",
                recruiter="合成招聘者", alias_key="synthetic-old-alias-198",
            )
            old_operation = _raw_operation(conn, "op-old-completed-198")
            old_job = dict(conn.execute("SELECT * FROM jobs WHERE id = 198").fetchone())
            old_alias = dict(conn.execute(
                "SELECT * FROM job_listing_aliases WHERE alias_key = 'synthetic-old-alias-198'",
            ).fetchone())
            ctx = _new_ctx(conn, "op-open-before-dup")
            actions = _PausedActions(
                [duplicate, other],
                {
                    "job-199": _detail(duplicate),
                    "job-200": _detail(other),
                },
            )
            result = _run_batch(ctx, actions, batch_size=1)

            self.assertEqual(result.status, "completed")
            self.assertEqual(result.reason, "batch_size_reached")
            self.assertEqual(result.errors, ())
            self.assertEqual(result.greetings_sent, 1)
            self.assertEqual(result.contacts_started, 1)
            self.assertEqual(result.skipped_duplicate, 1)
            self.assertEqual(result.duplicates_skipped, 1)
            self.assertEqual(result.skipped_completed, 0)
            self.assertEqual(result.skipped_reconciliation, 0)
            self.assertEqual(actions.opened_stable_ids, ["job-200"])
            self.assertEqual(actions.started_stable_ids, ["job-200"])
            self.assertEqual(actions.calls.count("open_job"), 1)
            self.assertEqual(actions.calls.count("start_conversation"), 1)
            self.assertEqual(actions.calls.count("send_text"), 1)
            self.assertEqual(actions.sent_texts, ["您好，这是合成招呼。"])
            duplicate_id = _job_id(conn, "job-199")
            rows = conn.execute(
                "SELECT decision_type, action_result, decision_value"
                " FROM workflow_decisions WHERE subject_key = ? ORDER BY id",
                (str(duplicate_id),),
            ).fetchall()
            self.assertEqual(
                [(row["decision_type"], row["action_result"]) for row in rows],
                [("job_duplicate", "not_performed")],
            )
            payload = json.loads(rows[0]["decision_value"])
            self.assertEqual(payload["reason"], "duplicate_greeting_already_verified")
            self.assertEqual(payload["evidence"]["matched_job_id"], 198)
            self.assertEqual(payload["evidence"]["conversation_key"], conversation_key)
            self.assertEqual(
                records.job_decision_state(conn, duplicate_id), "skipped_duplicate",
            )
            self.assertIsNone(conn.execute(
                "SELECT communication_note FROM jobs WHERE id = ?", (duplicate_id,),
            ).fetchone()[0])
            self.assertEqual(records.job_decision_state(conn, 198), "completed")
            self.assertEqual(_raw_operation(conn, "op-old-completed-198"), old_operation)
            self.assertEqual(
                dict(conn.execute("SELECT * FROM jobs WHERE id = 198").fetchone()), old_job,
            )
            self.assertEqual(
                dict(conn.execute(
                    "SELECT * FROM job_listing_aliases"
                    " WHERE alias_key = 'synthetic-old-alias-198'"
                ).fetchone()),
                old_alias,
            )

            repeat_ctx = _new_ctx(conn, "op-open-before-dup-repeat")
            repeat_actions = _PausedActions(
                [duplicate, other],
                {
                    "job-199": _detail(duplicate),
                    "job-200": _detail(other),
                },
            )
            repeat = _run_batch(repeat_ctx, repeat_actions, batch_size=1)
            self.assertEqual(repeat.status, "skipped")
            self.assertEqual(repeat.reason, "no_more_jobs")
            self.assertEqual(repeat.greetings_sent, 0)
            self.assertEqual(repeat.skipped_duplicate, 1)
            self.assertEqual(repeat.skipped_completed, 1)
            for forbidden in ("open_job", "start_conversation", "send_text"):
                self.assertNotIn(forbidden, repeat_actions.calls)
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM workflow_decisions"
                " WHERE subject_key = ? AND decision_type = 'job_duplicate'",
                (str(duplicate_id),),
            ).fetchone()[0], 1)
            self.assertEqual(_raw_operation(conn, "op-old-completed-198"), old_operation)
            self.assertEqual(
                dict(conn.execute("SELECT * FROM jobs WHERE id = 198").fetchone()), old_job,
            )

    def test_duplicate_job_skips_before_start_or_before_send_and_continues(self) -> None:
        """列表身份不足时在开聊前或开聊后发送前识别重复会话并跳过，不发送不产生 unknown。"""

        for stage in ("before_start", "before_send"):
            with self.subTest(stage=stage):
                duplicate = _summary(
                    "job-199", title="重复职位", company="合成公司", recruiter=None,
                )
                other = _summary(
                    "job-200", title="另一职位", company="另一家公司",
                    recruiter="另一位招聘者",
                )
                with dirty_db() as (conn, _):
                    conversation_key = _seed_completed_greeting(
                        conn, job_id=198, title="重复职位", company="合成公司",
                        recruiter="合成招聘者",
                    )
                    detail_ref = (
                        JobRef(
                            stable_id="job-199", title="重复职位", company="合成公司",
                            recruiter="合成招聘者", source=JobsSource.NEW_NOTICE,
                        )
                        if stage == "before_start"
                        else duplicate.ref
                    )
                    started_by_stable = (
                        {}
                        if stage == "before_start"
                        else {"job-199": _started_result(duplicate, mode="existing_conversation")}
                    )
                    ctx = _new_ctx(conn, f"op-dup-{stage}")
                    actions = _PausedActions(
                        [duplicate, other],
                        {
                            "job-199": _detail(duplicate, ref=detail_ref),
                            "job-200": _detail(other),
                        },
                        started_by_stable=started_by_stable,
                    )
                    result = _run_batch(ctx, actions, batch_size=1)

                    self.assertEqual(result.status, "completed")
                    self.assertEqual(result.reason, "batch_size_reached")
                    self.assertEqual(result.errors, ())
                    self.assertFalse(result.effect_may_have_occurred)
                    self.assertEqual(result.greetings_sent, 1)
                    self.assertEqual(result.contacts_started, 1)
                    self.assertEqual(result.skipped_duplicate, 1)
                    self.assertEqual(result.duplicates_skipped, 1)
                    self.assertEqual(actions.sent_texts, ["您好，这是合成招呼。"])
                    self.assertEqual(actions.opened_stable_ids, ["job-199", "job-200"])
                    if stage == "before_start":
                        self.assertEqual(actions.started_stable_ids, ["job-200"])
                        self.assertEqual(actions.calls.count("start_conversation"), 1)
                    else:
                        self.assertEqual(actions.started_stable_ids, ["job-199", "job-200"])
                        self.assertEqual(actions.calls.count("start_conversation"), 2)
                    self.assertEqual(actions.calls.count("send_text"), 1)
                    self.assertEqual(actions.calls.count("return_to"), 2)

                    duplicate_id = _job_id(conn, "job-199")
                    rows = conn.execute(
                        "SELECT decision_type, action_result, decision_value"
                        " FROM workflow_decisions WHERE subject_key = ? ORDER BY id",
                        (str(duplicate_id),),
                    ).fetchall()
                    expected_rows = (
                        [("job_duplicate", "not_performed")]
                        if stage == "before_start"
                        else [
                            ("conversation_start", "performed"),
                            ("job_duplicate", "not_performed"),
                        ]
                    )
                    self.assertEqual(
                        [(row["decision_type"], row["action_result"]) for row in rows],
                        expected_rows,
                    )
                    payload = json.loads(rows[-1]["decision_value"])
                    self.assertEqual(payload["reason"], "duplicate_greeting_already_verified")
                    self.assertEqual(payload["evidence"]["matched_job_id"], 198)
                    self.assertEqual(payload["evidence"]["conversation_key"], conversation_key)
                    self.assertEqual(conn.execute(
                        "SELECT COUNT(*) FROM workflow_decisions"
                        " WHERE subject_key = ? AND decision_type = 'send_text'",
                        (str(duplicate_id),),
                    ).fetchone()[0], 0)
                    self.assertEqual(
                        records.job_decision_state(conn, duplicate_id), "skipped_duplicate",
                    )
                    self.assertIsNone(conn.execute(
                        "SELECT communication_note FROM jobs WHERE id = ?", (duplicate_id,),
                    ).fetchone()[0])
                    self.assertEqual(
                        records.job_decision_state(conn, _job_id(conn, "job-200")), "completed",
                    )
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0], 0,
                    )

    def test_existing_unknown_send_duplicate_preserved_and_next_job_continues(self) -> None:
        """既有 send_text unknown 重复职位被跳过、原 unknown/审核项/旧 operation 保留且后续职位继续。"""

        duplicate = _summary("job-199", title="重复职位")
        other = _summary(
            "job-200", title="后续职位", company="后续公司", recruiter="后续招聘者",
        )
        with dirty_db() as (conn, _):
            conversation_key = _seed_completed_greeting(
                conn, job_id=198, title="重复职位", company="合成公司",
                recruiter="合成招聘者",
            )
            send_decision_id = _seed_existing_unknown_send_job(
                conn, job_id=199, title=duplicate.ref.title,
                company=duplicate.ref.company, recruiter=duplicate.ref.recruiter,
                conversation_key=conversation_key,
            )
            review_now = "2026-12-27T11:30:00+08:00"
            seed_operation(
                conn, "op-old-review", workflow_id="auto_supervisor",
                started_at=review_now, ended_at=review_now, final_status="halted",
                final_reason="unknown_quarantine", created_at=review_now,
            )
            review_id = seed_unread_review(
                conn, operation_id="op-old-review", kind="unknown_quarantine",
                reason="new_jobs_unknown", category="unknown", scope="job:199",
                created_at=review_now,
            )
            old_ambiguous_op = _raw_operation(conn, "op-old-ambiguous-199")
            before_unknown = _raw_decision(conn, send_decision_id)
            before_review = _raw_decision(conn, review_id)
            ctx = _new_ctx(conn, "op-dup-existing-unknown")
            actions = _PausedActions(
                [duplicate, other],
                {
                    "job-199": _detail(duplicate),
                    "job-200": _detail(other),
                },
            )
            result = _run_batch(ctx, actions, batch_size=1)

            self.assertEqual(result.status, "completed")
            self.assertEqual(result.reason, "batch_size_reached")
            self.assertEqual(result.errors, ())
            self.assertFalse(result.effect_may_have_occurred)
            self.assertEqual(result.greetings_sent, 1)
            self.assertEqual(result.skipped_duplicate, 1)
            self.assertEqual(result.skipped_completed, 0)
            self.assertEqual(result.skipped_reconciliation, 0)
            self.assertEqual(result.duplicates_skipped, 1)
            self.assertEqual(actions.opened_stable_ids, ["job-200"])
            self.assertEqual(actions.started_stable_ids, ["job-200"])
            self.assertEqual(actions.calls.count("open_job"), 1)
            self.assertEqual(actions.calls.count("start_conversation"), 1)
            self.assertEqual(actions.calls.count("send_text"), 1)
            self.assertEqual(_raw_decision(conn, send_decision_id), before_unknown)
            self.assertEqual(before_unknown["action_result"], "unknown")
            self.assertEqual(_raw_decision(conn, review_id), before_review)
            self.assertEqual(_raw_operation(conn, "op-old-ambiguous-199"), old_ambiguous_op)
            duplicate_id = _job_id(conn, "job-199")
            rows = conn.execute(
                "SELECT decision_type, action_result, decision_value"
                " FROM workflow_decisions WHERE subject_key = ? AND decision_type = 'job_duplicate'",
                (str(duplicate_id),),
            ).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(
                (rows[0]["decision_type"], rows[0]["action_result"]),
                ("job_duplicate", "not_performed"),
            )
            payload = json.loads(rows[0]["decision_value"])
            self.assertEqual(payload["reason"], "duplicate_greeting_already_verified")
            self.assertEqual(payload["evidence"]["matched_job_id"], 198)
            self.assertEqual(
                records.job_decision_state(conn, duplicate_id), "skipped_duplicate",
            )
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM workflow_decisions"
                " WHERE subject_key = ? AND decision_type = 'send_text'",
                (str(duplicate_id),),
            ).fetchone()[0], 1)
            self.assertIsNone(conn.execute(
                "SELECT communication_note FROM jobs WHERE id = ?", (duplicate_id,),
            ).fetchone()[0])
            self.assertEqual(
                records.job_decision_state(conn, _job_id(conn, "job-200")), "completed",
            )


class UnreadCaptureOutboundReuseTests(ClockTestCase):
    """未读采集遇到同键已记录出站时复用原分类/时间；身份或分类冲突拒绝且不写库。"""

    def _seed_capture_context(self, conn, now: str):
        """登记 unread_hr operation 与目标会话，返回上下文、引用和会话键。"""

        seed_operation(
            conn, "op-capture-1", workflow_id=records.HR_WORKFLOW_ID,
            platform="boss", started_at=now, created_at=now,
        )
        ctx = RunContext(connection=conn, operation_id="op-capture-1", max_seconds=600)
        ref = ConversationRef(contact="合成联系人", company="合成公司")
        with patch.object(RunContext, "now_local", return_value=now):
            conversation_key = records.register_boss_hr(ctx, ref)
        return ctx, ref, conversation_key

    def test_capture_reuses_recorded_outbound_same_key_without_rewrite(self) -> None:
        """同会话已有已核验/采集/顶部动作出站时，采集同键复用原分类与观察时间且不重复写入。"""

        now = "2026-12-28T09:00:00+08:00"
        old_time = "2026-12-26T08:49:00+08:00"
        with dirty_db() as (conn, _):
            ctx, ref, conversation_key = self._seed_capture_context(conn, now)
            messages = (
                _chat_message("synthetic-in", MessageDirection.INBOUND, "合成问题"),
                _chat_message("synthetic-out-verified", MessageDirection.OUTBOUND, "合成已核验回复"),
                _chat_message("synthetic-out-captured", MessageDirection.OUTBOUND, "合成采集回复"),
                _chat_message(
                    "synthetic-out-card", MessageDirection.OUTBOUND, "合成顶部动作卡片",
                    message_type=MessageType.CARD,
                ),
            )
            inbound_key = unread_capture.message_key_for(ref, conversation_key, messages[0])
            outbound_keys = [
                unread_capture.outbound_message_key_for_view(
                    ref, conversation_key, messages, index,
                )
                for index in (1, 2, 3)
            ]
            self.assertTrue(inbound_key)
            self.assertTrue(all(outbound_keys))
            seed_message(
                conn, outbound_keys[0], conversation_key=conversation_key,
                direction="outbound", message_type="text", content="合成已核验回复",
                classification="new_outbound_verified",
                reason_code="unread_hr_reply_verified", observed_at=old_time,
            )
            seed_message(
                conn, outbound_keys[1], conversation_key=conversation_key,
                direction="outbound", message_type="text", content="合成采集回复",
                classification="unread_capture_outbound_v1",
                reason_code="unread_visible_outbound_message", observed_at=old_time,
            )
            seed_message(
                conn, outbound_keys[2], conversation_key=conversation_key,
                direction="outbound", message_type="card", content="合成顶部动作卡片",
                classification="unread_capture_outbound_v1",
                reason_code="unread_visible_outbound_message", observed_at=old_time,
            )
            before_rows = [
                dict(row) for row in conn.execute(
                    "SELECT * FROM hr_messages ORDER BY id"
                ).fetchall()
            ]

            with patch.object(RunContext, "now_local", return_value=now):
                decision_id, observation_key, fresh = records.save_unread_observation(
                    ctx, {"ref": {}}, observation_key="boss:observation:synthetic-outbound-reuse",
                )
                self.assertTrue(fresh)
                view = ConversationView(
                    ref=ref, messages=messages, read_scope="current_viewport",
                    latest_tail_visible=True, history_start_visible=True,
                )
                prepared = unread_capture.prepare_capture({
                    "ctx": ctx, "ref": ref, "conversation_key": conversation_key,
                    "observation_key": observation_key,
                    "capture_key": unread_capture._capture_key(observation_key),
                    "decision_id": decision_id, "view": view,
                    "history": {"messages": [], "reached_top": True},
                })
                capture, entries = prepared["capture"], prepared["entries"]
                self.assertEqual(capture["result"], "performed")
                self.assertEqual(
                    [entry["direction"] for entry in entries],
                    ["inbound", "outbound", "outbound", "outbound"],
                )
                self.assertEqual(entries[0]["message_key"], inbound_key)
                self.assertEqual(
                    [entry["message_key"] for entry in entries[1:]], outbound_keys,
                )
                self.assertEqual(entries[-1]["message_type"], "card")
                unread_capture.commit_capture(ctx, decision_id, capture, entries)

                self.assertEqual(capture["evidence_saved_count"], 1)
                rows = conn.execute(
                    "SELECT * FROM hr_messages ORDER BY id"
                ).fetchall()
                self.assertEqual([dict(row) for row in rows[:3]], before_rows)
                self.assertEqual(len(rows), 4)
                inbound = rows[-1]
                self.assertEqual(
                    (inbound["message_key"], inbound["direction"], inbound["message_type"],
                     inbound["content"], inbound["classification"], inbound["reason_code"],
                     inbound["observed_at"]),
                    (inbound_key, "inbound", "text", "合成问题",
                     "unread_hr_evidence_v1", "unread_inbound_message_evidence", now),
                )
                outbound = rows[:3]
                self.assertEqual(
                    [row["classification"] for row in outbound],
                    ["new_outbound_verified", "unread_capture_outbound_v1",
                     "unread_capture_outbound_v1"],
                )
                self.assertEqual({row["observed_at"] for row in outbound}, {old_time})

                replay_now = "2026-12-28T09:05:00+08:00"
                with patch.object(RunContext, "now_local", return_value=replay_now):
                    unread_capture.commit_capture(ctx, decision_id, capture, entries)
                    self.assertEqual(capture["evidence_saved_count"], 0)
                    replay_rows = [
                        dict(row) for row in conn.execute(
                            "SELECT * FROM hr_messages ORDER BY id"
                        ).fetchall()
                    ]
                    self.assertEqual(replay_rows, [dict(row) for row in rows])
                    unread_capture.commit_capture(
                        ctx, decision_id, capture, entries, finalize=True,
                    )
                    discovery = conn.execute(
                        "SELECT action_result FROM workflow_decisions WHERE id = ?",
                        (decision_id,),
                    ).fetchone()[0]
                    self.assertEqual(discovery, "performed")
                    after_finalize = [
                        dict(row) for row in conn.execute(
                            "SELECT * FROM hr_messages ORDER BY id"
                        ).fetchall()
                    ]
                    self.assertEqual(after_finalize, replay_rows)

                    conflicting = [dict(entry) for entry in entries]
                    conflicting[-1]["content"] = "变化后的顶部动作卡片"
                    with self.assertRaises(records.RecordError) as caught:
                        unread_capture.commit_capture(
                            ctx, decision_id, capture, conflicting,
                        )
                    self.assertEqual(
                        caught.exception.reason, "hr_evidence_message_key_conflict",
                    )
                    self.assertEqual(
                        [dict(row) for row in conn.execute(
                            "SELECT * FROM hr_messages ORDER BY id"
                        ).fetchall()],
                        replay_rows,
                    )

    def test_capture_outbound_identity_and_classification_conflicts_rejected(self) -> None:
        """同键内容/类型/会话身份或分类不一致仍抛冲突，零写库且不改写既有行。"""

        now = "2026-12-28T10:00:00+08:00"
        with dirty_db() as (conn, _):
            ctx, _ref, conversation_key = self._seed_capture_context(conn, now)
            other_key = boss_conversation_key("另一公司", "另一联系人")
            seed_conversation(
                conn, other_key, contact_name="另一联系人", company="另一公司",
                position="另一职位", created_at=now,
            )
            seed_message(
                conn, "synthetic-manual-out", conversation_key=conversation_key,
                direction="outbound", message_type="text", content="合成人工出站",
                classification="manual_unverified_v1", observed_at=now,
            )
            seed_message(
                conn, "synthetic-verified-card", conversation_key=conversation_key,
                direction="outbound", message_type="card", content="合成已核验卡片",
                classification="new_outbound_verified", observed_at=now,
            )
            seed_message(
                conn, "synthetic-cross-conv", conversation_key=other_key,
                direction="outbound", message_type="text", content="跨会话出站",
                classification="new_outbound_verified",
                reason_code="unread_hr_reply_verified", observed_at=now,
            )
            seed_message(
                conn, "synthetic-content-out", conversation_key=conversation_key,
                direction="outbound", message_type="text", content="原始出站正文",
                classification="unread_capture_outbound_v1",
                reason_code="unread_visible_outbound_message", observed_at=now,
            )
            before_rows = [
                dict(row) for row in conn.execute(
                    "SELECT * FROM hr_messages ORDER BY id"
                ).fetchall()
            ]
            cases = (
                (
                    "classification_manual",
                    "synthetic-manual-out", "合成人工出站", "text",
                ),
                (
                    "classification_new_outbound_card",
                    "synthetic-verified-card", "合成已核验卡片", "card",
                ),
                (
                    "conversation_identity",
                    "synthetic-cross-conv", "跨会话出站", "text",
                ),
                (
                    "content_identity",
                    "synthetic-content-out", "不同出站正文", "text",
                ),
                (
                    "message_type_identity",
                    "synthetic-content-out", "原始出站正文", "image",
                ),
            )
            for name, key, content, message_type in cases:
                with self.subTest(case=name):
                    with self.assertRaises(records.RecordError) as caught:
                        records._save_hr_message(
                            ctx, conversation_key, key, content,
                            direction="outbound", message_type=message_type,
                        )
                    self.assertEqual(
                        caught.exception.reason, "hr_evidence_message_key_conflict",
                    )
                    self.assertEqual(
                        [dict(row) for row in conn.execute(
                            "SELECT * FROM hr_messages ORDER BY id"
                        ).fetchall()],
                        before_rows,
                    )


class DisclosureDedupStatefulScenarioTests(ClockTestCase):
    """持久化历史出站与本轮草稿的披露句判定、单次追加、去重及自定义披露保留。"""

    def test_recorded_outbound_history_disclosure_status_matrix(self) -> None:
        """历史完整披露/项目链接/主页招呼/自定义披露的披露状态判定正确且只读不写库。"""

        custom = "由合成自定义助手代为沟通"
        default_profile = _profile()
        custom_profile = _profile(disclosure=custom)
        scenarios = (
            ("full_disclosure", default_profile,
             f"首次回复。{DEFAULT_DISCLOSURE_TEXT}", "disclosed", None),
            ("project_link_only", default_profile,
             "项目实现：https://github.com/bin448482/job-agent", "disclosed", None),
            ("homepage_greeting_only", default_profile,
             DEFAULT_GREETING_TEXT, "not_disclosed", "unknown"),
            ("custom_disclosure", custom_profile,
             f"首次回复。{custom}", "disclosed", None),
            ("custom_not_default", default_profile,
             f"首次回复。{custom}", "not_disclosed", None),
        )
        with dirty_db() as (conn, _):
            for index, (name, profile, outbound, expected, hidden) in enumerate(scenarios):
                with self.subTest(scenario=name):
                    key = _seed_conversation_history(conn, index, outbound=outbound)
                    before_count = conn.execute(
                        "SELECT COUNT(*) FROM hr_messages",
                    ).fetchone()[0]
                    recorded = _recorded_outbound_for_conversation(
                        conn, {"conversation_key": key},
                    )
                    self.assertEqual(recorded, (outbound,))
                    self.assertEqual(_status_from_db(conn, key, profile), expected)
                    if hidden is not None:
                        self.assertEqual(
                            _status_from_db(
                                conn, key, profile, history_start_visible=False,
                            ),
                            hidden,
                        )
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0],
                        before_count,
                    )

    def test_draft_disclosure_append_once_dedupe_and_custom_preservation(self) -> None:
        """当前草稿重复披露去重、未披露只追加一次、已披露移除及自定义披露原样保留。"""

        custom = "由合成自定义助手代为沟通"
        default_profile = _profile()
        custom_profile = _profile(disclosure=custom)
        with dirty_db() as (conn, _):
            repeated = (
                f"好的，我可以简单介绍一下。"
                f"{DEFAULT_DISCLOSURE_TEXT}{DEFAULT_DISCLOSURE_TEXT}"
            )
            result = _decide(repeated, default_profile, "unknown")
            self.assertTrue(result.valid, result.error_code)
            expected = f"好的，我可以简单介绍一下。{DEFAULT_DISCLOSURE_TEXT}"
            self.assertEqual(result.decision.reply_text, expected)
            self.assertEqual(
                result.decision.reply_text.count(DEFAULT_DISCLOSURE_TEXT), 1,
            )
            self.assertEqual(
                result.decision.reply_text.count("https://github.com/bin448482/job-agent"),
                1,
            )

            key = _seed_conversation_history(conn, 20, outbound=DEFAULT_GREETING_TEXT)
            status = _status_from_db(conn, key, default_profile)
            self.assertEqual(status, "not_disclosed")
            first_round = _decide("好的，我可以简单介绍一下。", default_profile, status)
            self.assertTrue(first_round.valid, first_round.error_code)
            self.assertEqual(first_round.decision.reply_text, expected)
            self.assertEqual(
                first_round.decision.reply_text.count(DEFAULT_DISCLOSURE_TEXT), 1,
            )

            seed_message(
                conn, "synthetic-round2-out", conversation_key=key,
                direction="outbound", message_type="text",
                content=first_round.decision.reply_text,
                classification="new_outbound_verified",
                reason_code="unread_hr_reply_verified", observed_at=DEFAULT_TIME,
            )
            next_status = _status_from_db(conn, key, default_profile)
            self.assertEqual(next_status, "disclosed")
            second_round = _decide(
                f"第二轮介绍。{DEFAULT_DISCLOSURE_TEXT}", default_profile, next_status,
            )
            self.assertTrue(second_round.valid, second_round.error_code)
            self.assertEqual(second_round.decision.reply_text, "第二轮介绍")
            self.assertNotIn("github.com", second_round.decision.reply_text)

            disclosed_key = _seed_conversation_history(
                conn, 21, outbound=f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",
            )
            disclosed_status = _status_from_db(conn, disclosed_key, default_profile)
            self.assertEqual(disclosed_status, "disclosed")
            stripped = _decide(
                f"好的，我可以简单介绍一下。{DEFAULT_DISCLOSURE_TEXT}",
                default_profile, disclosed_status,
            )
            self.assertTrue(stripped.valid, stripped.error_code)
            self.assertEqual(stripped.decision.reply_text, "好的，我可以简单介绍一下")
            self.assertNotIn("github.com", stripped.decision.reply_text)

            custom_key = _seed_conversation_history(
                conn, 22, outbound=DEFAULT_GREETING_TEXT,
            )
            custom_status = _status_from_db(conn, custom_key, custom_profile)
            self.assertEqual(custom_status, "not_disclosed")
            custom_appended = _decide(
                f"好的，我可以简单介绍一下。{custom}{custom}",
                custom_profile, custom_status,
            )
            self.assertTrue(custom_appended.valid, custom_appended.error_code)
            self.assertEqual(
                custom_appended.decision.reply_text,
                f"好的，我可以简单介绍一下。{custom}",
            )
            self.assertEqual(
                custom_appended.decision.reply_text.count(custom), 1,
            )
            self.assertNotIn(DEFAULT_DISCLOSURE_TEXT, custom_appended.decision.reply_text)

            custom_history_key = _seed_conversation_history(
                conn, 23, outbound=f"首次回复。{custom}",
            )
            custom_history_status = _status_from_db(
                conn, custom_history_key, custom_profile,
            )
            self.assertEqual(custom_history_status, "disclosed")
            custom_removed = _decide(
                f"好的，我可以简单介绍一下。{custom}",
                custom_profile, custom_history_status,
            )
            self.assertTrue(custom_removed.valid, custom_removed.error_code)
            self.assertEqual(
                custom_removed.decision.reply_text, "好的，我可以简单介绍一下",
            )
            self.assertNotIn(custom, custom_removed.decision.reply_text)
