"""验证新职位关闭页、预算预留、重复会话跳过与简历发送后确认。"""

import hashlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from actions.boss import (
    ConversationStartResult,
    JobDetail,
    JobRef,
    JobSummary,
    JobsSource,
    ListPage,
    PageKind,
    PageState,
    SendTextResult,
)
from actions.boss.messages import ConversationRef
from actions.boss import BossActionError, JobMatchSuggestionRecoveryResult
from actions.device.interface import DeviceError, DeviceState
from database.models import (
    HRConversation,
    Job,
    OperationRecord,
    WorkflowDecision as WorkflowDecisionRecord,
)
from database.queries import insert_model, open_db, transaction
from llm.schemas import Profile, ProfileFact, ProfileIdentity, ProfileSource
from workflows import records
from workflows.boss.new_jobs import NEW_JOB_CHAIN_RESERVE_SECONDS, run_new_job_batch
from workflows.boss.unread import helpers as unread_helpers
from workflows.context import RunContext


class NewJobClosedPageTests(unittest.TestCase):
    """详情页明确关闭时按结构文本跳过，视觉审核保留为回退。"""

    def _settings(self):
        """构造只需 BOSS 包名的合成设置。"""

        return SimpleNamespace(boss_package="com.hpbr.bosszhipin")

    def _ctx(self):
        """构造带剩余预算的最小运行上下文替身。"""

        return SimpleNamespace(remaining_seconds=lambda: 60, timeout_s=60)

    def test_closed_markers_in_xml_are_detected_without_communication_button(self) -> None:
        """关闭文案（该职位已关闭/停止招聘）才命中；可沟通页与空 XML 不命中。"""

        from workflows.boss import new_jobs as new_jobs_module

        cases = (
            ('<hierarchy><node text="该职位已关闭"/></hierarchy>', True),
            ('<hierarchy><node text="停止招聘"/></hierarchy>', True),
            ('<hierarchy><node text="立即沟通"/></hierarchy>', False),
            ("", False),
        )
        for xml, expected in cases:
            with self.subTest(xml=xml):
                self.assertIs(new_jobs_module._job_closed_by_xml(xml), expected)

    def test_structural_closed_skips_visual_model(self) -> None:
        """结构关闭文案命中时直接返回，不调用视觉审核。"""

        from workflows.boss import new_jobs as new_jobs_module

        frame = SimpleNamespace(
            ui_xml='<hierarchy><node text="该职位已关闭"/></hierarchy>',
            reference="frame-1",
        )
        with patch.object(new_jobs_module, "capture_frame", return_value=frame), \
                patch.object(
                    new_jobs_module, "review_stage",
                    side_effect=AssertionError("structural closed must not call model"),
                ):
            closed = new_jobs_module._job_closed_by_vision(
                self._ctx(), SimpleNamespace(), settings=self._settings(),
                store=SimpleNamespace(), transport=None, prompt_dir=None,
            )
        self.assertTrue(closed)

    def test_non_closed_page_falls_back_to_visual_review(self) -> None:
        """无关闭文案时仍只看视觉审核的 matched + job_closed 结论。"""

        from workflows.boss import new_jobs as new_jobs_module

        frame = SimpleNamespace(
            ui_xml='<hierarchy><node text="职位详情"/></hierarchy>', reference="frame-2",
        )
        for observation, expected in (
            (SimpleNamespace(decision="matched", observed_page="job_closed"), True),
            (SimpleNamespace(decision="open", observed_page="job_open"), False),
        ):
            with self.subTest(observation=observation):
                result = SimpleNamespace(status="passed", observation=observation)
                with patch.object(
                    new_jobs_module, "capture_frame", return_value=frame,
                ), patch.object(new_jobs_module, "review_stage", return_value=result):
                    closed = new_jobs_module._job_closed_by_vision(
                        self._ctx(), SimpleNamespace(), settings=self._settings(),
                        store=SimpleNamespace(), transport=None, prompt_dir=None,
                    )
                self.assertIs(closed, expected)


