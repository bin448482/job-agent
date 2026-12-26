"""验证新职位关闭页、预算预留与简历发送后确认。"""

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
from actions.device.interface import DeviceState
from database.queries import open_db
from llm.schemas import Profile, ProfileIdentity, ProfileSource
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

    def _summary(self, stable_id: str, title: str = "合成职位") -> JobSummary:
        """构造带平台稳定 ID 的合成职位摘要，身份可确定性复用。"""

        return JobSummary(
            ref=JobRef(
                stable_id=stable_id, title=title, company="合成公司",
                recruiter="合成招聘者", source=JobsSource.NEW_NOTICE,
            ),
            salary="20-30K", location="深圳", experience=None, education=None,
            visible_attributes=(), missing_fields=(), unresolved_fields=(),
        )

    def _detail(self, summary: JobSummary) -> JobDetail:
        """构造与摘要身份一致的合成详情，供保存与沟通前置使用。"""

        return JobDetail(
            ref=summary.ref, salary="20-30K", location="深圳", experience=None,
            education=None, description="合成职位描述", communication_action="立即沟通",
            visible_text=(), missing_fields=(), field_conflicts=(),
            completeness="partial", completeness_evidence=(),
            scroll_attempted=False, scroll_changed=None, expanded=None,
        )

    def _started(self, summary: JobSummary) -> ConversationStartResult:
        """构造新沟通成功结果，仅用于驱动后续发送。"""

        return ConversationStartResult(
            ref=ConversationRef(
                contact="合成招聘者", company="合成公司", job=summary.ref.title,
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

    def _actions(self, *, summaries, details, ctx=None, budget_after_first=None):
        """构造新职位 fake actions，记录动作调用并按脚本更新剩余预算。"""

        started_map = {summary.ref.stable_id: self._started(summary) for summary in summaries}

        class _FakeActions:
            """按脚本返回列表/详情/沟通/发送，不接触设备或 ADB。"""

            def __init__(self) -> None:
                self.calls: list[str] = []
                self.sent_texts: list[str] = []
                self.device = SimpleNamespace(
                    trace=SimpleNamespace(available=True),
                    get_state=lambda *, timeout_s: DeviceState.READY,
                )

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
                return details[ref.stable_id]

            def start_conversation(self, ref, *, timeout_s):
                self.calls.append("start_conversation")
                return started_map[ref.stable_id]

            def send_text(
                self, ref, text, *, keyboard_package, timeout_s, verify_identity,
                replace_verified_draft_sha256=(),
            ):
                self.calls.append("send_text")
                self.sent_texts.append(text)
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

    def _run(self, ctx, actions, *, batch_size: int = 1, compose_greeting=None) -> object:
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