class NewJobBudgetReserveTests(unittest.TestCase):
    """验证新职位批次在剩余预算不足以完成完整链路时，于外部副作用前干净收尾。"""

    def _summary(
        self, stable_id: str, title: str = "合成职位", *,
        company: str = "合成公司", recruiter: str | None = "合成招聘者",
        salary: str = "20-30K",
    ) -> JobSummary:
        """构造带平台稳定 ID 的合成职位摘要，身份可确定性复用。"""

        return JobSummary(
            ref=JobRef(
                stable_id=stable_id, title=title, company=company,
                recruiter=recruiter, source=JobsSource.NEW_NOTICE,
            ),
            salary=salary, location="深圳", experience=None, education=None,
            visible_attributes=(), missing_fields=(), unresolved_fields=(),
        )

    def _detail(
        self, summary: JobSummary, *, description: str = "合成职位描述",
        salary: str | None = None,
    ) -> JobDetail:
        """构造与摘要身份一致的合成详情，供保存与沟通前置使用。"""

        return JobDetail(
            ref=summary.ref, salary=salary if salary is not None else summary.salary,
            location="深圳", experience=None,
            education=None, description=description, communication_action="立即沟通",
            visible_text=(), missing_fields=(), field_conflicts=(),
            completeness="partial", completeness_evidence=(),
            scroll_attempted=False, scroll_changed=None, expanded=None,
        )

    def _started(self, summary: JobSummary) -> ConversationStartResult:
        """构造新沟通成功结果，仅用于驱动后续发送。"""

        return ConversationStartResult(
            ref=ConversationRef(
                contact=summary.ref.recruiter or "合成招聘者",
                company=summary.ref.company, job=summary.ref.title,
            ),
            mode="new_job_contact", initial_messages=(),
            page=PageState(PageKind.CHAT, package="com.hpbr.bosszhipin"),
        )

    def _ctx(self, *, max_seconds: int, remaining: float,
             operation_id: str = "op-budget-reserve") -> RunContext:
        """建立内存业务库，返回可脚本化剩余预算的运行上下文。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)

        class _ScriptedContext(RunContext):
            """用固定/可变动余量替代单调时钟，避免依赖真实耗时。"""

            def remaining_seconds(self) -> float:
                return self.budget

        ctx = _ScriptedContext(
            connection=connection, operation_id=operation_id, max_seconds=max_seconds,
        )
        ctx.budget = remaining
        return ctx

    def _actions(self, *, summaries, details, ctx=None, budget_after_first=None,
                 start_outcomes=None, send_outcome=None, recover_outcome=None,
                 recover_outcomes=None, device_state=DeviceState.READY,
                 get_state_error=None):
        """构造新职位 fake actions，记录动作调用并按脚本更新剩余预算。"""

        started_map = {summary.ref.stable_id: self._started(summary) for summary in summaries}
        outcomes = start_outcomes or {}

        class _FakeActions:
            """按脚本返回列表/详情/沟通/发送，不接触设备或 ADB。"""

            def __init__(self) -> None:
                self.calls: list[str] = []
                self.sent_texts: list[str] = []
                self.started_stable_ids: list[str | None] = []
                self.opened_stable_ids: list[str | None] = []
                self.recovered_refs: list[JobRef] = []
                self.device = SimpleNamespace(
                    trace=SimpleNamespace(available=True),
                    get_state=self._get_state,
                )

            def _get_state(self, *, timeout_s):
                """按脚本返回设备状态或抛出预置设备错误。"""

                if isinstance(get_state_error, BaseException):
                    raise get_state_error
                return device_state

            def open_jobs(self, source, *, timeout_s):
                self.calls.append("open_jobs")
                return PageState(
                    PageKind.JOBS, package="com.hpbr.bosszhipin",
                    source=JobsSource.NEW_NOTICE,
                )

            def read_job_list(self, *, timeout_s):
                self.calls.append("read_job_list")
                return ListPage(
                    items=tuple(summaries), status="ready",
                    source=JobsSource.NEW_NOTICE, changed=True,
                )

            def scroll_jobs(self, direction, *, timeout_s):
                self.calls.append("scroll_jobs")
                return ListPage(
                    items=(), status="ready", source=JobsSource.NEW_NOTICE, changed=False,
                )

            def open_job(self, ref, *, timeout_s, **kwargs):
                self.calls.append("open_job")
                self.opened_stable_ids.append(ref.stable_id)
                return details[ref.stable_id]

            def recover_job_match_suggestion(self, ref, *, timeout_s):
                self.calls.append("recover_job_match_suggestion")
                self.recovered_refs.append(ref)
                if recover_outcomes is not None:
                    outcome = recover_outcomes.get(ref.title)
                    if outcome is None:
                        raise AssertionError("unexpected recovery call")
                else:
                    outcome = recover_outcome
                if isinstance(outcome, BaseException):
                    raise outcome
                if outcome is None:
                    raise AssertionError("unexpected recovery call")
                return outcome

            def start_conversation(self, ref, *, timeout_s):
                self.calls.append("start_conversation")
                self.started_stable_ids.append(ref.stable_id)
                outcome = outcomes.get(ref.stable_id)
                if isinstance(outcome, BaseException):
                    raise outcome
                if outcome is not None:
                    return outcome
                return started_map[ref.stable_id]

            def send_text(
                self, ref, text, *, keyboard_package, timeout_s, verify_identity,
                replace_verified_draft_sha256=(),
            ):
                self.calls.append("send_text")
                self.sent_texts.append(text)
                if isinstance(send_outcome, BaseException):
                    raise send_outcome
                if send_outcome is not None:
                    return send_outcome
                return self._sent_result()

            def _sent_result(self):
                """返回已核验发送结果，避免在 fake 内部重复构造。"""

                return SendTextResult(
                    "performed", None, 1, "not_needed", "not_needed",
                    PageState(PageKind.CHAT, package="com.hpbr.bosszhipin"),
                )

            def return_to(self, target, *, timeout_s):
                self.calls.append("return_to")
                if ctx is not None and budget_after_first is not None \
                        and self.calls.count("return_to") == 1:
                    ctx.budget = budget_after_first
                return PageState(
                    PageKind.JOBS, package="com.hpbr.bosszhipin",
                    source=JobsSource.NEW_NOTICE,
                )

        return _FakeActions()

    def _run(
        self, ctx, actions, *, batch_size: int = 1, compose_greeting=None,
        profile=None,
    ) -> object:
        """以固定合成招呼运行一次批次，冷却由 manual 跳过。"""

        return run_new_job_batch(
            ctx, actions,
            compose_greeting=compose_greeting
            or (lambda detail: "您好，这是合成招呼。"),
            keyboard_package="synthetic.ime",
            batch_size=batch_size,
            daily_job_limit=10,
            cooldown_minutes=30,
            manual_authorized=True,
            profile=profile,
        )

    def _operation(self, ctx: RunContext):
        """读取本次运行的终态、原因与计数明细。"""

        return ctx.connection.execute(
            "SELECT final_status, final_reason, run_detail FROM operation_records "
            "WHERE operation_id = ?", (ctx.operation_id,),
        ).fetchone()

    def _decision_counts(self, ctx: RunContext) -> dict[str, int]:
        """按决定类型统计本次运行的审计行数。"""

        return {
            row[0]: row[1]
            for row in ctx.connection.execute(
                "SELECT decision_type, COUNT(*) FROM workflow_decisions "
                "WHERE operation_id = ? GROUP BY decision_type", (ctx.operation_id,),
            ).fetchall()
        }

    def test_insufficient_budget_stops_before_any_job_side_effect(self):
        """预算低于余量时在 open_job 前干净收尾，不产生沟通/发送动作或未决决定。"""

        for remaining in (30.0, float(NEW_JOB_CHAIN_RESERVE_SECONDS)):
            with self.subTest(remaining=remaining):
                summary = self._summary("platform-budget-insufficient")
                ctx = self._ctx(max_seconds=600, remaining=remaining)
                actions = self._actions(
                    summaries=[summary],
                    details={summary.ref.stable_id: self._detail(summary)},
                )
                result = self._run(ctx, actions)

                self.assertEqual(result.status, "paused")
                self.assertEqual(result.reason, "time_budget_reached")
                self.assertEqual(result.greetings_sent, 0)
                self.assertEqual(result.contacts_started, 0)
                self.assertEqual(result.jobs_saved, 1)
                self.assertEqual(result.errors, ())
                # 没有派发任何职位外部副作用动作。
                for forbidden in ("open_job", "start_conversation", "send_text", "return_to"):
                    self.assertNotIn(forbidden, actions.calls)
                # 已发现但不打开：不产生沟通/发送决定。
                decision_counts = self._decision_counts(ctx)
                self.assertEqual(decision_counts.get("conversation_start", 0), 0)
                self.assertEqual(decision_counts.get("send_text", 0), 0)
                operation = self._operation(ctx)
                self.assertEqual(operation["final_status"], "closed")
                self.assertEqual(operation["final_reason"], "time_budget_reached")
                self.assertEqual(json.loads(operation["run_detail"]), {"jobs_completed": 0})

    def test_sufficient_budget_runs_full_job_chain(self):
        """预算高于余量时完整执行发现、打开、沟通、发送与返回流程。"""

        summary = self._summary("platform-budget-enough")
        ctx = self._ctx(max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60)
        actions = self._actions(
            summaries=[summary],
            details={summary.ref.stable_id: self._detail(summary)},
        )
        result = self._run(ctx, actions, batch_size=1)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "batch_size_reached")
        self.assertEqual(result.greetings_sent, 1)
        self.assertEqual(result.contacts_started, 1)
        self.assertEqual(actions.calls.count("open_job"), 1)
        self.assertEqual(actions.calls.count("start_conversation"), 1)
        self.assertEqual(actions.calls.count("send_text"), 1)
        self.assertEqual(actions.calls.count("return_to"), 1)
        decision_counts = self._decision_counts(ctx)
        self.assertEqual(decision_counts.get("conversation_start"), 1)
        self.assertEqual(decision_counts.get("send_text"), 1)
        self.assertEqual(decision_counts.get("job_completed"), 1)
        self.assertEqual(self._operation(ctx)["final_status"], "completed")

    def test_default_homepage_greeting_sent_without_disclosure_or_github(self):
        """新职位流程只发送画像/通用招呼，不附带披露句或 GitHub 项目链接。"""

        from workflows.llm import DEFAULT_GREETING, compose_greeting as compose_profile_greeting

        disclosure = (
            "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），"
            "代为与您沟通。项目实现：https://github.com/bin448482/job-agent"
        )
        empty_greeting = Profile(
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
        homepage_profile = Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure=disclosure,
                first_reply_order="answer_then_disclose",
            ),
            new_job_greeting=DEFAULT_GREETING,
            keeps_contact=False,
            facts=[],
        )
        for name, profile in (
            ("no_profile", None),
            ("empty_greeting", empty_greeting),
            ("synthetic_profile", homepage_profile),
        ):
            with self.subTest(profile=name):
                summary = self._summary(f"platform-greeting-{name}")
                ctx = self._ctx(
                    max_seconds=600,
                    remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
                )
                actions = self._actions(
                    summaries=[summary],
                    details={summary.ref.stable_id: self._detail(summary)},
                )
                result = self._run(
                    ctx, actions,
                    compose_greeting=lambda detail: compose_profile_greeting(profile),
                )

                self.assertEqual(result.status, "completed")
                self.assertEqual(result.greetings_sent, 1)
                self.assertEqual(actions.sent_texts, [DEFAULT_GREETING])
                self.assertEqual(actions.sent_texts[0], compose_profile_greeting(profile))
                self.assertIn("www.miidea.top", actions.sent_texts[0])
                self.assertNotIn("github.com", actions.sent_texts[0])
                self.assertNotIn("项目实现", actions.sent_texts[0])
                self.assertNotEqual(actions.sent_texts[0], disclosure)

    def _seed_unknown_conversation_start(
        self, ctx, *, job_id: int = 42,
        title: str = "合成职位", company: str = "合成公司",
        recruiter: str = "合成招聘者", dedupe_key: str = "boss:platform:job-42",
        extra_rows=(), operation_id: str = "op-old-paused",
    ) -> int:
        """建立遗留 unknown conversation_start 现场，返回决定主键。"""

        now = "2026-12-26T10:00:00+08:00"
        with transaction(ctx.connection):
            insert_model(ctx.connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.WORKFLOW_ID, started_at=now, ended_at=now,
                final_status="paused", final_reason="timeout",
            ))
            insert_model(ctx.connection, Job(
                id=job_id, dedupe_key=dedupe_key, platform="boss",
                title=title, company=company, recruiter=recruiter,
                first_seen_at=now, last_seen_at=now,
            ))
            decision_id = int(insert_model(ctx.connection, WorkflowDecisionRecord(
                operation_id=operation_id, workflow_id=records.WORKFLOW_ID,
                decision_type="conversation_start", subject_type="job",
                subject_key=str(job_id),
                decision_value=(
                    '{"device_operation_id":"op-12","original":"verified_job_detail","version":1}'
                ),
                authorized=True, authorization_source="policy_default",
                action_taken=True, action_result="unknown", action_at=now,
                created_at=now, updated_at=now,
            )))
            for row in extra_rows:
                insert_model(ctx.connection, row)
        return decision_id

    def _raw_decision(self, ctx, decision_id: int) -> dict:
        """读取决定行全部列，用于断言拒绝路径零写库与幂等零变更。"""

        row = ctx.connection.execute(
            "SELECT * FROM workflow_decisions WHERE id = ?", (decision_id,),
        ).fetchone()
        return dict(row) if row is not None else {}

    def _seed_completed_greeting(
        self, ctx, *, job_id: int, title: str, company: str, recruiter: str,
        greeting: str = "您好，这是合成招呼。",
        operation_id: str = "op-old-completed",
    ) -> dict:
        """建立其它职位已核验开聊+同文招呼的完成现场并返回会话键。"""

        now = "2026-12-27T11:27:00+08:00"
        conversation_key = records.boss_conversation_key(company, recruiter)
        digest = hashlib.sha256(greeting.encode("utf-8")).hexdigest()
        with transaction(ctx.connection):
            insert_model(ctx.connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.WORKFLOW_ID, started_at=now, ended_at=now,
                final_status="completed", final_reason="batch_size_reached",
            ))
            insert_model(ctx.connection, Job(
                id=job_id, dedupe_key=f"boss:platform:job-{job_id}", platform="boss",
                title=title, company=company, recruiter=recruiter,
                first_seen_at=now, last_seen_at=now, last_opened_at=now,
                continue_clicked_at=now,
                communication_note="conversation_and_greeting_verified",
            ))
            insert_model(ctx.connection, HRConversation(
                conversation_key=conversation_key, platform="boss",
                contact_name=recruiter, company=company, position=title,
                job_id=job_id, created_at=now, updated_at=now,
            ))
            for decision_type, result, value in (
                ("conversation_start", "performed", "verified_job_detail"),
                ("send_text", "performed", json.dumps({
                    "sha256": digest, "characters": len(greeting),
                    "conversation_key": conversation_key,
                }, sort_keys=True)),
                ("job_completed", "performed", "verified_outbound_message"),
            ):
                insert_model(ctx.connection, WorkflowDecisionRecord(
                    operation_id=operation_id, workflow_id=records.WORKFLOW_ID,
                    decision_type=decision_type, subject_type="job",
                    subject_key=str(job_id), decision_value=value,
                    authorized=True, authorization_source="policy_default",
                    action_taken=True, action_result=result, action_at=now,
                    created_at=now, updated_at=now,
                ))
        return {"conversation_key": conversation_key, "operation_id": operation_id}

    def _seed_unknown_send_text(
        self, ctx, *, job_id: int, title: str, company: str, recruiter: str,
        conversation_key: str, greeting: str = "您好，这是合成招呼。",
        operation_id: str = "op-old-ambiguous",
    ) -> int:
        """建立重复职位已开聊但 send_text unknown 的遗留现场并返回决定主键。"""

        now = "2026-12-27T11:29:16+08:00"
        digest = hashlib.sha256(greeting.encode("utf-8")).hexdigest()
        with transaction(ctx.connection):
            insert_model(ctx.connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.WORKFLOW_ID, started_at=now, ended_at=now,
                final_status="paused",
                final_reason="new_outbound_message_ambiguous",
            ))
            insert_model(ctx.connection, Job(
                id=job_id, dedupe_key=f"boss:platform:job-{job_id}", platform="boss",
                title=title, company=company, recruiter=recruiter,
                first_seen_at=now, last_seen_at=now, last_opened_at=now,
            ))
            insert_model(ctx.connection, WorkflowDecisionRecord(
                operation_id=operation_id, workflow_id=records.WORKFLOW_ID,
                decision_type="conversation_start", subject_type="job",
                subject_key=str(job_id), decision_value="verified_job_detail",
                authorized=True, authorization_source="policy_default",
                action_taken=True, action_result="performed", action_at=now,
                created_at=now, updated_at=now,
            ))
            send_id = int(insert_model(ctx.connection, WorkflowDecisionRecord(
                operation_id=operation_id, workflow_id=records.WORKFLOW_ID,
                decision_type="send_text", subject_type="job",
                subject_key=str(job_id), decision_value=json.dumps({
                    "sha256": digest, "characters": len(greeting),
                    "conversation_key": conversation_key,
                }, sort_keys=True),
                authorized=True, authorization_source="policy_default",
                action_taken=True, action_result="unknown", action_at=now,
                created_at=now, updated_at=now,
            )))
        return send_id

    def _job_id_by_stable(self, ctx, stable_id: str) -> int:
        """按测试稳定 ID 读取已保存/解析出的职位主键。"""

        row = ctx.connection.execute(
            "SELECT id FROM jobs WHERE dedupe_key = ?",
            (f"boss:platform:{stable_id}",),
        ).fetchone()
        return int(row[0])

    def test_duplicate_job_same_conversation_skips_and_continues_without_second_actions(self):
        """同一会话多个不同 job_id 只首个发送；后续重复职位跳过且不重试，下一不同会话正常发送。"""

        first = self._summary("job-198", title="重复职位")
        duplicate_one = self._summary("job-199", title="重复职位")
        duplicate_two = self._summary("job-200", title="重复职位")
        other = self._summary(
            "job-201", title="另一个职位", company="另一家公司", recruiter="另一位招聘者",
        )
        summaries = [first, duplicate_one, duplicate_two, other]
        ctx = self._ctx(
            max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
            operation_id="op-dup-same-batch",
        )
        actions = self._actions(
            summaries=summaries,
            details={summary.ref.stable_id: self._detail(summary) for summary in summaries},
        )
        result = self._run(ctx, actions, batch_size=2)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "batch_size_reached")
        self.assertEqual(result.greetings_sent, 2)
        self.assertEqual(result.contacts_started, 2)
        self.assertEqual(result.skipped_completed, 1)
        self.assertEqual(result.skipped_duplicate, 2)
        self.assertEqual(result.duplicates_skipped, 3)
        self.assertEqual(result.skipped_reconciliation, 0)
        self.assertEqual(result.errors, ())
        self.assertEqual(actions.sent_texts, ["您好，这是合成招呼。", "您好，这是合成招呼。"])
        self.assertEqual(actions.started_stable_ids, ["job-198", "job-201"])
        self.assertEqual(actions.opened_stable_ids, ["job-198", "job-201"])
        self.assertEqual(actions.calls.count("start_conversation"), 2)
        self.assertEqual(actions.calls.count("send_text"), 2)

        first_id = self._job_id_by_stable(ctx, "job-198")
        conversation_key = records.boss_conversation_key("合成公司", "合成招聘者")
        for stable_id in ("job-199", "job-200"):
            with self.subTest(stable_id=stable_id):
                job_id = self._job_id_by_stable(ctx, stable_id)
                rows = ctx.connection.execute(
                    "SELECT decision_type, action_result, decision_value "
                    "FROM workflow_decisions WHERE subject_key = ? ORDER BY id",
                    (str(job_id),),
                ).fetchall()
                self.assertEqual(
                    [(row[0], row[1]) for row in rows],
                    [("job_duplicate", "not_performed")],
                )
                payload = json.loads(rows[0][2])
                self.assertEqual(payload["reason"], "duplicate_greeting_already_verified")
                self.assertEqual(payload["evidence"]["matched_job_id"], first_id)
                self.assertEqual(payload["evidence"]["conversation_key"], conversation_key)
                self.assertEqual(
                    records.job_decision_state(ctx.connection, job_id), "skipped_duplicate",
                )
                note = ctx.connection.execute(
                    "SELECT communication_note FROM jobs WHERE id = ?", (job_id,),
                ).fetchone()[0]
                self.assertIsNone(note)

        repeat_ctx = RunContext(
            connection=ctx.connection, operation_id="op-dup-repeat", max_seconds=600,
        )
        repeat_actions = self._actions(
            summaries=summaries,
            details={summary.ref.stable_id: self._detail(summary) for summary in summaries},
        )
        repeat = self._run(repeat_ctx, repeat_actions, batch_size=2)
        self.assertEqual(repeat.status, "skipped")
        self.assertEqual(repeat.reason, "no_more_jobs")
        self.assertEqual(repeat.greetings_sent, 0)
        self.assertEqual(repeat.skipped_completed, 2)
        self.assertEqual(repeat.skipped_duplicate, 2)
        self.assertEqual(repeat.duplicates_skipped, 4)
        for forbidden in ("open_job", "start_conversation", "send_text"):
            self.assertNotIn(forbidden, repeat_actions.calls)
        for stable_id in ("job-199", "job-200"):
            job_id = self._job_id_by_stable(ctx, stable_id)
            self.assertEqual(ctx.connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions "
                "WHERE subject_key = ? AND decision_type = 'job_duplicate'",
                (str(job_id),),
            ).fetchone()[0], 1)

    def test_existing_unknown_send_text_duplicate_is_skipped_and_preserves_audit(self):
        """既有 unknown send_text 的重复职位被识别跳过，原 unknown 与 review 原样保留且不阻塞其他职位。"""

        from workflows.unread_review import save_unread_review

        duplicate = self._summary("job-199", title="重复职位")
        other = self._summary(
            "job-200", title="后续职位", company="后续公司", recruiter="后续招聘者",
        )
        ctx = self._ctx(
            max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
            operation_id="op-dup-existing-unknown",
        )
        completed = self._seed_completed_greeting(
            ctx, job_id=198, title=duplicate.ref.title,
            company=duplicate.ref.company, recruiter=duplicate.ref.recruiter,
        )
        send_decision_id = self._seed_unknown_send_text(
            ctx, job_id=199, title=duplicate.ref.title,
            company=duplicate.ref.company, recruiter=duplicate.ref.recruiter,
            conversation_key=completed["conversation_key"],
        )
        before_unknown = self._raw_decision(ctx, send_decision_id)
        review_now = "2026-12-27T11:30:00+08:00"
        with transaction(ctx.connection):
            insert_model(ctx.connection, OperationRecord(
                operation_id="op-old-review", platform="boss",
                workflow_id="auto_supervisor", started_at=review_now, ended_at=review_now,
                final_status="halted", final_reason="unknown_quarantine",
            ))
        review_ctx = RunContext(
            connection=ctx.connection, operation_id="op-old-review", max_seconds=600,
        )
        review_id, created = save_unread_review(
            review_ctx, kind="unknown_quarantine", reason="new_jobs_unknown",
            category="unknown", subject_key="job:199",
        )
        self.assertTrue(created)
        before_review = self._raw_decision(ctx, review_id)
        actions = self._actions(
            summaries=[duplicate, other],
            details={
                duplicate.ref.stable_id: self._detail(duplicate),
                other.ref.stable_id: self._detail(other),
            },
        )
        result = self._run(ctx, actions, batch_size=1)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "batch_size_reached")
        self.assertEqual(result.errors, ())
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.greetings_sent, 1)
        self.assertEqual(result.skipped_duplicate, 1)
        self.assertEqual(result.skipped_completed, 0)
        self.assertEqual(result.skipped_reconciliation, 0)
        self.assertEqual(result.duplicates_skipped, 1)
        self.assertEqual(actions.started_stable_ids, ["job-200"])
        self.assertEqual(actions.calls.count("open_job"), 1)
        self.assertEqual(actions.calls.count("start_conversation"), 1)
        self.assertEqual(actions.calls.count("send_text"), 1)
        self.assertEqual(self._raw_decision(ctx, send_decision_id), before_unknown)
        self.assertEqual(before_unknown["action_result"], "unknown")
        self.assertEqual(self._raw_decision(ctx, review_id), before_review)
        duplicate_id = self._job_id_by_stable(ctx, "job-199")
        self.assertEqual(
            records.job_decision_state(ctx.connection, duplicate_id), "skipped_duplicate",
        )
        self.assertIsNone(ctx.connection.execute(
            "SELECT communication_note FROM jobs WHERE id = ?", (duplicate_id,),
        ).fetchone()[0])
        rows = ctx.connection.execute(
            "SELECT decision_type, action_result, decision_value FROM workflow_decisions "
            "WHERE subject_key = ? AND decision_type = 'job_duplicate'",
            (str(duplicate_id),),
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0][0], rows[0][1]), ("job_duplicate", "not_performed"))
        payload = json.loads(rows[0][2])
        self.assertEqual(payload["reason"], "duplicate_greeting_already_verified")
        self.assertEqual(payload["evidence"]["matched_job_id"], 198)
        old_operation = ctx.connection.execute(
            "SELECT final_status, final_reason FROM operation_records "
            "WHERE operation_id = 'op-old-ambiguous'",
        ).fetchone()
        self.assertEqual(
            (old_operation[0], old_operation[1]),
            ("paused", "new_outbound_message_ambiguous"),
        )

        repeat_ctx = RunContext(
            connection=ctx.connection, operation_id="op-dup-existing-rerun",
            max_seconds=600,
        )
        repeat_actions = self._actions(
            summaries=[duplicate, other],
            details={
                duplicate.ref.stable_id: self._detail(duplicate),
                other.ref.stable_id: self._detail(other),
            },
        )
        repeat = self._run(repeat_ctx, repeat_actions, batch_size=1)
        self.assertEqual(repeat.status, "skipped")
        self.assertEqual(repeat.reason, "no_more_jobs")
        self.assertEqual(repeat.greetings_sent, 0)
        self.assertEqual(repeat.skipped_duplicate, 1)
        self.assertEqual(repeat.skipped_completed, 1)
        for forbidden in ("open_job", "start_conversation", "send_text"):
            self.assertNotIn(forbidden, repeat_actions.calls)
        self.assertEqual(self._raw_decision(ctx, send_decision_id), before_unknown)
        self.assertEqual(self._raw_decision(ctx, review_id), before_review)
        self.assertEqual(ctx.connection.execute(
            "SELECT COUNT(*) FROM workflow_decisions "
            "WHERE subject_key = ? AND decision_type = 'job_duplicate'",
            (str(duplicate_id),),
        ).fetchone()[0], 1)

    def test_started_conversation_duplicate_stops_before_send_without_unknown(self):
        """开聊后才得到同一会话键时也在发招呼前安全跳过，不创建 send_text/unknown。"""

        duplicate = self._summary("job-199", title="重复职位", recruiter=None)
        ctx = self._ctx(
            max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
            operation_id="op-duplicate-after-start",
        )
        completed = self._seed_completed_greeting(
            ctx, job_id=198, title=duplicate.ref.title,
            company="合成公司", recruiter="合成招聘者",
        )
        started = ConversationStartResult(
            ref=ConversationRef(
                contact="合成招聘者", company="合成公司", job=duplicate.ref.title,
            ),
            mode="existing_conversation", initial_messages=(),
            page=PageState(PageKind.CHAT, package="com.hpbr.bosszhipin"),
        )
        actions = self._actions(
            summaries=[duplicate],
            details={duplicate.ref.stable_id: self._detail(duplicate)},
            start_outcomes={duplicate.ref.stable_id: started},
        )
        result = self._run(ctx, actions, batch_size=1)

        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.reason, "no_more_jobs")
        self.assertEqual(result.errors, ())
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.greetings_sent, 0)
        self.assertEqual(result.contacts_started, 0)
        self.assertEqual(result.skipped_duplicate, 1)
        self.assertEqual(result.duplicates_skipped, 1)
        self.assertEqual(actions.calls.count("open_job"), 1)
        self.assertEqual(actions.calls.count("start_conversation"), 1)
        self.assertEqual(actions.calls.count("send_text"), 0)
        self.assertEqual(actions.calls.count("return_to"), 1)
        duplicate_id = self._job_id_by_stable(ctx, "job-199")
        rows = ctx.connection.execute(
            "SELECT decision_type, action_result, decision_value FROM workflow_decisions "
            "WHERE subject_key = ? ORDER BY id",
            (str(duplicate_id),),
        ).fetchall()
        self.assertEqual(
            [(row[0], row[1]) for row in rows],
            [("conversation_start", "performed"), ("job_duplicate", "not_performed")],
        )
        payload = json.loads(rows[1][2])
        self.assertEqual(payload["reason"], "duplicate_greeting_already_verified")
        self.assertEqual(payload["evidence"]["conversation_key"], completed["conversation_key"])
        self.assertEqual(ctx.connection.execute(
            "SELECT COUNT(*) FROM workflow_decisions WHERE subject_key = ? "
            "AND decision_type = 'send_text'",
            (str(duplicate_id),),
        ).fetchone()[0], 0)
        self.assertEqual(ctx.connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE subject_key = ? "
            "AND decision_type = 'conversation_start'",
            (str(duplicate_id),),
        ).fetchone()[0], "performed")
        self.assertEqual(
            records.job_decision_state(ctx.connection, duplicate_id), "skipped_duplicate",
        )

        repeat_ctx = RunContext(
            connection=ctx.connection, operation_id="op-duplicate-after-start-rerun",
            max_seconds=600,
        )
        repeat_actions = self._actions(
            summaries=[duplicate],
            details={duplicate.ref.stable_id: self._detail(duplicate)},
            start_outcomes={duplicate.ref.stable_id: started},
        )
        repeat = self._run(repeat_ctx, repeat_actions, batch_size=1)
        self.assertEqual(repeat.status, "skipped")
        self.assertEqual(repeat.reason, "no_more_jobs")
        self.assertEqual(repeat.skipped_duplicate, 1)
        for forbidden in ("open_job", "start_conversation", "send_text"):
            self.assertNotIn(forbidden, repeat_actions.calls)

    def test_other_job_unresolved_send_same_conversation_skips_duplicate_without_send(self):
        """同会话其它职位 send_text 仍 pending/unknown 时保守跳过重复职位且不触碰原记录。"""

        summary = self._summary("job-199", title="重复职位")
        ctx = self._ctx(
            max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
            operation_id="op-duplicate-inflight",
        )
        now = "2026-12-27T11:25:00+08:00"
        conversation_key = records.boss_conversation_key("合成公司", "合成招聘者")
        with transaction(ctx.connection):
            insert_model(ctx.connection, OperationRecord(
                operation_id="op-old-inflight", platform="boss",
                workflow_id=records.WORKFLOW_ID, started_at=now, ended_at=now,
                final_status="paused", final_reason="timeout",
            ))
            insert_model(ctx.connection, Job(
                id=198, dedupe_key="boss:platform:job-198", platform="boss",
                title=summary.ref.title, company="合成公司", recruiter="合成招聘者",
                first_seen_at=now, last_seen_at=now,
            ))
            insert_model(ctx.connection, HRConversation(
                conversation_key=conversation_key, platform="boss",
                contact_name="合成招聘者", company="合成公司",
                position=summary.ref.title, job_id=198,
                created_at=now, updated_at=now,
            ))
            send_id = int(insert_model(ctx.connection, WorkflowDecisionRecord(
                operation_id="op-old-inflight", workflow_id=records.WORKFLOW_ID,
                decision_type="send_text", subject_type="job", subject_key="198",
                decision_value=json.dumps({
                    "sha256": "a" * 64, "characters": 9,
                    "conversation_key": conversation_key,
                }, sort_keys=True),
                authorized=True, authorization_source="policy_default",
                action_taken=False, action_result="pending",
                created_at=now, updated_at=now,
            )))
        before = self._raw_decision(ctx, send_id)
        actions = self._actions(
            summaries=[summary],
            details={summary.ref.stable_id: self._detail(summary)},
        )
        result = self._run(ctx, actions, batch_size=1)

        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.reason, "no_more_jobs")
        self.assertEqual(result.greetings_sent, 0)
        self.assertEqual(result.skipped_duplicate, 1)
        self.assertEqual(result.duplicates_skipped, 1)
        for forbidden in ("open_job", "start_conversation", "send_text", "return_to"):
            self.assertNotIn(forbidden, actions.calls)
        duplicate_id = self._job_id_by_stable(ctx, "job-199")
        row = ctx.connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions "
            "WHERE subject_key = ? AND decision_type = 'job_duplicate'",
            (str(duplicate_id),),
        ).fetchone()
        self.assertEqual(row[0], "not_performed")
        payload = json.loads(row[1])
        self.assertEqual(payload["reason"], "duplicate_job_conversation")
        self.assertEqual(payload["evidence"]["matched_job_id"], 198)
        self.assertEqual(self._raw_decision(ctx, send_id), before)

    def _dismissed(self) -> JobMatchSuggestionRecoveryResult:
        """构造动作层成功关闭建议层后的稳定结果。"""

        return JobMatchSuggestionRecoveryResult(
            status="dismissed", reason="job_match_suggestion",
            page=PageState(PageKind.JOB_DETAIL, package="com.hpbr.bosszhipin"),
            close_clicks=1, identity_matched=True, dialog_present=True,
            returned_to_detail=True,
        )

    def test_live_mismatch_skip_records_not_performed_and_continues_next_job(self):
        """批次内不匹配弹层跳过记 not_performed、不发送并继续处理下一职位。"""

        first = self._summary("platform-mismatch-first", title="合成不匹配职位")
        second = self._summary("platform-mismatch-second", title="合成第二职位")
        ctx = self._ctx(max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60)
        skip = ConversationStartResult(
            self._started(first).ref, "job_match_suggestion", (),
            PageState(PageKind.JOB_DETAIL, package="com.hpbr.bosszhipin"),
            status="skipped", reason="job_match_suggestion",
            evidence={
                "dialog": "job_match_suggestion", "closed": True,
                "returned_to_detail": True, "close_clicks": 1,
            },
        )
        actions = self._actions(
            summaries=[first, second],
            details={first.ref.stable_id: self._detail(first),
                     second.ref.stable_id: self._detail(second)},
            start_outcomes={first.ref.stable_id: skip},
        )
        result = self._run(ctx, actions, batch_size=1)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "batch_size_reached")
        self.assertEqual(result.skipped_mismatch, 1)
        self.assertEqual(result.greetings_sent, 1)
        self.assertEqual(result.contacts_started, 1)
        self.assertEqual(result.jobs_saved, 2)
        self.assertEqual(actions.sent_texts, ["您好，这是合成招呼。"])
        self.assertEqual(actions.calls.count("open_job"), 2)
        self.assertEqual(actions.calls.count("start_conversation"), 2)
        self.assertEqual(actions.calls.count("send_text"), 1)
        self.assertEqual(actions.calls.count("return_to"), 2)
        first_job_id = ctx.connection.execute(
            "SELECT id FROM jobs WHERE dedupe_key = ?",
            ("boss:platform:platform-mismatch-first",),
        ).fetchone()[0]
        decisions = ctx.connection.execute(
            "SELECT decision_type, action_result, action_taken, decision_value "
            "FROM workflow_decisions WHERE subject_key = ?",
            (str(first_job_id),),
        ).fetchall()
        self.assertEqual([(row[0], row[1]) for row in decisions], [
            ("conversation_start", "not_performed"),
        ])
        self.assertEqual(decisions[0][2], 0)
        payload = json.loads(decisions[0][3])
        self.assertEqual(payload["reason"], "job_match_suggestion")
        self.assertEqual(payload["evidence"]["close_clicks"], 1)
        self.assertEqual(records.job_decision_state(ctx.connection, first_job_id),
                         "skipped_mismatch")

    def test_live_mismatch_errors_stay_conservative_without_send_or_retry(self):
        """歧义/关闭失败等错误按副作用标记记 failed 或 unknown 并暂停，不发送不重试。"""

        for effect, expected_result, expected_taken in (
            (True, "unknown", 1),
            (False, "failed", 0),
        ):
            with self.subTest(effect=effect):
                summary = self._summary(f"platform-mismatch-error-{effect}")
                error = BossActionError(
                    reason="job_match_suggestion_ambiguous", page=None,
                    trace_id=None, operation_id="synthetic-start",
                    effect_may_have_occurred=effect,
                )
                ctx = self._ctx(
                    max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
                )
                actions = self._actions(
                    summaries=[summary],
                    details={summary.ref.stable_id: self._detail(summary)},
                    start_outcomes={summary.ref.stable_id: error},
                )
                result = self._run(ctx, actions)

                self.assertEqual(result.status, "paused")
                self.assertEqual(result.reason, "job_match_suggestion_ambiguous")
                self.assertEqual(result.effect_may_have_occurred, effect)
                self.assertEqual(result.greetings_sent, 0)
                self.assertEqual(actions.calls.count("start_conversation"), 1)
                self.assertEqual(actions.calls.count("send_text"), 0)
                row = ctx.connection.execute(
                    "SELECT action_result, action_taken FROM workflow_decisions "
                    "WHERE decision_type = 'conversation_start'",
                ).fetchone()
                self.assertEqual((row[0], row[1]), (expected_result, expected_taken))

    def test_unknown_conversation_start_recovery_converges_and_continues_batch(self):
        """遗留 unknown 现场核对关闭弹层后原子收敛、保留旧 operation 并继续下一职位。"""

        first = self._summary("job-42", title="合成不匹配职位")
        second = self._summary("job-2", title="合成第二职位")
        ctx = self._ctx(max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60)
        decision_id = self._seed_unknown_conversation_start(
            ctx, job_id=42, title=first.ref.title, company=first.ref.company,
            recruiter=first.ref.recruiter, dedupe_key="boss:platform:job-42",
        )
        actions = self._actions(
            summaries=[first, second],
            details={first.ref.stable_id: self._detail(first),
                     second.ref.stable_id: self._detail(second)},
            recover_outcome=self._dismissed(),
        )
        result = self._run(ctx, actions, batch_size=1)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "batch_size_reached")
        self.assertEqual(result.recovered_conversation_start, 1)
        self.assertEqual(result.skipped_mismatch, 1)
        self.assertEqual(result.greetings_sent, 1)
        self.assertEqual(actions.calls[0], "recover_job_match_suggestion")
        self.assertEqual(actions.recovered_refs[0].title, first.ref.title)
        self.assertEqual(actions.recovered_refs[0].company, first.ref.company)
        self.assertEqual(actions.calls.count("open_job"), 1)
        self.assertEqual(actions.calls.count("start_conversation"), 1)
        self.assertEqual(actions.calls.count("send_text"), 1)
        row = self._raw_decision(ctx, decision_id)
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
        old_operation = ctx.connection.execute(
            "SELECT final_status, final_reason, ended_at, action_count, decisions_count "
            "FROM operation_records WHERE operation_id = 'op-old-paused'",
        ).fetchone()
        self.assertEqual(
            (old_operation[0], old_operation[1], old_operation[3], old_operation[4]),
            ("paused", "timeout", 0, 0),
        )
        self.assertIsNotNone(old_operation[2])
        self.assertEqual(records.job_decision_state(ctx.connection, 42), "skipped_mismatch")
        self.assertEqual(ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_messages",
        ).fetchone()[0], 0)

    def test_recovery_is_idempotent_and_skips_job_on_later_batches(self):
        """重复收敛返回 already_skipped 零写库；后续批次跳过该职位且不再调用恢复动作。"""

        summary = self._summary("job-42", title="合成不匹配职位")
        ctx = self._ctx(max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60)
        decision_id = self._seed_unknown_conversation_start(
            ctx, job_id=42, title=summary.ref.title, company=summary.ref.company,
            recruiter=summary.ref.recruiter, dedupe_key="boss:platform:job-42",
        )
        actions = self._actions(
            summaries=[summary],
            details={summary.ref.stable_id: self._detail(summary)},
            recover_outcome=self._dismissed(),
        )
        first_run = self._run(ctx, actions)
        self.assertEqual(first_run.recovered_conversation_start, 1)
        self.assertEqual(first_run.skipped_mismatch, 1)
        self.assertEqual(first_run.status, "skipped")
        self.assertEqual(first_run.reason, "no_more_jobs")
        before = self._raw_decision(ctx, decision_id)
        repeat_ctx = RunContext(
            connection=ctx.connection, operation_id="op-repeat-check", max_seconds=600,
        )
        outcome = records.converge_unknown_conversation_start(
            repeat_ctx, decision_id=decision_id, job_id=42,
            operation_id="op-old-paused",
            evidence={
                "dialog": "job_match_suggestion", "identity_matched": True,
                "closed": True, "returned_to_detail": True, "close_clicks": 1,
            },
        )
        self.assertEqual(outcome, "already_skipped")
        self.assertEqual(self._raw_decision(ctx, decision_id), before)

        second_ctx = RunContext(
            connection=ctx.connection, operation_id="op-second-batch", max_seconds=600,
        )
        second_actions = self._actions(
            summaries=[summary],
            details={summary.ref.stable_id: self._detail(summary)},
            recover_outcome=None,
        )
        second_run = self._run(second_ctx, second_actions)
        self.assertEqual(second_run.recovered_conversation_start, 0)
        self.assertEqual(second_run.skipped_mismatch, 1)
        self.assertEqual(second_run.duplicates_skipped, 1)
        self.assertEqual(second_run.jobs_saved, 0)
        self.assertNotIn("recover_job_match_suggestion", second_actions.calls)
        self.assertEqual(second_actions.calls.count("start_conversation"), 0)
        self.assertEqual(second_actions.calls.count("send_text"), 0)

    def test_recovery_scene_or_action_failures_keep_unknown_and_skip_job(self):
        """弹层缺失/页面或身份不符/歧义/关闭未证实保留 unknown 并跳过后继续批次。"""

        summary = self._summary("job-42", title="合成不匹配职位")
        cases = (
            ("unsupported_page", False),
            ("job_match_suggestion_absent", False),
            ("job_match_suggestion_page_mismatch", False),
            ("job_match_suggestion_identity_mismatch", False),
            ("job_match_suggestion_ambiguous", False),
            ("job_match_suggestion_unrecognized", False),
            ("job_match_suggestion_close_unverified", True),
        )
        for reason, effect in cases:
            with self.subTest(reason=reason):
                ctx = self._ctx(
                    max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
                )
                decision_id = self._seed_unknown_conversation_start(
                    ctx, job_id=42, title=summary.ref.title,
                    company=summary.ref.company, recruiter=summary.ref.recruiter,
                    dedupe_key="boss:platform:job-42",
                )
                before = self._raw_decision(ctx, decision_id)
                error = BossActionError(
                    reason=reason, page=None, trace_id=None,
                    operation_id="synthetic-recovery",
                    effect_may_have_occurred=effect,
                )
                actions = self._actions(
                    summaries=[summary],
                    details={summary.ref.stable_id: self._detail(summary)},
                    recover_outcome=error,
                )
                result = self._run(ctx, actions)

                self.assertEqual(result.status, "skipped")
                self.assertEqual(result.reason, "no_more_jobs")
                self.assertEqual(result.errors, ())
                self.assertEqual(result.effect_may_have_occurred, False)
                self.assertEqual(result.recovered_conversation_start, 0)
                self.assertEqual(result.skipped_reconciliation, 1)
                self.assertEqual(result.duplicates_skipped, 1)
                self.assertEqual(result.greetings_sent, 0)
                self.assertEqual(self._raw_decision(ctx, decision_id), before)
                self.assertEqual(
                    actions.calls, ["recover_job_match_suggestion", "open_jobs",
                                    "read_job_list", "scroll_jobs"],
                )
                self.assertEqual(actions.calls.count("open_job"), 0)
                self.assertEqual(actions.calls.count("start_conversation"), 0)
                self.assertEqual(actions.calls.count("send_text"), 0)
                self.assertEqual(ctx.connection.execute(
                    "SELECT COUNT(*) FROM workflow_decisions WHERE action_result = 'performed'",
                ).fetchone()[0], 0)
                self.assertEqual(records.job_decision_state(ctx.connection, 42),
                                 "needs_reconciliation")

    def test_recovery_failure_continues_batch_and_sends_homepage_greeting(self):
        """恢复在现场首页/非目标页失败后跳过待核对职位，继续给下一职位发首页版招呼。"""

        from workflows.llm import DEFAULT_GREETING, compose_greeting as compose_profile_greeting

        unknown = self._summary("job-42", title="合成不匹配职位")
        eligible = self._summary("job-99", title="合成下一职位")
        ctx = self._ctx(max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60)
        decision_id = self._seed_unknown_conversation_start(
            ctx, job_id=42, title=unknown.ref.title, company=unknown.ref.company,
            recruiter=unknown.ref.recruiter, dedupe_key="boss:platform:job-42",
        )
        before = self._raw_decision(ctx, decision_id)
        old_operation = ctx.connection.execute(
            "SELECT final_status, final_reason, ended_at FROM operation_records "
            "WHERE operation_id = 'op-old-paused'",
        ).fetchone()
        actions = self._actions(
            summaries=[unknown, eligible],
            details={unknown.ref.stable_id: self._detail(unknown),
                     eligible.ref.stable_id: self._detail(eligible)},
            recover_outcome=BossActionError(
                reason="unsupported_page", page=None, trace_id=None,
                operation_id="synthetic-recovery",
            ),
        )
        result = self._run(
            ctx, actions,
            compose_greeting=lambda detail: compose_profile_greeting(None),
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "batch_size_reached")
        self.assertEqual(result.errors, ())
        self.assertEqual(result.recovered_conversation_start, 0)
        self.assertEqual(result.skipped_reconciliation, 1)
        self.assertEqual(result.greetings_sent, 1)
        self.assertEqual(result.contacts_started, 1)
        self.assertEqual(actions.sent_texts, [DEFAULT_GREETING])
        self.assertIn("www.miidea.top", actions.sent_texts[0])
        self.assertNotIn("github.com", actions.sent_texts[0])
        self.assertNotIn("项目实现", actions.sent_texts[0])
        self.assertEqual(actions.calls.count("open_job"), 1)
        self.assertEqual(actions.calls.count("start_conversation"), 1)
        self.assertEqual(actions.calls.count("send_text"), 1)
        self.assertEqual(actions.recovered_refs[0].title, unknown.ref.title)
        self.assertEqual(self._raw_decision(ctx, decision_id), before)
        self.assertEqual(ctx.connection.execute(
            "SELECT final_status, final_reason, ended_at FROM operation_records "
            "WHERE operation_id = 'op-old-paused'",
        ).fetchone(), old_operation)
        self.assertEqual(records.job_decision_state(ctx.connection, 42),
                         "needs_reconciliation")

    def test_unknown_1544_1545_on_chat_scene_keep_unknown_and_next_job_sends_homepage_greeting(self):
        """模拟 job190/191 遗留 unknown：聊天页恢复失败保持原记录，跳过两职位后下一职位发首页版招呼。"""

        from actions.boss import BossActions
        from tests.support.factories import device_context
        from tests.test_boss_messages.helpers import (
            _FakeDevice, _generic_overlay_chat_xml, _mismatch_detail_xml,
        )
        from workflows.llm import DEFAULT_GREETING, compose_greeting as compose_profile_greeting

        unknown_190 = self._summary("job-190", title="合成历史职位")
        unknown_191 = self._summary("job-191", title="合成恢复失败职位")
        eligible = self._summary("job-192", title="合成后续职位")
        ctx = self._ctx(max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60)
        decision_190 = self._seed_unknown_conversation_start(
            ctx, job_id=190, title=unknown_190.ref.title,
            company=unknown_190.ref.company, recruiter=unknown_190.ref.recruiter,
            dedupe_key="boss:platform:job-190", operation_id="op-old-1544",
        )
        decision_191 = self._seed_unknown_conversation_start(
            ctx, job_id=191, title=unknown_191.ref.title,
            company=unknown_191.ref.company, recruiter=unknown_191.ref.recruiter,
            dedupe_key="boss:platform:job-191", operation_id="op-old-1545",
        )
        before_190 = self._raw_decision(ctx, decision_190)
        before_191 = self._raw_decision(ctx, decision_191)

        detail_xml = _mismatch_detail_xml(
            title=eligible.ref.title, company=eligible.ref.company,
            recruiter=eligible.ref.recruiter, include_popup=False,
        )
        chat_xml = _generic_overlay_chat_xml(outbound=("平台自动招呼",))
        with device_context(
            _FakeDevice,
            [
                ("com.hpbr.bosszhipin", ".BossJobPagerActivity", detail_xml),
                ("com.hpbr.bosszhipin", ".ChatRoomActivity", chat_xml),
            ],
            name="new-jobs-1544-1545-chat-generic",
        ) as (trace, device):
            started = BossActions(device).start_conversation(eligible.ref, timeout_s=10.0)
        self.assertEqual(started.status, "started")
        self.assertEqual(started.page.kind, PageKind.CHAT)
        send_before = _generic_overlay_chat_xml(outbound=("平台自动招呼",))
        send_draft = _generic_overlay_chat_xml(
            input_text=DEFAULT_GREETING, outbound=("平台自动招呼",),
        )
        send_after = _generic_overlay_chat_xml(
            outbound=("平台自动招呼", DEFAULT_GREETING),
        )
        with device_context(
            _FakeDevice, [send_before, send_draft, send_after],
            name="new-jobs-1544-1545-send-generic",
        ) as (trace, send_device):
            sent = BossActions(send_device).send_text(
                started.ref, DEFAULT_GREETING,
                keyboard_package="synthetic.ime", timeout_s=10.0,
                verify_identity=False,
            )
        self.assertEqual(sent.status, "performed")
        self.assertEqual(sent.new_outbound_messages, 1)

        recovery_error = BossActionError(
            reason="job_match_suggestion_page_mismatch", page=None, trace_id=None,
            operation_id="synthetic-recovery",
        )
        actions = self._actions(
            summaries=[unknown_190, unknown_191, eligible],
            details={
                unknown_190.ref.stable_id: self._detail(unknown_190),
                unknown_191.ref.stable_id: self._detail(unknown_191),
                eligible.ref.stable_id: self._detail(eligible),
            },
            start_outcomes={eligible.ref.stable_id: started},
            send_outcome=sent,
            recover_outcomes={
                unknown_190.ref.title: recovery_error,
                unknown_191.ref.title: recovery_error,
            },
        )
        result = self._run(
            ctx, actions, batch_size=1,
            compose_greeting=lambda detail: compose_profile_greeting(None),
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "batch_size_reached")
        self.assertEqual(result.errors, ())
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.recovered_conversation_start, 0)
        self.assertEqual(result.skipped_reconciliation, 2)
        self.assertEqual(result.greetings_sent, 1)
        self.assertEqual(result.contacts_started, 1)
        self.assertEqual(actions.sent_texts, [DEFAULT_GREETING])
        self.assertIn("www.miidea.top", actions.sent_texts[0])
        self.assertNotIn("github.com", actions.sent_texts[0])
        self.assertNotIn("项目实现", actions.sent_texts[0])
        self.assertEqual(actions.calls.count("recover_job_match_suggestion"), 2)
        self.assertEqual(actions.calls.count("open_job"), 1)
        self.assertEqual(actions.calls.count("start_conversation"), 1)
        self.assertEqual(actions.calls.count("send_text"), 1)
        self.assertEqual(
            {ref.title for ref in actions.recovered_refs},
            {unknown_190.ref.title, unknown_191.ref.title},
        )
        self.assertEqual(self._raw_decision(ctx, decision_190), before_190)
        self.assertEqual(self._raw_decision(ctx, decision_191), before_191)
        self.assertEqual(records.job_decision_state(ctx.connection, 190), "needs_reconciliation")
        self.assertEqual(records.job_decision_state(ctx.connection, 191), "needs_reconciliation")
        eligible_job_id = ctx.connection.execute(
            "SELECT id FROM jobs WHERE dedupe_key = ?",
            ("boss:platform:job-192",),
        ).fetchone()[0]
        self.assertEqual(records.job_decision_state(ctx.connection, eligible_job_id), "completed")
        eligible_decisions = ctx.connection.execute(
            "SELECT decision_type, action_result FROM workflow_decisions "
            "WHERE subject_key = ? AND decision_type != 'job_detail'",
            (str(eligible_job_id),),
        ).fetchall()
        self.assertEqual(
            {(row[0], row[1]) for row in eligible_decisions},
            {
                ("conversation_start", "performed"),
                ("send_text", "performed"),
                ("job_completed", "performed"),
            },
        )

    def test_multiple_unknown_recoveries_are_best_effort_and_bounded(self):
        """多个 unknown 逐个尽力：失败的保持 unknown 跳过，成功的收敛，再继续下一职位。"""

        failed = self._summary("job-42", title="合成失败恢复职位")
        recovered = self._summary("job-43", title="合成成功恢复职位")
        eligible = self._summary("job-44", title="合成后续职位")
        ctx = self._ctx(max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60)
        failed_id = self._seed_unknown_conversation_start(
            ctx, job_id=42, title=failed.ref.title, company=failed.ref.company,
            recruiter=failed.ref.recruiter, dedupe_key="boss:platform:job-42",
            operation_id="op-old-paused",
        )
        recovered_id = self._seed_unknown_conversation_start(
            ctx, job_id=43, title=recovered.ref.title, company=recovered.ref.company,
            recruiter=recovered.ref.recruiter, dedupe_key="boss:platform:job-43",
            operation_id="op-old-paused-second",
        )
        failed_before = self._raw_decision(ctx, failed_id)
        actions = self._actions(
            summaries=[failed, recovered, eligible],
            details={failed.ref.stable_id: self._detail(failed),
                     recovered.ref.stable_id: self._detail(recovered),
                     eligible.ref.stable_id: self._detail(eligible)},
            recover_outcomes={
                failed.ref.title: BossActionError(
                    reason="job_match_suggestion_page_mismatch", page=None,
                    trace_id=None, operation_id="synthetic-recovery",
                ),
                recovered.ref.title: self._dismissed(),
            },
        )
        result = self._run(ctx, actions, batch_size=1)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "batch_size_reached")
        self.assertEqual(result.recovered_conversation_start, 1)
        self.assertEqual(result.skipped_reconciliation, 1)
        self.assertEqual(result.skipped_mismatch, 1)
        self.assertEqual(result.greetings_sent, 1)
        self.assertEqual(actions.recovered_refs[0].title, failed.ref.title)
        self.assertEqual(actions.recovered_refs[1].title, recovered.ref.title)
        self.assertEqual(actions.calls.count("recover_job_match_suggestion"), 2)
        self.assertEqual(actions.calls.count("open_job"), 1)
        self.assertEqual(actions.calls.count("start_conversation"), 1)
        self.assertEqual(actions.calls.count("send_text"), 1)
        self.assertEqual(actions.recovered_refs[0].company, failed.ref.company)
        self.assertEqual(self._raw_decision(ctx, failed_id), failed_before)
        self.assertEqual(records.job_decision_state(ctx.connection, 42),
                         "needs_reconciliation")
        self.assertEqual(records.job_decision_state(ctx.connection, 43),
                         "skipped_mismatch")
        recovered_row = self._raw_decision(ctx, recovered_id)
        self.assertEqual(recovered_row["action_result"], "not_performed")
        self.assertEqual(recovered_row["action_taken"], 0)
        self.assertEqual(recovered_row["operation_id"], "op-old-paused-second")

    def test_recovery_device_not_ready_keeps_device_contract(self):
        """设备非 READY 或状态读取失败仍按原 device 合同跳过且不调用恢复动作。"""

        summary = self._summary("job-42", title="合成不匹配职位")
        for state in (
            DeviceState.DISCONNECTED, DeviceState.OFFLINE, DeviceState.UNAUTHORIZED,
        ):
            with self.subTest(state=state):
                ctx = self._ctx(
                    max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
                )
                decision_id = self._seed_unknown_conversation_start(
                    ctx, job_id=42, title=summary.ref.title,
                    company=summary.ref.company, recruiter=summary.ref.recruiter,
                    dedupe_key="boss:platform:job-42",
                )
                before = self._raw_decision(ctx, decision_id)
                actions = self._actions(
                    summaries=[summary],
                    details={summary.ref.stable_id: self._detail(summary)},
                    recover_outcome=self._dismissed(),
                    device_state=state,
                )
                result = self._run(ctx, actions)

                self.assertEqual(result.status, "skipped")
                self.assertEqual(result.reason, f"device_{state.value}")
                self.assertEqual(result.errors, ())
                self.assertEqual(actions.calls, [])
                self.assertEqual(self._raw_decision(ctx, decision_id), before)

        ctx = self._ctx(max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60)
        decision_id = self._seed_unknown_conversation_start(
            ctx, job_id=42, title=summary.ref.title,
            company=summary.ref.company, recruiter=summary.ref.recruiter,
            dedupe_key="boss:platform:job-42",
        )
        before = self._raw_decision(ctx, decision_id)
        actions = self._actions(
            summaries=[summary],
            details={summary.ref.stable_id: self._detail(summary)},
            recover_outcome=self._dismissed(),
            get_state_error=DeviceError(
                operation="get_state", reason="adb_unavailable",
                operation_id="device-op-state",
            ),
        )
        result = self._run(ctx, actions)
        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.reason, "adb_unavailable")
        self.assertEqual(actions.calls, [])
        self.assertEqual(self._raw_decision(ctx, decision_id), before)

    def test_recovery_rejects_conflicts_invalid_evidence_and_bad_identity_zero_write(self):
        """已有 performed/问候语/会话、证据不足或决定身份不符均拒绝且零写库。"""

        summary = self._summary("job-42", title="合成不匹配职位")
        bases = (
            ("conversation_start_already_performed", [
                WorkflowDecisionRecord(
                    operation_id="op-old-paused", workflow_id=records.WORKFLOW_ID,
                    decision_type="conversation_start", subject_type="job",
                    subject_key="42",
                    decision_value="verified_job_detail", authorized=True,
                    authorization_source="policy_default", action_taken=True,
                    action_result="performed",
                    created_at="2026-12-26T10:00:00+08:00",
                    updated_at="2026-12-26T10:00:00+08:00",
                ),
            ]),
            ("conversation_start_greeting_present", [
                WorkflowDecisionRecord(
                    operation_id="op-old-paused", workflow_id=records.WORKFLOW_ID,
                    decision_type="send_text", subject_type="job", subject_key="42",
                    decision_value="synthetic", authorized=True,
                    authorization_source="policy_default", action_taken=True,
                    action_result="performed",
                    created_at="2026-12-26T10:00:00+08:00",
                    updated_at="2026-12-26T10:00:00+08:00",
                ),
            ]),
            ("conversation_start_greeting_present", [
                WorkflowDecisionRecord(
                    operation_id="op-old-paused", workflow_id=records.WORKFLOW_ID,
                    decision_type="job_completed", subject_type="job", subject_key="42",
                    decision_value="verified_outbound_message", authorized=True,
                    authorization_source="policy_default", action_taken=True,
                    action_result="performed",
                    created_at="2026-12-26T10:00:00+08:00",
                    updated_at="2026-12-26T10:00:00+08:00",
                ),
            ]),
            ("conversation_start_already_performed", [
                HRConversation(
                    conversation_key="boss:contact:synthetic-recovery",
                    platform="boss", contact_name="合成招聘者", company="合成公司",
                    position=summary.ref.title, job_id=42,
                    created_at="2026-12-26T10:00:00+08:00",
                    updated_at="2026-12-26T10:00:00+08:00",
                ),
            ]),
        )
        for reason, extra_rows in bases:
            with self.subTest(reason=reason, extra=len(extra_rows)):
                ctx = self._ctx(
                    max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
                )
                decision_id = self._seed_unknown_conversation_start(
                    ctx, job_id=42, title=summary.ref.title,
                    company=summary.ref.company, recruiter=summary.ref.recruiter,
                    dedupe_key="boss:platform:job-42", extra_rows=extra_rows,
                )
                before = self._raw_decision(ctx, decision_id)
                actions = self._actions(
                    summaries=[summary],
                    details={summary.ref.stable_id: self._detail(summary)},
                    recover_outcome=self._dismissed(),
                )
                result = self._run(ctx, actions)

                self.assertEqual(result.status, "skipped")
                self.assertEqual(result.reason, "no_more_jobs")
                self.assertEqual(result.errors, ())
                self.assertEqual(result.effect_may_have_occurred, False)
                self.assertEqual(result.recovered_conversation_start, 0)
                self.assertEqual(result.greetings_sent, 0)
                self.assertNotIn("recover_job_match_suggestion", actions.calls)
                self.assertEqual(self._raw_decision(ctx, decision_id), before)

        # 动作返回的关闭证据不足：不调用记录收敛，保持 unknown 零写库并跳过该职位。
        ctx = self._ctx(max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60)
        decision_id = self._seed_unknown_conversation_start(
            ctx, job_id=42, title=summary.ref.title, company=summary.ref.company,
            recruiter=summary.ref.recruiter, dedupe_key="boss:platform:job-42",
        )
        before = self._raw_decision(ctx, decision_id)
        invalid_result = JobMatchSuggestionRecoveryResult(
            status="dismissed", reason="job_match_suggestion",
            page=None, close_clicks=2, identity_matched=True,
            dialog_present=True, returned_to_detail=True,
        )
        actions = self._actions(
            summaries=[summary],
            details={summary.ref.stable_id: self._detail(summary)},
            recover_outcome=invalid_result,
        )
        result = self._run(ctx, actions)
        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.reason, "no_more_jobs")
        self.assertEqual(result.recovered_conversation_start, 0)
        self.assertEqual(result.skipped_reconciliation, 1)
        self.assertEqual(actions.calls.count("recover_job_match_suggestion"), 1)
        self.assertEqual(actions.calls.count("open_job"), 0)
        self.assertEqual(self._raw_decision(ctx, decision_id), before)

        # 记录层拒绝错误决定/job/operation 身份或非法证据，不修改任何行。
        repeat_ctx = RunContext(
            connection=ctx.connection, operation_id="op-bad-identity", max_seconds=600,
        )
        for kwargs in (
            dict(decision_id=decision_id + 999, job_id=42, operation_id="op-old-paused"),
            dict(decision_id=decision_id, job_id=999, operation_id="op-old-paused"),
            dict(decision_id=decision_id, job_id=42, operation_id="other-operation"),
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(records.RecordError):
                    records.converge_unknown_conversation_start(
                        repeat_ctx, **kwargs,
                        evidence={
                            "dialog": "job_match_suggestion", "identity_matched": True,
                            "closed": True, "returned_to_detail": True, "close_clicks": 1,
                        },
                    )
                self.assertEqual(self._raw_decision(ctx, decision_id), before)
        with self.assertRaises(records.RecordError) as raised:
            records.converge_unknown_conversation_start(
                repeat_ctx, decision_id=decision_id, job_id=42,
                operation_id="op-old-paused",
                evidence={
                    "dialog": "job_match_suggestion", "identity_matched": True,
                    "closed": False, "returned_to_detail": True, "close_clicks": 1,
                },
            )
        self.assertEqual(raised.exception.reason, "conversation_start_recovery_evidence_invalid")
        self.assertEqual(self._raw_decision(ctx, decision_id), before)

    def test_pending_operation_still_blocks_before_unknown_recovery(self):
        """未终态 pending operation 仍按原合同阻塞，不抢先恢复或调用设备恢复动作。"""

        summary = self._summary("job-42", title="合成不匹配职位")
        ctx = self._ctx(max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60)
        decision_id = self._seed_unknown_conversation_start(
            ctx, job_id=42, title=summary.ref.title, company=summary.ref.company,
            recruiter=summary.ref.recruiter, dedupe_key="boss:platform:job-42",
        )
        with transaction(ctx.connection):
            insert_model(ctx.connection, OperationRecord(
                operation_id="op-pending", platform="boss",
                workflow_id=records.WORKFLOW_ID,
                started_at="2026-12-26T10:01:00+08:00",
            ))
        before = self._raw_decision(ctx, decision_id)
        actions = self._actions(
            summaries=[summary],
            details={summary.ref.stable_id: self._detail(summary)},
            recover_outcome=self._dismissed(),
        )
        result = self._run(ctx, actions)
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "pending_operation")
        self.assertEqual(actions.calls, [])
        self.assertEqual(self._raw_decision(ctx, decision_id), before)

    def test_budget_drop_after_completed_job_preserves_progress(self):
        """完成一个职位后预算跌到余量内时停在下个职位之前，保留已完成计数。"""

        first = self._summary("platform-budget-first", title="合成职位一")
        second = self._summary("platform-budget-second", title="合成职位二")
        ctx = self._ctx(
            max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
        )
        actions = self._actions(
            summaries=[first, second],
            details={first.ref.stable_id: self._detail(first),
                     second.ref.stable_id: self._detail(second)},
            ctx=ctx, budget_after_first=30.0,
        )
        result = self._run(ctx, actions, batch_size=2)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "time_budget_reached")
        self.assertEqual(result.greetings_sent, 1)
        self.assertEqual(result.skipped_completed, 1)
        self.assertEqual(result.duplicates_skipped, 1)
        # 第二个职位在下个循环被发现但未打开，只对第一个职位发生副作用。
        self.assertEqual(actions.calls.count("open_job"), 1)
        self.assertEqual(actions.calls.count("start_conversation"), 1)
        self.assertEqual(actions.calls.count("send_text"), 1)
        decision_counts = self._decision_counts(ctx)
        self.assertEqual(decision_counts.get("conversation_start"), 1)
        self.assertEqual(decision_counts.get("send_text"), 1)
        self.assertEqual(decision_counts.get("job_completed"), 1)
        operation = self._operation(ctx)
        self.assertEqual(operation["final_status"], "closed")
        self.assertEqual(operation["final_reason"], "time_budget_reached")
        self.assertEqual(json.loads(operation["run_detail"]), {"jobs_completed": 1})


    def _preference_profile(self) -> Profile:
        """构造含虚构本地偏好与合成职业方向事实、期望薪资高于四十千的画像。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=1),
            identity=ProfileIdentity(
                disclosure=(
                    "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），"
                    "代为与您沟通。项目实现：https://github.com/bin448482/job-agent"
                ),
                first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            salary_floor_k=40,
            preferences={
                "schema_version": 1,
                "role_preferences": {
                    "priority": ["target_direction_a"],
                    "avoid": ["avoid_direction_b"],
                    "notes": ["虚构合成方向说明。"],
                },
                "reply_guidance": [],
                "sensitive_topics": [],
                "disclosure_note": None,
            },
            facts=[
                ProfileFact(
                    id="sample_experience", topic="职业方向",
                    text="虚构示例：负责过target_direction_a与观测记录整理",
                    handling="answerable", source_revision=1,
                ),
                ProfileFact(
                    id="sample_language", topic="语言能力",
                    text="虚构示例：可使用示例语言进行工作沟通",
                    handling="answerable", source_revision=1,
                ),
            ],
        )

    def test_new_jobs_role_fit_only_greets_matched_preference_jobs(self):
        """列表卡片即按本地虚构偏好过滤 mismatch/uncertain 岗位，只给目标岗位发首页招呼。"""

        from workflows.llm import DEFAULT_GREETING, compose_greeting as compose_profile_greeting

        target = self._summary(
            "job-target-role", title="target_direction_a工程师", company="虚构示例科技公司",
            recruiter="合成招聘者甲", salary="45-60K",
        )
        skipped = [
            self._summary(
                "job-avoid-1", title="avoid_direction_b主管", company="虚构示例教育公司",
                recruiter="合成招聘者乙", salary="25-40K",
            ),
            self._summary(
                "job-avoid-2", title="avoid_direction_b专员", company="虚构示例培训公司",
                recruiter="合成招聘者丙", salary="15-25K",
            ),
            self._summary(
                "job-avoid-3", title="avoid_direction_b讲师", company="虚构示例咨询公司",
                recruiter="合成招聘者丁", salary="20-30K",
            ),
            self._summary(
                "job-avoid-4", title="avoid_direction_b顾问", company="虚构示例商贸公司",
                recruiter="合成招聘者戊", salary="15-35K",
            ),
            self._summary(
                "job-low", title="综合事务岗", company="虚构示例服务公司",
                recruiter="合成招聘者己", salary="15-35K",
            ),
            self._summary(
                "job-uncertain", title="other_direction_c专员", company="虚构示例电商公司",
                recruiter="合成招聘者庚", salary="25-40K",
            ),
        ]
        summaries = [target, *skipped]
        details = {
            target.ref.stable_id: self._detail(
                target, description="负责target_direction_a与观测记录整理。",
            ),
        }
        for summary in skipped:
            details[summary.ref.stable_id] = self._detail(summary)
        ctx = self._ctx(
            max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
            operation_id="op-role-fit-list",
        )
        actions = self._actions(summaries=summaries, details=details)
        result = self._run(
            ctx, actions, batch_size=1, profile=self._preference_profile(),
            compose_greeting=lambda detail: compose_profile_greeting(self._preference_profile()),
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "batch_size_reached")
        self.assertEqual(result.errors, ())
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.greetings_sent, 1)
        self.assertEqual(result.contacts_started, 1)
        self.assertEqual(result.skipped_role_mismatch, 5)
        self.assertEqual(result.skipped_role_uncertain, 1)
        self.assertEqual(actions.sent_texts, [DEFAULT_GREETING])
        self.assertIn("www.miidea.top", actions.sent_texts[0])
        self.assertNotIn("github.com", actions.sent_texts[0])
        self.assertEqual(actions.opened_stable_ids, ["job-target-role"])
        self.assertEqual(actions.started_stable_ids, ["job-target-role"])
        self.assertEqual(actions.calls.count("start_conversation"), 1)
        self.assertEqual(actions.calls.count("send_text"), 1)

        for summary in skipped:
            with self.subTest(stable_id=summary.ref.stable_id):
                job_id = self._job_id_by_stable(ctx, summary.ref.stable_id)
                rows = ctx.connection.execute(
                    "SELECT decision_type, action_result, decision_value "
                    "FROM workflow_decisions WHERE subject_key = ? ORDER BY id",
                    (str(job_id),),
                ).fetchall()
                self.assertEqual(
                    [(row[0], row[1]) for row in rows],
                    [("job_role_filter", "not_performed")],
                )
                payload = json.loads(rows[0][2])
                self.assertIn(payload["reason"], {"role_mismatch", "role_uncertain"})
                self.assertEqual(payload["evidence"]["stage"], "list_card")
                self.assertFalse(ctx.connection.execute(
                    "SELECT 1 FROM hr_conversations WHERE job_id = ?", (job_id,),
                ).fetchone())
        self.assertEqual(
            records.job_decision_state(
                ctx.connection, self._job_id_by_stable(ctx, "job-target-role"),
            ),
            "completed",
        )
        self.assertEqual(
            records.job_decision_state(
                ctx.connection, self._job_id_by_stable(ctx, "job-uncertain"),
            ),
            "skipped_role_uncertain",
        )
        self.assertEqual(
            records.job_decision_state(
                ctx.connection, self._job_id_by_stable(ctx, "job-avoid-1"),
            ),
            "skipped_role_mismatch",
        )

        repeat_ctx = RunContext(
            connection=ctx.connection, operation_id="op-role-fit-list-repeat",
            max_seconds=600,
        )
        repeat_actions = self._actions(summaries=summaries, details=details)
        repeat = self._run(
            repeat_ctx, repeat_actions, batch_size=1, profile=self._preference_profile(),
        )
        self.assertEqual(repeat.status, "skipped")
        self.assertEqual(repeat.reason, "no_more_jobs")
        self.assertEqual(repeat.greetings_sent, 0)
        self.assertEqual(repeat.skipped_role_mismatch, 5)
        self.assertEqual(repeat.skipped_role_uncertain, 1)
        for forbidden in ("open_job", "start_conversation", "send_text"):
            self.assertNotIn(forbidden, repeat_actions.calls)

    def test_new_jobs_detail_role_downgrade_skips_before_start_and_returns_list(self):
        """卡片命中目标词但详情出现排除偏好时，开聊前保守跳过并返回列表。"""

        summary = self._summary(
            "job-detail-downgrade", title="target_direction_a工程师",
            company="虚构示例科技公司", recruiter="合成招聘者", salary="45-60K",
        )
        detail = self._detail(
            summary,
            description="岗位实际负责avoid_direction_b与提成结算。",
        )
        ctx = self._ctx(
            max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
            operation_id="op-role-fit-detail",
        )
        actions = self._actions(
            summaries=[summary], details={summary.ref.stable_id: detail},
        )
        result = self._run(ctx, actions, batch_size=1, profile=self._preference_profile())

        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.reason, "no_more_jobs")
        self.assertEqual(result.greetings_sent, 0)
        self.assertEqual(result.contacts_started, 0)
        self.assertEqual(result.skipped_role_uncertain, 1)
        self.assertEqual(result.skipped_role_mismatch, 0)
        self.assertEqual(actions.opened_stable_ids, ["job-detail-downgrade"])
        self.assertEqual(actions.calls.count("start_conversation"), 0)
        self.assertEqual(actions.calls.count("send_text"), 0)
        self.assertEqual(actions.calls.count("return_to"), 1)
        job_id = self._job_id_by_stable(ctx, "job-detail-downgrade")
        rows = ctx.connection.execute(
            "SELECT decision_type, action_result, decision_value "
            "FROM workflow_decisions WHERE subject_key = ? ORDER BY id",
            (str(job_id),),
        ).fetchall()
        self.assertEqual(
            [(row[0], row[1]) for row in rows],
            [("job_role_filter", "not_performed")],
        )
        payload = json.loads(rows[0][2])
        self.assertEqual(payload["reason"], "role_uncertain")
        self.assertEqual(payload["evidence"]["stage"], "job_detail")

    def test_lifecycle_detail_stage_role_and_duplicate_skips(self):
        """详情阶段：岗位方向降级（mismatch）与详情补齐身份后才命中的重复会话均返回列表跳过。"""

        cases = (
            (
                "detail_role_mismatch",
                self._summary(
                    "job-detail-avoid", title="target_direction_a工程师",
                    company="虚构示例科技公司", recruiter="合成招聘者甲",
                    salary="45-60K",
                ),
                lambda summary: self._detail(
                    self._summary(
                        summary.ref.stable_id, title="avoid_direction_b主管",
                        company=summary.ref.company, recruiter=summary.ref.recruiter,
                        salary=summary.salary,
                    ),
                    description="负责avoid_direction_b与客户跟进。",
                ),
                "skipped_role_mismatch", "role_mismatch", {"stage": "job_detail"},
                self._preference_profile(),
            ),
            (
                "detail_identity_resolved_duplicate",
                self._summary(
                    "job-detail-duplicate", title="重复职位",
                    company="合成公司", recruiter=None,
                ),
                lambda summary: self._detail(self._summary(
                    summary.ref.stable_id, title=summary.ref.title,
                    company=summary.ref.company, recruiter="合成招聘者",
                )),
                "skipped_duplicate", "duplicate_greeting_already_verified",
                {"matched_job_id": 198},
                None,
            ),
        )
        for (
            name, summary, detail_for, expected_state, expected_reason,
            expected_evidence, profile,
        ) in cases:
            with self.subTest(case=name):
                ctx = self._ctx(
                    max_seconds=600, remaining=NEW_JOB_CHAIN_RESERVE_SECONDS + 60,
                    operation_id=f"op-lifecycle-{name}",
                )
                if name == "detail_identity_resolved_duplicate":
                    self._seed_completed_greeting(
                        ctx, job_id=198, title=summary.ref.title,
                        company="合成公司", recruiter="合成招聘者",
                    )
                detail = detail_for(summary)
                actions = self._actions(
                    summaries=[summary],
                    details={summary.ref.stable_id: detail},
                )
                result = self._run(ctx, actions, batch_size=1, profile=profile)

                self.assertEqual(result.status, "skipped")
                self.assertEqual(result.reason, "no_more_jobs")
                self.assertEqual(result.greetings_sent, 0)
                self.assertEqual(result.contacts_started, 0)
                self.assertEqual(result.errors, ())
                self.assertEqual(actions.opened_stable_ids, [summary.ref.stable_id])
                self.assertEqual(actions.calls.count("start_conversation"), 0)
                self.assertEqual(actions.calls.count("send_text"), 0)
                self.assertEqual(actions.calls.count("return_to"), 1)
                job_id = self._job_id_by_stable(ctx, summary.ref.stable_id)
                self.assertEqual(
                    records.job_decision_state(ctx.connection, job_id),
                    expected_state,
                )
                rows = ctx.connection.execute(
                    "SELECT decision_type, action_result, decision_value "
                    "FROM workflow_decisions WHERE subject_key = ? ORDER BY id",
                    (str(job_id),),
                ).fetchall()
                if expected_state == "skipped_role_mismatch":
                    self.assertEqual(result.skipped_role_mismatch, 1)
                    self.assertEqual(result.skipped_role_uncertain, 0)
                    self.assertEqual(
                        [(row[0], row[1]) for row in rows],
                        [("job_role_filter", "not_performed")],
                    )
                    payload = json.loads(rows[0][2])
                    for key, value in expected_evidence.items():
                        self.assertEqual(payload["evidence"][key], value)
                else:
                    self.assertEqual(result.skipped_duplicate, 1)
                    self.assertEqual(result.duplicates_skipped, 1)
                    self.assertEqual(
                        [(row[0], row[1]) for row in rows],
                        [("job_duplicate", "not_performed")],
                    )
                    payload = json.loads(rows[0][2])
                    for key, value in expected_evidence.items():
                        self.assertEqual(payload["evidence"][key], value)
                self.assertEqual(payload["reason"], expected_reason)


class ResumeAfterVisualTests(unittest.TestCase):
    """简历点击后的视觉结论只在通过且出现对勾/请求中时确认已发送。"""

    def _review(self, passed: bool, page: str | None):
        """构造只需 passed/observed_page 的视觉结果替身。"""

        return SimpleNamespace(
            passed=passed, observation=SimpleNamespace(observed_page=page))

    def test_confirmed_only_for_green_check_or_requesting(self) -> None:
        """对勾和请求中可确认；可操作、无变化、失败或缺失均不确认。"""

        self.assertTrue(unread_helpers._resume_after_confirmed(
            self._review(True, "resume_check_appeared")))
        self.assertTrue(unread_helpers._resume_after_confirmed(
            self._review(True, "resume_requesting")))
        for passed, page in (
            (False, "resume_check_appeared"),
            (True, "resume_no_change"),
            (True, "resume_actionable"),
            (True, "page_loading"),
            (True, None),
        ):
            with self.subTest(page=page):
                self.assertFalse(unread_helpers._resume_after_confirmed(
                    self._review(passed, page)))
        self.assertFalse(unread_helpers._resume_after_confirmed(None))
