"""验证工作流入口、授权边界和审计错误处理。"""

import json
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from types import SimpleNamespace
from typing import TypedDict
from unittest.mock import MagicMock, call, patch

from pathlib import Path

from pydantic import ValidationError

from actions.boss import (
    BossActionError,
    ClickableCandidate,
    ConversationStartResult,
    JobDetail,
    JobRef,
    JobSummary,
    JobsSource,
    ListPage,
    PageKind,
    PageState,
    RecoveryEvidence,
    SendTextResult,
)
from actions.boss.messages import (
    ConversationKind,
    ConversationRef,
    ConversationSummary,
    ConversationView,
    Message,
    MessageDirection,
    MessageType,
)
from actions.device.interface import DeviceState
from config.settings import Settings
from config import ConfigError, load_settings
from database.models import HRConversation, HRMessage, Job, OperationRecord, WorkflowDecision as WorkflowDecisionRecord
from database.queries import SCHEMA_PATH, get_inbox_item, insert_model, open_db, transaction
from llm.client import JsonCallResult
from llm.preflight import project_profile
from llm.schemas import Profile, ProfileFact, ProfileIdentity, ProfileSource, UiRecoveryPlan
from llm.visual_review import VisualReviewResult
from workflows import (
    WorkflowDecision,
    handle_unread_hr,
    handle_unread_hr_async,
    process_new_jobs,
    records,
)
from workflows.boss.new_jobs import NEW_JOB_CHAIN_RESERVE_SECONDS, run_new_job_batch
from workflows.boss.hr_decision import (
    _BELOW_FLOOR_REFUSAL,
    _SALARY_ACK_REPLY,
    _SALARY_DEFER_REPLY,
    decide_hr_intent,
)
from workflows.boss import graph_runtime, unread_capture, unread_graph, unread_recovery
from workflows.boss.unread import (
    helpers as unread_helpers,
    nodes_actions as unread_nodes_actions,
    nodes_capture as unread_nodes_capture,
    nodes_entry as unread_nodes_entry,
    nodes_exit as unread_nodes_exit,
    nodes_reply as unread_nodes_reply,
)
from workflows.boss.inbox_verify import (
    InboxVerifyInput, KnownOutboundMessage, KnownTopAction, TopActionContext,
    run_inbox_verify,
)
from workflows.boss.unread_capture import (
    _target_message_key, collect_conversation_history, outbound_message_key_for_view,
)
from workflows.boss.unread_recovery import RecoveryOutcome, UnreadRecovery
from workflows.context import RunContext
from workflows.decision import run_workflow
from scripts.init_database import validate_schema_report


DEFAULT_DISCLOSURE_TEXT = "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent"
DEFAULT_GREETING_TEXT = "您好，我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent"


class ProfileResumeFieldsTests(unittest.TestCase):
    """验证本地简历展示字段兼容旧画像且不改变模型事实投影。"""

    def _profile(self, facts=None, **fact_fields) -> Profile:
        """用合成事实及可选字段构造画像，供合同和投影回归使用。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=1),
            identity=ProfileIdentity(
                disclosure=DEFAULT_DISCLOSURE_TEXT,
                first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            facts=facts if facts is not None else [{
                "id": "sample_skill", "topic": "示例技能",
                "text": "虚构示例：后端开发", "handling": "answerable",
                "source_revision": 1, **fact_fields,
            }],
        )

    def test_legacy_facts_accept_missing_resume_fields(self):
        """旧画像不提供简历展示字段时仍有效，并使用空值默认值。"""

        fact = self._profile().facts[0]

        self.assertIsNone(fact.section)
        self.assertIsNone(fact.order)

    def test_resume_fields_preserve_valid_values(self):
        """七种板块及非负顺序值被接受，并原样保存在序列化结果中。"""

        for order, section in enumerate((
            "summary", "education", "experience", "project", "skill", "award", "other",
        )):
            with self.subTest(section=section, order=order):
                fact = self._profile(section=section, order=order).model_dump()["facts"][0]
                self.assertEqual(fact["section"], section)
                self.assertEqual(fact["order"], order)

    def test_resume_fields_reject_invalid_values(self):
        """未知板块、负数顺序及布尔顺序均在严格合同边界被拒绝。"""

        for fields in ({"section": "hobbies"}, {"order": -1}, {"order": True}):
            with self.subTest(fields=fields):
                with self.assertRaises(ValidationError):
                    self._profile(**fields)

    def test_resume_fields_do_not_change_projection_or_omissions(self):
        """分组和逆序展示值不改变事实顺序、字段、权限过滤或重复遗漏键。"""

        direct = self._profile().model_dump(exclude_none=True)["facts"][0]
        facts = [
            direct,
            {**direct, "id": "sample_transfer", "text": "虚构示例：同类经验可迁移",
             "kind": "transfer"},
            {**direct, "id": "sample_duplicate"},
            {**direct, "id": "sample_internal", "text": "虚构示例：内部备注",
             "handling": "internal_only"},
        ]
        baseline = project_profile(self._profile(facts))
        decorated = project_profile(self._profile([
            {**fact, "section": "skill" if index % 2 else "summary", "order": 9 - index}
            for index, fact in enumerate(facts)
        ]))

        self.assertEqual(
            [(fact.id, fact.topic, fact.text, fact.kind, fact.source_revision)
             for fact in decorated.facts],
            [(fact.id, fact.topic, fact.text, fact.kind, fact.source_revision)
             for fact in baseline.facts],
        )
        self.assertEqual([fact.id for fact in decorated.facts],
                         ["sample_skill", "sample_transfer"])
        self.assertEqual(decorated.omitted_fact_keys, baseline.omitted_fact_keys)
        self.assertEqual(decorated.omitted_fact_keys, ("sample_duplicate",))
        self.assertTrue(all(set(fact.model_dump()) == {
            "id", "topic", "text", "kind", "source_revision",
        } for fact in decorated.facts))

    def test_experience_section_does_not_project_resume_pointer(self):
        """即使标为经历，简历指针仍被过滤且不计入上限遗漏键。"""

        projection = project_profile(self._profile(
            text="以简历为准", section="experience", order=0,
        ))

        self.assertEqual(projection.facts, ())
        self.assertEqual(projection.omitted_fact_keys, ())

    def test_resume_fields_preserve_contact_data_rejection(self):
        """展示字段不绕过合成邮箱正文或联系方式事实键的既有禁令。"""

        for fields in ({"text": "synthetic@example.invalid"}, {"id": "email"}):
            with self.subTest(fields=fields):
                with self.assertRaisesRegex(ValidationError, "profile_contact_data_forbidden"):
                    self._profile(section="other", order=0, **fields)


class MemoryDatabase:
    """为测试收集决定和操作审计记录。"""

    def __init__(self):
        """初始化空审计记录集合。"""
        self.decisions = []
        self.operations = []

    def record_workflow_decision(self, record):
        """保存一条决定记录。"""
        self.decisions.append(dict(record))

    def record_operation(self, record):
        """保存一条操作记录。"""
        self.operations.append(dict(record))


class WorkflowTests(unittest.TestCase):
    """覆盖外部决定驱动的同步和异步工作流行为。"""

    def test_unread_hr_executes_authorized_decision_and_records_audit(self):
        """授权决定执行一次，并写入决定与操作记录。"""
        database = MemoryDatabase()
        executed = []

        result = handle_unread_hr(
            [WorkflowDecision("reply", True, {"message": "hello"}, "d1")],
            actions_factory=lambda name: lambda parameters: executed.append((name, parameters)),
            database_adapter=database,
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(executed, [("reply", {"message": "hello"})])
        self.assertEqual(database.decisions[0]["status"], "authorized")
        self.assertEqual(database.operations[0]["status"], "completed")
        self.assertEqual(database.operations[0]["operation_id"], "d1")

    def test_new_jobs_denied_decision_does_not_resolve_or_execute_action(self):
        """未经授权的决定被审计但不调用动作工厂。"""
        database = MemoryDatabase()
        factory_calls = []

        result = process_new_jobs(
            [{"action": "apply", "authorized": False, "decision_id": "d2"}],
            actions_factory=lambda name: factory_calls.append(name),
            database_adapter=database,
        )

        self.assertEqual(result.status, "unauthorized")
        self.assertEqual(factory_calls, [])
        self.assertEqual(database.decisions[0]["status"], "unauthorized")
        self.assertEqual(database.operations[0]["status"], "unauthorized")

    def test_invalid_decision_is_reported_and_later_decisions_continue(self):
        """无效输入不阻断后续独立决定的处理。"""
        database = MemoryDatabase()
        executed = []

        result = run_workflow(
            "test",
            [
                {"action": "apply", "authorized": "yes"},
                {"action": "save", "authorized": True, "decision_id": "d3"},
            ],
            actions_factory=lambda name: lambda parameters: executed.append(name),
            database_adapter=database,
        )

        self.assertEqual(executed, ["save"])
        self.assertEqual([item.status for item in result.actions], ["invalid", "completed"])
        self.assertEqual(len(database.decisions), 1)
        self.assertEqual(result.status, "partial")

    def test_action_failure_is_recorded_and_next_action_runs(self):
        """单个动作异常被记录为失败，后续动作仍可执行。"""
        database = MemoryDatabase()

        def action_factory(name):
            """为测试提供一个失败动作和一个成功动作。"""
            if name == "fail":
                def fail(parameters):
                    """产生可验证的动作错误。"""
                    raise RuntimeError("action failed")
                return fail
            return lambda parameters: "ok"

        result = run_workflow(
            "test",
            [
                WorkflowDecision("fail", True, decision_id="d4"),
                WorkflowDecision("succeed", True, decision_id="d5"),
            ],
            actions_factory=action_factory,
            database_adapter=database,
        )

        self.assertEqual([item.status for item in result.actions], ["failed", "completed"])
        self.assertEqual(database.operations[0]["status"], "failed")
        self.assertIn("RuntimeError: action failed", database.operations[0]["error"])
        self.assertEqual(result.status, "partial")

    def test_database_write_error_is_returned_without_hiding_action_result(self):
        """审计写入错误可见，且不会丢失已经完成的动作结果。"""

        class BrokenDatabase(MemoryDatabase):
            """模拟决定审计写入失败的适配器。"""

            def record_workflow_decision(self, record):
                """在保存决定时产生错误。"""
                raise OSError("database unavailable")

        result = process_new_jobs(
            [WorkflowDecision("save", True, decision_id="d6")],
            actions_factory=lambda name: lambda parameters: "saved",
            database_adapter=BrokenDatabase(),
        )

        self.assertEqual(result.actions[0].value, "saved")
        self.assertEqual(result.status, "partial")
        self.assertTrue(any("database unavailable" in error for error in result.errors))

    def test_async_handler_awaits_actions_and_audit_adapter(self):
        """异步入口等待异步动作和异步数据库写入。"""
        import asyncio

        class AsyncDatabase:
            """收集异步写入的审计记录。"""

            def __init__(self):
                """创建空记录列表。"""
                self.decisions = []
                self.operations = []

            async def record_workflow_decision(self, record):
                """异步保存决定记录。"""
                self.decisions.append(dict(record))

            async def record_operation(self, record):
                """异步保存操作记录。"""
                self.operations.append(dict(record))

        async def run():
            """调用待验证的异步入口。"""
            database = AsyncDatabase()

            async def action(parameters):
                """模拟异步动作返回职位标识。"""
                return parameters["job_id"]

            result = await handle_unread_hr_async(
                [{"action": "archive", "authorized": True, "parameters": {"job_id": 9}}],
                actions_factory=lambda name: action,
                database_adapter=database,
            )
            return result, database

        result, database = asyncio.run(run())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.actions[0].value, 9)
        self.assertEqual(len(database.decisions), 1)
        self.assertEqual(len(database.operations), 1)


def _message(
    message_id: str | None,
    direction: MessageDirection,
    content: str | None,
) -> Message:
    """构造用于补读核对测试的文本消息。"""

    return Message(
        message_id=message_id,
        direction=direction,
        type=MessageType.TEXT,
        content=content,
    )


def _system_notice(content: str) -> Message:
    """构造平台系统提示行，验证其不参与移动与一致性判断。"""

    return Message(
        direction=MessageDirection.SYSTEM,
        type=MessageType.UNKNOWN,
        content=content,
    )


def _view(
    messages: list[Message],
    *,
    tail: bool | None = None,
    top: bool = False,
) -> ConversationView:
    """把一屏消息包装为补读逻辑使用的会话视口。"""

    return ConversationView(
        ref=None,
        messages=tuple(messages),
        read_scope="viewport",
        latest_tail_visible=tail,
        history_start_visible=top,
    )


def _business_fillers(count: int, prefix: str = "f") -> list[Message]:
    """生成指定数量的出站业务填充消息，用于把视口撑过短会话阈值。"""

    return [
        _message(f"{prefix}{index}", MessageDirection.OUTBOUND, f"填充{index}")
        for index in range(count)
    ]


class _FakeHistoryContext:
    """提供可脚本化的剩余时间预算，驱动补读向上/向下循环。"""

    def __init__(self, remaining: float = 1000.0) -> None:
        """记录初始预算与是否被脚本标记为耗尽。"""

        self.remaining = remaining
        self.exhausted = False
        self.timeout_s = 30.0

    def remaining_seconds(self) -> float:
        """返回当前剩余预算；被标记耗尽后固定返回零。"""

        if self.exhausted:
            return 0.0
        return self.remaining


class _FakeHistoryActions:
    """按脚本返回向上/向下滚动视口与最终最新视口，模拟补读往返。"""

    def __init__(
        self,
        *,
        up_views: list,
        down_views: list,
        fresh,
        ctx: _FakeHistoryContext | None = None,
        exhaust_after_down: int | None = None,
    ) -> None:
        """保存脚本视口与可选预算耗尽阈值。"""

        self.up_views = list(up_views)
        self.down_views = list(down_views)
        self.fresh = fresh
        self.ctx = ctx
        self.exhaust_after_down = exhaust_after_down
        self.up_calls = 0
        self.down_calls = 0

    def scroll_conversation(self, direction, *, timeout_s, expected_ref):
        """返回下一条脚本视口；脚本项为异常时直接抛出。"""

        if direction == "up":
            item = self.up_views[min(self.up_calls, len(self.up_views) - 1)]
            self.up_calls += 1
            if isinstance(item, Exception):
                raise item
            return item
        item = self.down_views[min(self.down_calls, len(self.down_views) - 1)]
        self.down_calls += 1
        if (
            self.ctx is not None
            and self.exhaust_after_down is not None
            and self.down_calls >= self.exhaust_after_down
        ):
            self.ctx.exhausted = True
        if isinstance(item, Exception):
            raise item
        return item

    def read_conversation(self, *, expected_ref, timeout_s):
        """返回最终最新视口；脚本为异常时模拟读取失败。"""

        if isinstance(self.fresh, Exception):
            raise self.fresh
        return self.fresh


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


class ConversationHistoryTests(unittest.TestCase):
    """覆盖补读回位核对：只比较最新业务消息与目标入站，不整屏全等。"""

    _NOTICE = "以下是30天内的聊天记录"

    def _run(
        self,
        *,
        up_views,
        down_views,
        fresh,
        baseline,
        ctx=None,
        conversation_key=None,
        exhaust_after_down=None,
        short_viewport_limit=0,
    ):
        """用脚本视口运行补读，返回结果供各用例断言。

        默认把短会话阈值置零，隔离“短视口跳过”以免影响滚动机制断言；
        短会话跳过行为由专门用例显式传入阈值覆盖。
        """

        actions = _FakeHistoryActions(
            up_views=up_views,
            down_views=down_views,
            fresh=fresh,
            ctx=ctx,
            exhaust_after_down=exhaust_after_down,
        )
        self.last_actions = actions
        with patch(
            "workflows.boss.unread_capture.HISTORY_SHORT_VIEWPORT_LIMIT",
            short_viewport_limit,
        ):
            return collect_conversation_history(
                ctx or _FakeHistoryContext(),
                actions,
                None,
                baseline,
                conversation_key=conversation_key,
            )

    def test_extra_system_notice_does_not_pause_or_enter_history(self):
        """补读后多出系统提示行时仍视为回到底部，历史不含系统行。"""

        a1 = _message("a1", MessageDirection.INBOUND, "请发简历")
        b1 = _message("b1", MessageDirection.OUTBOUND, "好的，稍后")
        a2 = _message("a2", MessageDirection.INBOUND, "在吗")
        b2 = _message("b2", MessageDirection.OUTBOUND, "在")
        notice = _system_notice(self._NOTICE)

        history = self._run(
            up_views=[_view([notice, a1, b1, a2, b2], top=True)],
            down_views=[_view([a2, b2], tail=True)],
            fresh=_view([notice, a2, b2]),
            baseline=_view([a2, b2]),
        )

        self.assertTrue(history["reached_top"])
        self.assertEqual(
            [message.message_id for message in history["messages"]],
            ["a1", "b1", "a2", "b2"],
        )
        self.assertTrue(
            all(
                message.direction != MessageDirection.SYSTEM
                for message in history["messages"]
            )
        )

    def test_missing_system_notice_does_not_pause(self):
        """补读后系统提示行消失也不触发暂停，只用业务消息核对。"""

        a1 = _message("a1", MessageDirection.INBOUND, "问题")
        b1 = _message("b1", MessageDirection.OUTBOUND, "回答")
        notice = _system_notice(self._NOTICE)

        history = self._run(
            up_views=[_view([notice, a1, b1], top=True)],
            down_views=[_view([a1, b1], tail=True)],
            fresh=_view([a1, b1]),
            baseline=_view([notice, a1, b1]),
        )

        self.assertTrue(history["reached_top"])
        self.assertEqual(
            [message.message_id for message in history["messages"]],
            ["a1", "b1"],
        )

    def test_new_inbound_during_backfill_pauses(self):
        """补读期间最新业务消息变化时以 history_restore_unconfirmed 暂停。"""

        a1 = _message("a1", MessageDirection.INBOUND, "问题")
        b1 = _message("b1", MessageDirection.OUTBOUND, "回答")
        a2 = _message("a2", MessageDirection.INBOUND, "新消息")

        with self.assertRaises(records.RecordError) as caught:
            self._run(
                up_views=[_view([a1, b1], top=True)],
                down_views=[_view([a1, b1], tail=True)],
                fresh=_view([a1, b1, a2]),
                baseline=_view([a1, b1]),
            )

        self.assertEqual(caught.exception.reason, "history_restore_unconfirmed")

    def test_target_inbound_missing_after_backfill_pauses(self):
        """目标入站消失时暂停，即使最新业务消息未变。"""

        a1 = _message("a1", MessageDirection.INBOUND, "问题")
        b1 = _message("b1", MessageDirection.OUTBOUND, "回答")

        with self.assertRaises(records.RecordError) as caught:
            self._run(
                up_views=[_view([a1, b1], top=True)],
                down_views=[_view([a1, b1], tail=True)],
                fresh=_view([b1]),
                baseline=_view([a1, b1]),
                conversation_key="boss:id:conversation-1",
            )

        self.assertEqual(caught.exception.reason, "history_restore_unconfirmed")

    def test_downward_never_settles_until_budget_exhausted_pauses(self):
        """向下翻始终变化且无到底标记时，预算耗尽仍以 history_restore_unconfirmed 暂停。"""

        ctx = _FakeHistoryContext()
        a1 = _message("a1", MessageDirection.INBOUND, "问题")
        down_views = [
            _view([a1, _message(f"x{index}", MessageDirection.INBOUND, f"变化{index}")])
            for index in range(5)
        ]

        with self.assertRaises(records.RecordError) as caught:
            self._run(
                up_views=[_view([a1], top=True)],
                down_views=down_views,
                fresh=_view([a1]),
                baseline=_view([a1]),
                ctx=ctx,
                exhaust_after_down=2,
            )

        self.assertEqual(caught.exception.reason, "history_restore_unconfirmed")

    def test_read_failure_after_returning_pauses(self):
        """回到底部后读取最新视口失败时以 history_restore_unconfirmed 暂停。"""

        a1 = _message("a1", MessageDirection.INBOUND, "问题")
        read_error = BossActionError(
            reason="read_failed",
            page=None,
            trace_id=None,
            operation_id=None,
        )

        with self.assertRaises(records.RecordError) as caught:
            self._run(
                up_views=[_view([a1], top=True)],
                down_views=[_view([a1], tail=True)],
                fresh=read_error,
                baseline=_view([a1]),
            )

        self.assertEqual(caught.exception.reason, "history_restore_unconfirmed")

    def test_scroll_failure_after_backfill_pauses(self):
        """向下回位滚动失败时以 history_restore_unconfirmed 暂停。"""

        a1 = _message("a1", MessageDirection.INBOUND, "问题")
        scroll_error = BossActionError(
            reason="scroll_failed",
            page=None,
            trace_id=None,
            operation_id=None,
        )

        with self.assertRaises(records.RecordError) as caught:
            self._run(
                up_views=[_view([a1], top=True)],
                down_views=[scroll_error],
                fresh=_view([a1]),
                baseline=_view([a1]),
            )

        self.assertEqual(caught.exception.reason, "history_restore_unconfirmed")

    def test_budget_reserve_skips_backfill_without_scrolling(self):
        """剩余预算低于预留时跳过补读，完全不移动视口。"""

        a1 = _message("a1", MessageDirection.INBOUND, "问题")
        b1 = _message("b1", MessageDirection.OUTBOUND, "回答")

        history = self._run(
            up_views=[],
            down_views=[],
            fresh=_view([a1, b1]),
            baseline=_view([a1, b1]),
            ctx=_FakeHistoryContext(remaining=30.0),
        )

        self.assertTrue(history["skipped"])
        self.assertFalse(history["reached_top"])
        self.assertEqual(
            [message.message_id for message in history["messages"]],
            ["a1", "b1"],
        )

    def test_short_viewport_skips_backfill_without_scrolling(self):
        """短视口业务消息不超过阈值时不滚动，标记为短会话跳过。"""

        a1 = _message("a1", MessageDirection.INBOUND, "在吗")
        b1 = _message("b1", MessageDirection.OUTBOUND, "在")

        history = self._run(
            up_views=[],
            down_views=[],
            fresh=_view([a1, b1]),
            baseline=_view([a1, b1]),
            short_viewport_limit=8,
        )

        self.assertTrue(history["skipped"])
        self.assertEqual(history["skip_reason"], "history_skipped_short_viewport")
        self.assertFalse(history["reached_top"])
        self.assertFalse(history["partial"])
        self.assertEqual(
            [message.message_id for message in history["messages"]],
            ["a1", "b1"],
        )
        self.assertEqual(self.last_actions.up_calls, 0)
        self.assertEqual(self.last_actions.down_calls, 0)

        capture = unread_capture._capture_payload(
            SimpleNamespace(
                operation_id="op-monitor",
                now_local=lambda: "2026-12-10T00:00:00+08:00",
            ),
            ConversationRef(contact="合成联系人", company="合成公司"),
            None, "obs", "cap", 1, [a1, b1],
            tail=True, history_start=False, missing=set(), refs=[],
            result="performed", reason=None, segment=[], keys={}, complete=False,
            history=None, history_meta=history,
        )
        self.assertTrue(capture["history_skipped_short_viewport"])
        self.assertFalse(capture["history_budget_skipped"])

    def test_first_up_scroll_unchanged_stops_after_one(self):
        """首次向上滚动即无变化时立即判定在顶部，只滚动一次。"""

        base = _business_fillers(9)

        history = self._run(
            up_views=[_view(list(base))],
            down_views=[_view(list(base), tail=True)],
            fresh=_view(list(base)),
            baseline=_view(list(base)),
            short_viewport_limit=8,
        )

        self.assertEqual(self.last_actions.up_calls, 1)
        self.assertEqual(self.last_actions.down_calls, 1)
        self.assertFalse(history["partial"])

    def test_up_scroll_change_then_unchanged_stops_after_two(self):
        """首滚有变化、次滚无变化时即停止，共滚动两次。"""

        base = _business_fillers(9)
        changed = _view(_business_fillers(1, prefix="old") + list(base))

        history = self._run(
            up_views=[changed, changed],
            down_views=[_view(list(base), tail=True)],
            fresh=_view(list(base)),
            baseline=_view(list(base)),
            short_viewport_limit=8,
        )

        self.assertEqual(self.last_actions.up_calls, 2)
        self.assertFalse(history["partial"])

    def test_backfill_hits_scroll_cap_marks_partial_and_restores(self):
        """持续变化触碰滚动次数上限时停止并标记 partial，仍完成回底核对。"""

        base = _business_fillers(9)
        up_views = [
            _view(_business_fillers(1, prefix=f"old{index}") + list(base))
            for index in range(8)
        ]

        history = self._run(
            up_views=up_views,
            down_views=[_view(list(base), tail=True)],
            fresh=_view(list(base)),
            baseline=_view(list(base)),
            short_viewport_limit=8,
        )

        self.assertEqual(self.last_actions.up_calls, 6)
        self.assertTrue(history["partial"])
        self.assertFalse(history["reached_top"])
        self.assertEqual(self.last_actions.down_calls, 1)


class ConversationKeyTests(unittest.TestCase):
    """覆盖无稳定 ID 时的会话键派生与二次采集证据幂等。"""

    def _ctx(self) -> RunContext:
        """建立内存业务库与 unread_hr operation 记录，返回运行上下文。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-unread-key",
                platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-10T00:00:00+08:00",
            ))
        return RunContext(connection=connection, operation_id="op-unread-key", max_seconds=60)

    def test_checkpoint_and_visual_review_use_business_subject_keys(self) -> None:
        """断点随身份信息更新主体键，视觉审核以首帧证据引用关联。"""

        ctx = self._ctx()
        checkpoint_id = records.save_unread_checkpoint(ctx, {"stage": "start"})
        row = ctx.connection.execute(
            "SELECT subject_type, subject_key FROM workflow_decisions WHERE id = ?",
            (checkpoint_id,),
        ).fetchone()
        self.assertEqual(tuple(row), ("operation", ctx.operation_id))

        observation_key = "boss:observation:synthetic"
        self.assertEqual(records.save_unread_checkpoint(
            ctx, {"stage": "scan", "observation_key": observation_key},
        ), checkpoint_id)
        conversation_key = "boss:contact:synthetic"
        self.assertEqual(records.save_unread_checkpoint(
            ctx, {"stage": "capture", "observation_key": observation_key,
                  "conversation_key": conversation_key},
        ), checkpoint_id)
        row = ctx.connection.execute(
            "SELECT subject_type, subject_key FROM workflow_decisions WHERE id = ?",
            (checkpoint_id,),
        ).fetchone()
        self.assertEqual(tuple(row), ("conversation", conversation_key))
        records.resolve_unread_checkpoint(ctx)
        self.assertEqual(ctx.connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?", (checkpoint_id,),
        ).fetchone()[0], "resolved")

        review_id = records.save_visual_review(ctx, "logical-review-ref", {
            "route": "proceed", "frames": [["frame-id", "evidence/frame-1.png"]],
        })
        row = ctx.connection.execute(
            "SELECT subject_type, subject_key FROM workflow_decisions WHERE id = ?",
            (review_id,),
        ).fetchone()
        self.assertEqual(tuple(row), ("capture", "evidence/frame-1.png"))
        self.assertEqual(records.visual_review_records(ctx.connection, ctx.operation_id)[0]["capture_ref"],
                         "logical-review-ref")

    def _conversation_count(self, ctx: RunContext) -> int:
        """统计已登记的 BOSS 会话行数。"""

        return int(ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_conversations WHERE platform = 'boss'"
        ).fetchone()[0])

    def _message_count(self, ctx: RunContext) -> int:
        """统计已写入的 HR 消息行数。"""

        return int(ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_messages"
        ).fetchone()[0])

    def test_company_contact_observation_reuses_single_key(self):
        """同公司+联系人的重复观察得到同一个相对稳定键，且只建一行会话。"""

        ctx = self._ctx()
        first = records.register_boss_hr(
            ctx, ConversationRef(contact="  张 三  ", company="示例 公司", job="后端"),
        )
        second = records.register_boss_hr(
            ctx, ConversationRef(contact="张 三", company="示例 公司", job="不同职位"),
        )

        self.assertTrue(first.startswith("boss:contact:"))
        self.assertEqual(first, second)
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_legacy_observed_key_is_reused_by_company_contact(self):
        """旧版随机 observed 键已存在时按公司+联系人复用，不再新建第二条会话。"""

        ctx = self._ctx()
        with transaction(ctx.connection):
            insert_model(ctx.connection, HRConversation(
                conversation_key="boss:observed:legacy",
                platform="boss",
                contact_name="周八",
                company="示例 公司",
                position="旧职位",
                created_at="2026-12-01T00:00:00+08:00",
                updated_at="2026-12-01T00:00:00+08:00",
            ))
        key = records.register_boss_hr(
            ctx, ConversationRef(contact="周八", company="示例 公司", job="新职位"),
        )

        self.assertEqual(key, "boss:observed:legacy")
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_new_job_start_and_verified_greeting_do_not_save_hr_messages(self):
        """新职位开聊只登记会话，核验招呼仍完成审计但不写 HR 消息。"""

        ctx = self._ctx()
        with transaction(ctx.connection):
            job_id = insert_model(ctx.connection, Job(
                dedupe_key="boss:identity:test-start",
                platform="boss",
                title="后端",
                company="示例 公司",
            ))
        start = SimpleNamespace(
            ref=ConversationRef(contact="吴九", company="示例 公司", job="后端"),
            mode="new_job_contact",
            initial_messages=[
                SimpleNamespace(
                    message_id=None,
                    direction=MessageDirection.INBOUND,
                    type=MessageType.TEXT,
                    content="您好",
                    order=0,
                ),
            ],
        )

        records.save_conversation_start(ctx, job_id, start)

        conversation = ctx.connection.execute(
            "SELECT conversation_key, job_id, company, position FROM hr_conversations"
        ).fetchone()
        self.assertIsNotNone(conversation)
        conversation_key = conversation["conversation_key"]
        self.assertEqual(conversation["job_id"], job_id)
        self.assertEqual(conversation["company"], "示例 公司")
        self.assertEqual(conversation["position"], "后端")
        self.assertEqual(self._message_count(ctx), 0)

        send_decision_id = insert_model(ctx.connection, WorkflowDecisionRecord(
            operation_id=ctx.operation_id,
            workflow_id=records.WORKFLOW_ID,
            decision_type="send_text",
            subject_type="job",
            subject_key=str(job_id),
            decision_value="synthetic greeting",
            authorized=True,
            action_result="pending",
        ))
        records.save_sent_greeting(
            ctx, job_id, conversation_key, "合成招呼", int(send_decision_id),
        )

        self.assertEqual(self._message_count(ctx), 0)
        send_decision = ctx.connection.execute(
            "SELECT action_taken, action_result FROM workflow_decisions WHERE id = ?",
            (send_decision_id,),
        ).fetchone()
        self.assertEqual((send_decision["action_taken"], send_decision["action_result"]), (1, "performed"))
        job = ctx.connection.execute(
            "SELECT continue_clicked_at, communication_note FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        self.assertIsNotNone(job["continue_clicked_at"])
        self.assertEqual(job["communication_note"], "conversation_and_greeting_verified")
        completed = ctx.connection.execute(
            """SELECT action_taken, action_result FROM workflow_decisions
               WHERE operation_id = ? AND decision_type = 'job_completed' AND subject_key = ?""",
            (ctx.operation_id, str(job_id)),
        ).fetchone()
        self.assertEqual((completed["action_taken"], completed["action_result"]), (1, "performed"))

    def test_missing_company_observations_reuse_job_key_then_preview_fallback(self):
        """缺公司有职位时按联系人+职位复用（预览变化不分裂），无职位时才按预览哈希区分。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="李四", company=None, message_id=sha256("合成预览".encode()).hexdigest())
        first = records.register_boss_hr(ctx, ref)
        second = records.register_boss_hr(ctx, ref)

        self.assertTrue(first.startswith("boss:message:"))
        self.assertTrue(second.startswith("boss:message:"))
        self.assertEqual(first, second)
        self.assertEqual(self._conversation_count(ctx), 1)
        changed = records.register_boss_hr(ctx, ConversationRef(
            contact="李四", message_id=sha256("新的预览".encode()).hexdigest()))
        other = records.register_boss_hr(ctx, ConversationRef(
            contact="另一联系人", message_id=ref.message_id))
        self.assertNotEqual(first, changed)
        self.assertNotEqual(first, other)
        self.assertEqual(self._conversation_count(ctx), 3)

        job_first = records.register_boss_hr(ctx, ConversationRef(
            contact="李四", job="后端工程师",
            message_id=sha256("合成预览".encode()).hexdigest()))
        job_second = records.register_boss_hr(ctx, ConversationRef(
            contact="李四", job="后端工程师",
            message_id=sha256("对方的新消息".encode()).hexdigest()))
        job_other = records.register_boss_hr(ctx, ConversationRef(
            contact="李四", job="前端工程师",
            message_id=sha256("合成预览".encode()).hexdigest()))
        self.assertTrue(job_first.startswith("boss:jobcontact:"))
        self.assertEqual(job_first, job_second)
        self.assertNotEqual(job_first, job_other)
        self.assertNotEqual(job_first, first)
        self.assertEqual(self._conversation_count(ctx), 5)

        with transaction(ctx.connection):
            insert_model(ctx.connection, HRConversation(
                conversation_key="boss:observed:legacy-job",
                platform="boss",
                contact_name="钱七",
                company=None,
                position="运营专员",
                created_at="2026-12-01T00:00:00+08:00",
                updated_at="2026-12-01T00:00:00+08:00",
            ))
        legacy = records.register_boss_hr(ctx, ConversationRef(
            contact="钱七", job="运营专员",
            message_id=sha256("运营预览".encode()).hexdigest()))
        self.assertEqual(legacy, "boss:observed:legacy-job")
        self.assertEqual(self._conversation_count(ctx), 6)

    def test_saved_key_with_missing_company_is_reused_without_new_row(self):
        """缺公司但传入已保存键时复用该会话，不新增会话行。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="王五", company=None, message_id=sha256("合成预览".encode()).hexdigest())
        saved = records.register_boss_hr(ctx, ref)
        reused = records.register_boss_hr(ctx, ref, conversation_key=saved)

        self.assertEqual(reused, saved)
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_unknown_saved_key_with_missing_company_uses_preview_hash(self):
        """传入的键不存在时仍按联系人与预览哈希生成可复用键。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="赵六", company=None, message_id=sha256("合成预览".encode()).hexdigest())
        key = records.register_boss_hr(
            ctx, ref, conversation_key="boss:observed:missing",
        )

        self.assertNotEqual(key, "boss:observed:missing")
        self.assertTrue(key.startswith("boss:message:"))
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_saved_key_recapture_reuses_inbound_evidence(self):
        """重采集保留入站身份，并按视口顺序幂等保存人工出站及对齐已核验出站。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="孙七", company=None, message_id=sha256("合成预览".encode()).hexdigest())
        saved = records.register_boss_hr(ctx, ref)
        message_key = "boss:unread:synthetic-evidence"
        first_id = records.save_hr_evidence(ctx, saved, message_key, "请问岗位还在招吗")

        recaptured = records.register_boss_hr(ctx, ref, conversation_key=saved)
        second_id = records.save_hr_evidence(
            ctx, recaptured, message_key, "请问岗位还在招吗",
        )

        self.assertEqual(recaptured, saved)
        self.assertEqual(second_id, first_id)
        self.assertEqual(self._conversation_count(ctx), 1)
        self.assertEqual(self._message_count(ctx), 1)

        scenarios = [
            (0, 1, MessageType.TEXT, True),
            (1, 1, MessageType.TEXT, True),
            (1, 2, MessageType.TEXT, False),
            (1, 2, MessageType.TEXT, True),
            (0, 2, MessageType.TEXT, False),
            *[(0, 1, kind, False) for kind in (
                MessageType.CARD, MessageType.IMAGE, MessageType.VOICE, MessageType.UNKNOWN,
            )],
        ]
        for verified_count, visible_count, kind, has_id in scenarios:
            with self.subTest(verified=verified_count, visible=visible_count,
                              kind=kind.value, has_id=has_id):
                capture_ctx = self._ctx()
                capture_ref = ConversationRef(contact="合成联系人", company="合成公司")
                conversation_key = records.register_boss_hr(capture_ctx, capture_ref)
                inbound = _message("incoming", MessageDirection.INBOUND, "合成问题")
                outgoing = [
                    replace(_message(f"out-{index}" if has_id else None,
                                     MessageDirection.OUTBOUND, "合成人工回复"), type=kind)
                    for index in range(visible_count)
                ]
                messages = [inbound, _system_notice("合成系统提示"), *outgoing,
                            _message(None, MessageDirection.UNKNOWN, "未知方向"),
                            _message(None, MessageDirection.OUTBOUND, ""),
                            _message(None, MessageDirection.OUTBOUND, None),
                            _message(None, MessageDirection.INBOUND, "")]
                history = [_message("old-in", MessageDirection.INBOUND, "旧问题"),
                           _message("old-out", MessageDirection.OUTBOUND, "旧回答")]
                if verified_count:
                    with transaction(capture_ctx.connection):
                        insert_model(capture_ctx.connection, HRMessage(
                            message_key="boss:unread:outbound:synthetic-verified",
                            conversation_key=conversation_key, platform="boss",
                            direction="outbound", message_type=kind.value,
                            content="合成人工回复", classification="new_outbound_verified",
                            observed_at="2026-12-01T00:00:00+08:00",
                        ))
                decision_id, observation_key, _ = records.save_unread_observation(
                    capture_ctx, {"ref": {}}, observation_key="boss:observation:synthetic",
                )
                prepared = unread_capture.prepare_capture({
                    "ctx": capture_ctx, "ref": capture_ref,
                    "conversation_key": conversation_key,
                    "observation_key": observation_key,
                    "capture_key": unread_capture._capture_key(observation_key),
                    "decision_id": decision_id,
                    "view": _view(messages, top=True, tail=True),
                    "history": {"messages": history, "reached_top": True},
                })
                capture, entries = prepared["capture"], prepared["entries"]
                _, _, segment, identities = unread_capture._analyze_snapshot(
                    messages, history_start=True, conversation_key=conversation_key,
                )
                expected_keys = [unread_capture._message_key(conversation_key, identity)
                                 for identity in identities]
                self.assertEqual(segment, [0])
                self.assertEqual(capture["inbound_keys"], expected_keys)
                self.assertEqual(capture["target_message_key"], expected_keys[-1])
                self.assertEqual([entry["direction"] for entry in entries],
                                 ["inbound"] + ["outbound"] * visible_count)
                self.assertEqual(capture["history_message_count"], 2)
                self.assertEqual(self._message_count(capture_ctx), verified_count)

                with patch.object(RunContext, "now_local", return_value="2026-12-12T12:00:00+08:00"):
                    unread_capture.commit_capture(capture_ctx, decision_id, capture, entries)
                rows = capture_ctx.connection.execute(
                    "SELECT * FROM hr_messages ORDER BY observed_at, id"
                ).fetchall()
                self.assertEqual(len(rows), 1 + visible_count)
                new_rows = [row for row in rows if row["classification"] != "new_outbound_verified"]
                self.assertEqual([row["direction"] for row in new_rows],
                                 ["inbound"] + ["outbound"] * (visible_count - verified_count))
                self.assertEqual({row["observed_at"] for row in new_rows},
                                 {"2026-12-12T12:00:00+08:00"})
                self.assertEqual((new_rows[0]["message_type"], new_rows[0]["classification"],
                                  new_rows[0]["reason_code"]),
                                 ("text", "unread_hr_evidence_v1", "unread_inbound_message_evidence"))
                for row in new_rows[1:]:
                    self.assertEqual((row["platform"], row["message_type"], row["content"],
                                      row["classification"], row["reason_code"]),
                                     ("boss", kind.value, "合成人工回复", "unread_capture_outbound_v1",
                                      "unread_visible_outbound_message"))
                self.assertEqual(capture["evidence_saved_count"], 1)
                if visible_count > verified_count:
                    self.assertTrue(records.conversation_last_message_answered(
                        capture_ctx.connection, conversation_key,
                    ))
                    inbox = get_inbox_item(capture_ctx.connection, conversation_key)
                    self.assertEqual(inbox["context"][-1]["direction"], "outbound")
                    self.assertEqual(inbox["context"][-1]["content"], "合成人工回复")

                with patch.object(RunContext, "now_local", return_value="2026-12-13T12:00:00+08:00"):
                    unread_capture.commit_capture(capture_ctx, decision_id, capture, entries)
                replay_rows = capture_ctx.connection.execute(
                    "SELECT * FROM hr_messages ORDER BY observed_at, id"
                ).fetchall()
                self.assertEqual([tuple(row) for row in replay_rows], [tuple(row) for row in rows])
                self.assertEqual(capture["evidence_saved_count"], 0)
                unread_capture.commit_capture(capture_ctx, decision_id, capture, entries, finalize=True)
                result = capture_ctx.connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?", (decision_id,),
                ).fetchone()[0]
                self.assertEqual(result, "performed")

                # 已存采集键的正文变化仍须报冲突，不能被同文次数对齐吞掉。
                conflicting = [dict(entry) for entry in entries]
                conflicting[-1 if visible_count > verified_count else 0]["content"] = "变化后的正文"
                with self.assertRaises(records.RecordError) as caught:
                    unread_capture.commit_capture(capture_ctx, decision_id, capture, conflicting)
                self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")
                self.assertEqual(self._message_count(capture_ctx), len(rows))

    def test_verified_outbound_comparison_uses_only_live_message_fields(self):
        """已删列不阻断同键已核验出站比较，其他字段冲突仍可识别。"""

        ctx = self._ctx()
        conversation_key = records.register_boss_hr(
            ctx, ConversationRef(contact="合成联系人", company="合成公司"),
        )
        message = HRMessage(
            message_key="boss:unread:outbound:synthetic-verified",
            conversation_key=conversation_key, platform="boss",
            direction="outbound", message_type="text", content="合成回复",
            classification="new_outbound_verified",
            reason_code="verified_reply_send", observed_at="2026-12-12T12:00:00+08:00",
        )
        with transaction(ctx.connection):
            insert_model(ctx.connection, message)
        stored = ctx.connection.execute(
            "SELECT * FROM hr_messages WHERE message_key = ?", (message.message_key,),
        ).fetchone()

        self.assertTrue(records._same_verified_outbound(stored, message))
        self.assertFalse(records._same_verified_outbound(stored, replace(message, content="别的回复")))

    def test_old_visible_outbound_does_not_suppress_new_same_text_capture(self):
        """视口外旧采集出站不再吞掉当前视口出现的新同文出站。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="合成联系人", company="合成公司")
        conversation_key = records.register_boss_hr(ctx, ref)
        with transaction(ctx.connection):
            insert_model(ctx.connection, HRMessage(
                message_key="boss:unread:outbound:synthetic-old",
                conversation_key=conversation_key, platform="boss",
                direction="outbound", message_type="text", content="合成相同回复",
                classification="unread_capture_outbound_v1",
                reason_code="unread_visible_outbound_message",
                observed_at="2026-12-01T00:00:00+08:00",
            ))
        decision_id, observation_key, _ = records.save_unread_observation(
            ctx, {"ref": {}}, observation_key="boss:observation:synthetic-new-outbound",
        )
        messages = [
            _message("synthetic-in", MessageDirection.INBOUND, "合成问题"),
            _message("synthetic-new-out", MessageDirection.OUTBOUND, "合成相同回复"),
        ]
        prepared = unread_capture.prepare_capture({
            "ctx": ctx, "ref": ref, "conversation_key": conversation_key,
            "observation_key": observation_key,
            "capture_key": unread_capture._capture_key(observation_key),
            "decision_id": decision_id,
            "view": _view(messages, top=True, tail=True),
            "history": {"messages": [], "reached_top": True},
        })
        capture, entries = prepared["capture"], prepared["entries"]

        unread_capture.commit_capture(ctx, decision_id, capture, entries)
        outbound = ctx.connection.execute(
            """SELECT message_key, classification FROM hr_messages
               WHERE conversation_key = ? AND direction = 'outbound'
               ORDER BY id""", (conversation_key,),
        ).fetchall()
        self.assertEqual(len(outbound), 2)
        self.assertEqual(outbound[-1]["message_key"], entries[-1]["message_key"])
        self.assertEqual(outbound[-1]["classification"], "unread_capture_outbound_v1")

        unread_capture.commit_capture(ctx, decision_id, capture, entries)
        self.assertEqual(ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE conversation_key = ? AND direction = 'outbound'",
            (conversation_key,),
        ).fetchone()[0], 2)

    def test_unknown_action_followup_is_idempotent_by_action_type(self):
        """同一入站的同类 unknown 动作重复登记复用单条 Inbox 待办。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="合成联系人", company="合成公司")
        conversation_key = records.register_boss_hr(ctx, ref)
        message_key = "boss:unread:unknown-followup-test"
        records.save_hr_evidence(ctx, conversation_key, message_key, "合成入站问题")
        first_id, first_created = records.save_unknown_action_followup(
            ctx, conversation_key=conversation_key, message_key=message_key,
            action_type="unread_resume", reason_code="unknown_action",
            evidence_ref="synthetic-op/001-after",
        )
        second_id, second_created = records.save_unknown_action_followup(
            ctx, conversation_key=conversation_key, message_key=message_key,
            action_type="unread_resume", reason_code="unknown_action",
            evidence_ref="synthetic-op/001-after",
        )

        self.assertTrue(first_created)
        self.assertFalse(second_created)
        self.assertEqual(first_id, second_id)

    def test_conflicting_evidence_identity_still_raises(self):
        """内容或会话键不一致时仍抛 hr_evidence_message_key_conflict，不静默合并。"""

        ctx = self._ctx()
        message_key = "boss:unread:synthetic-conflict"
        first = records.register_boss_hr(
            ctx, ConversationRef(contact="周八", company="示例公司"),
        )
        second = records.register_boss_hr(
            ctx, ConversationRef(contact="周八", company="另一公司"),
        )
        records.save_hr_evidence(ctx, first, message_key, "原始内容")

        with self.subTest(field="content"):
            with self.assertRaises(records.RecordError) as caught:
                records.save_hr_evidence(ctx, first, message_key, "不同内容")
            self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")

        with self.subTest(field="conversation_key"):
            with self.assertRaises(records.RecordError) as caught:
                records.save_hr_evidence(ctx, second, message_key, "原始内容")
            self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")


class CheckpointPruneTests(unittest.TestCase):
    """已关闭 operation 的检查点线程回收，开放线程必须保留。"""

    def test_closed_threads_are_pruned_and_open_threads_kept(self):
        """预演只统计，apply 后只删除终态线程，重复执行幂等。"""

        with tempfile.TemporaryDirectory() as tmp:
            business = Path(tmp) / "business.sqlite3"
            connection = open_db(business)
            with transaction(connection):
                insert_model(connection, OperationRecord(
                    operation_id="op-closed", platform="boss", workflow_id="unread_hr",
                    started_at="2026-12-11T10:00:00+08:00",
                    ended_at="2026-12-11T11:00:00+08:00", final_status="completed",
                ))
                insert_model(connection, OperationRecord(
                    operation_id="op-open", platform="boss", workflow_id="unread_hr",
                    started_at="2026-12-11T12:00:00+08:00",
                ))
            connection.close()
            checkpoint_db = graph_runtime.checkpoint_path(business)
            saver = sqlite3.connect(checkpoint_db)
            saver.execute(
                "CREATE TABLE checkpoints (thread_id TEXT, checkpoint_ns TEXT,"
                " checkpoint_id TEXT, parent_checkpoint_id TEXT, type TEXT,"
                " checkpoint BLOB, metadata BLOB)"
            )
            saver.execute(
                "CREATE TABLE writes (thread_id TEXT, checkpoint_ns TEXT,"
                " checkpoint_id TEXT, task_id TEXT, idx INTEGER, channel TEXT,"
                " type TEXT, value BLOB)"
            )
            saver.executemany(
                "INSERT INTO checkpoints (thread_id) VALUES (?)",
                [("op-closed",), ("op-open",)],
            )
            saver.executemany(
                "INSERT INTO writes (thread_id) VALUES (?)",
                [("op-closed",), ("op-open",)],
            )
            saver.commit()
            saver.close()

            with patch.object(
                graph_runtime, "now_local",
                return_value=datetime.fromisoformat("2026-12-18T11:00:00+08:00"),
            ):
                preview = graph_runtime.prune_closed_threads(business)
            self.assertEqual(preview["threads"], 1)
            self.assertEqual(preview["checkpoints_matched"], 1)
            self.assertEqual(preview["checkpoints_removed"], 0)
            with patch.object(
                graph_runtime, "now_local",
                return_value=datetime.fromisoformat("2026-12-18T11:00:00+08:00"),
            ):
                self.assertEqual(
                    graph_runtime.closed_operation_threads(business, keep_days=7), []
                )

            with patch.object(
                graph_runtime, "now_local",
                return_value=datetime.fromisoformat("2026-12-18T11:00:00+08:00"),
            ):
                applied = graph_runtime.prune_closed_threads(business, apply=True)
            self.assertEqual(applied["checkpoints_removed"], 1)
            saver = sqlite3.connect(checkpoint_db)
            remaining = [row[0] for row in saver.execute(
                "SELECT thread_id FROM checkpoints ORDER BY thread_id"
            )]
            writes = [row[0] for row in saver.execute(
                "SELECT thread_id FROM writes ORDER BY thread_id"
            )]
            saver.close()
            self.assertEqual(remaining, ["op-open"])
            self.assertEqual(writes, ["op-open"])
            with patch.object(
                graph_runtime, "now_local",
                return_value=datetime.fromisoformat("2026-12-18T11:00:00+08:00"),
            ):
                self.assertEqual(
                    graph_runtime.prune_closed_threads(business, apply=True)["checkpoints_removed"],
                    0,
                )

    def test_keep_days_cutoff_timezone_boundaries(self):
        """只回收 cutoff 前的记录；相等/之后保留，旧无时区值按本地时区解释。"""

        with tempfile.TemporaryDirectory() as tmp:
            business = Path(tmp) / "business.sqlite3"
            connection = open_db(business)
            with transaction(connection):
                for operation_id, ended_at in (
                    ("before", "2026-12-11T10:59:59+08:00"),
                    ("equal", "2026-12-11T11:00:00+08:00"),
                    ("after", "2026-12-11T11:00:01+08:00"),
                    ("naive-before", "2026-12-11T10:59:59"),
                ):
                    insert_model(connection, OperationRecord(
                        operation_id=operation_id, platform="boss", workflow_id="unread_hr",
                        started_at=ended_at, ended_at=ended_at, final_status="completed",
                    ))
            connection.close()
            with patch.object(
                graph_runtime, "now_local",
                return_value=datetime.fromisoformat("2026-12-18T11:00:00+08:00"),
            ):
                self.assertEqual(
                    graph_runtime.closed_operation_threads(business, keep_days=7),
                    ["before", "naive-before"],
                )


class SalaryDecisionTests(unittest.TestCase):
    """覆盖薪资话题的三类情形、数字披露边界和低于底线婉拒。"""

    DISCLOSURE = DEFAULT_DISCLOSURE_TEXT
    DEFERRAL_REPLY = "目前还在了解阶段，薪资等进入正式流程后再沟通"

    def _profile(self, floor: int | None = None) -> Profile:
        """构造不含个人事实、可带可选本机薪资底线的合成画像。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure=self.DISCLOSURE,
                first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            salary_floor_k=floor,
            facts=[],
        )

    def _settings(self) -> Settings:
        """构造带合成模型配置的设置。"""

        return Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )

    def _view(self, *rows: tuple[str, MessageDirection, str]) -> ConversationView:
        """把合成消息按给定顺序包装成会话视口。"""

        messages = tuple(
            Message(
                message_id=key,
                direction=direction,
                type=MessageType.TEXT,
                content=text,
                order=index,
            )
            for index, (key, direction, text) in enumerate(rows)
        )
        return ConversationView(
            ref=None,
            messages=messages,
            read_scope="current_viewport_plus_history",
            latest_tail_visible=True,
        )

    def _model_output(
        self,
        target_key: str,
        target_text: str,
        *,
        reply: str,
        sub_intents: tuple[str, ...] = ("salary",),
        mode: str = "draft",
        intent: str = "interested",
    ) -> dict:
        """构造符合 v2 合同的合成模型输出。"""

        return {
            "intent": intent,
            "response_mode": mode,
            "sub_intents": list(sub_intents),
            "evidence": [{"message_key": target_key, "quote": target_text}],
            "reply_text": reply,
            "human_reason": "",
            "human_reason_codes": [],
            "used_fact_keys": [],
            "missing_fact_keys": [],
        }

    def _decide(
        self, view: ConversationView, output: dict, floor: int | None = None,
        disclosure_status: str = "disclosed",
    ):
        """以合成传输驱动一次 HR 决策，本机底线由画像提供。"""

        def transport(_url, _headers, _body, _timeout):
            """返回固定模型输出的 JSON 封套。"""

            content = json.dumps(output, ensure_ascii=False)
            envelope = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            return 200, envelope

        return decide_hr_intent(
            view,
            self._profile(floor),
            self._settings(),
            disclosure_status=disclosure_status,
            transport=transport,
        )

    def test_decision_material_truncation_keeps_target_and_origin(self):
        """长材料按头尾上限裁剪并保留当前目标入站与来源标记。"""

        from workflows.boss.hr_decision import _build_messages

        rows = [(f"in-{index}", MessageDirection.INBOUND, "x" * 250) for index in range(34)]
        rows[-1] = ("target", MessageDirection.INBOUND, "目标问题")
        view = self._view(*rows)
        messages, _, inbound, target = _build_messages(view, {"in-0": "hr"})
        self.assertLessEqual(len(messages), 30)
        self.assertLessEqual(sum(len(row.text or "") for row in messages), 6_000)
        self.assertEqual(target, "target")
        self.assertIn(target, inbound)
        self.assertEqual(messages[0].origin, "hr")

    def test_material_merge_uses_database_keys_and_deduplicates_snapshot_rows(self):
        """合并保留目标、生产形状出站来源及同时间戳存量顺序。"""

        from workflows.boss.unread_messages import _capture_view
        from workflows.boss.hr_decision import _build_messages

        capture = {"messages": [
            {"key": "target-key", "direction": "inbound", "type": "text", "content": "当前问题"},
            {"key": "verified-key", "direction": "outbound", "type": "text", "content": "已核验回复"},
        ], "history_messages": [], "scope": "current_viewport"}
        stored = [
            {"message_key": "old-in", "direction": "inbound", "message_type": "text", "content": "旧问题", "observed_at": "2026-01-01", "classification": "unread_hr_evidence_v1"},
            {"message_key": "old-out", "direction": "outbound", "message_type": "text", "content": "人工回复", "observed_at": "2026-01-01", "classification": "unread_capture_outbound_v1"},
            {"message_key": "boss:unread:outbound:deadbeef", "direction": "outbound", "message_type": "text", "content": "已核验回复", "observed_at": "2026-01-03", "classification": "new_outbound_verified"},
            # 同一目标消息早期曾按 card 入库；类型变化导致签名不匹配，但键必须去重。
            {"message_key": "target-key", "direction": "inbound", "message_type": "card", "content": "当前问题", "observed_at": "2026-01-04", "classification": "unread_hr_evidence_v1"},
        ]
        material = {"messages": stored, "job_context": None, "snapshots": [{"id": 21,
            "history_messages": [
                {"direction": "inbound", "type": "text", "content": "旧问题"},
                {"direction": "inbound", "type": "text", "content": "快照独有"},
            ], "messages": []}]}
        for outbound_identity, resolved_key in (
            ({"key": "verified-key"}, "verified-key"),
            ({"id": "platform-out-1"}, "platform-out-1"),
            ({"id": None}, "context:1"),
        ):
            with self.subTest(outbound_identity=outbound_identity):
                capture["messages"][1] = {
                    **outbound_identity, "direction": "outbound", "type": "text", "content": "已核验回复",
                }
                view, origins = _capture_view(capture, ConversationRef(contact="synthetic"), material)
                messages, _, _, target = _build_messages(view, origins)
                self.assertEqual(target, "target-key")
                self.assertEqual(sum(row.key == "target-key" for row in messages), 1)
                self.assertEqual(sum(row.text == "已核验回复" for row in messages), 1)
                self.assertEqual(next(row.origin for row in messages if row.key == resolved_key), "verified_outbound")
                self.assertEqual(next(row.origin for row in messages if row.key == "old-out"), "visible_outbound")
                self.assertEqual(sum(row.text == "快照独有" for row in messages), 1)
                self.assertEqual(sum(row.text == "旧问题" for row in messages), 1)
                self.assertEqual([row.message_id for row in view.messages
                                  if row.message_id in {"old-in", "old-out"}], ["old-in", "old-out"])

    def test_request_keeps_job_context_separate_and_marks_truncation(self):
        """职位资料单独序列化，截断原因进入请求且旧无职位字段可省略。"""

        target = "目标问题"
        rows = [(f"in-{index}", MessageDirection.INBOUND, "x" * 220) for index in range(32)]
        rows[-1] = ("target", MessageDirection.INBOUND, target)
        view = self._view(*rows)
        output = self._model_output("target", target, reply="", sub_intents=(), mode="none")
        captured = {}

        def transport(_url, _headers, body, _timeout):
            captured["body"] = json.loads(body)
            return 200, json.dumps({"choices": [{"message": {"content": json.dumps(output)}}]}).encode()

        result = decide_hr_intent(view, self._profile(), self._settings(),
            disclosure_status="disclosed", transport=transport,
            job_context={"title": "合成岗位", "company": "合成公司", "description": "职位描述"})
        self.assertTrue(result.valid)
        user_text = captured["body"]["messages"][1]["content"]
        self.assertIn('"material_truncated"', user_text)
        self.assertIn('"job_context":{"title":"合成岗位","company":"合成公司","description":"职位描述"}', user_text)
        self.assertNotIn('"job_description":"职位描述"', user_text)
        self.assertNotIn('"job_context":null', user_text)

    def test_unknown_disclosure_is_treated_as_not_disclosed(self):
        """披露未知时仍生成草稿，并在末尾附加披露且不引入数字。"""

        target = "你对这个岗位还有什么想了解的吗？"
        output = self._model_output(
            "hr-1", target, reply="我想进一步了解岗位职责。",
            sub_intents=(), mode="draft", intent="interested",
        )
        result = self._decide(
            self._view(("hr-1", MessageDirection.INBOUND, target)), output,
            disclosure_status="unknown",
        )

        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.response_mode, "draft")
        self.assertEqual(result.decision.human_reason_codes, ())
        self.assertTrue(result.decision.reply_text.endswith(self.DISCLOSURE))
        self.assertIn("独立开发", result.decision.reply_text)
        self.assertIn("非 BOSS 直聘官方功能", result.decision.reply_text)
        self.assertEqual(
            result.decision.reply_text.count("https://github.com/bin448482/job-agent"), 1,
        )
        self.assertIsNone(re.search(
            r"\d", result.decision.reply_text.replace(self.DISCLOSURE, ""),
        ))

    def test_reported_range_without_question_stays_draft(self):
        """HR 只转述岗位区间时不转人工，草稿不含任何数字。"""

        target = "岗位薪资8-12K，欢迎您了解"
        output = self._model_output(
            "hr-1", target, reply="好的，我很感兴趣，期待进一步沟通",
        )
        result = self._decide(self._view(("hr-1", MessageDirection.INBOUND, target)), output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "draft")
        self.assertNotIn("salary_requires_human", decision.human_reason_codes)
        self.assertEqual(decision.reply_text, "好的，我很感兴趣，期待进一步沟通")
        self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_reported_range_with_empty_model_uses_fixed_ack(self):
        """区间转述而模型给 none 或 human_review 时输出固定承接草稿。"""

        target = "我们这边岗位薪资是12-18K，你可以先了解一下。"
        for mode in ("none", "human_review"):
            with self.subTest(mode=mode):
                output = self._model_output(
                    "hr-1", target, reply="",
                    mode=mode, intent="needs_human" if mode == "human_review" else "interested",
                )
                if mode == "human_review":
                    output["human_reason_codes"] = ["other_review_required"]
                result = self._decide(
                    self._view(("hr-1", MessageDirection.INBOUND, target)), output,
                )

                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.intent, "interested")
                self.assertEqual(decision.response_mode, "draft")
                self.assertEqual(decision.reply_text, _SALARY_ACK_REPLY)
                self.assertEqual(decision.human_reason_codes, ())
                self.assertEqual(decision.missing_fact_keys, ())
                self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_fixed_salary_replies_have_no_digits(self):
        """两个程序侧固定话术均不含任何数字。"""

        for text in (_SALARY_DEFER_REPLY, _SALARY_ACK_REPLY, _BELOW_FLOOR_REFUSAL):
            with self.subTest(text=text):
                self.assertIsNone(re.search(r"\d", text))

    def test_direct_expectation_question_yields_fixed_deferral_draft(self):
        """HR 直接问期望薪资时用固定推迟话术覆盖模型草稿且不含数字。"""

        target = "请问您的期望薪资是多少呢？"
        output = self._model_output("hr-1", target, reply=self.DEFERRAL_REPLY)
        result = self._decide(self._view(("hr-1", MessageDirection.INBOUND, target)), output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.intent, "interested")
        self.assertEqual(decision.response_mode, "draft")
        self.assertEqual(decision.reply_text, _SALARY_DEFER_REPLY)
        self.assertEqual(decision.human_reason_codes, ())
        self.assertEqual(decision.missing_fact_keys, ())
        self.assertEqual(decision.used_fact_keys, ())
        self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_direct_question_with_human_review_model_is_overridden(self):
        """直接询问薪资而模型判 human_review 时被覆盖为固定推迟草稿。"""

        target = "这个岗位的薪资安排你能接受吗？"
        output = self._model_output(
            "hr-1", target, reply="", mode="human_review", intent="needs_human",
        )
        output["human_reason_codes"] = ["other_review_required"]
        output["missing_fact_keys"] = ["salary_expectation"]
        result = self._decide(self._view(("hr-1", MessageDirection.INBOUND, target)), output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.intent, "interested")
        self.assertEqual(decision.response_mode, "draft")
        self.assertEqual(decision.reply_text, _SALARY_DEFER_REPLY)
        self.assertEqual(decision.human_reason_codes, ())
        self.assertEqual(decision.missing_fact_keys, ())
        self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_repeat_salary_question_after_reply_requires_human(self):
        """我方已回复过一次后 HR 再次追问薪资时转人工 salary_insisted。"""

        target = "那您期望薪资到底多少？"
        output = self._model_output("hr-2", target, reply=self.DEFERRAL_REPLY)
        view = self._view(
            ("hr-1", MessageDirection.INBOUND, "您的期望薪资是多少？"),
            ("me-1", MessageDirection.OUTBOUND, "目前还在了解阶段。"),
            ("hr-2", MessageDirection.INBOUND, target),
        )
        result = self._decide(view, output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "human_review")
        self.assertIn("salary_insisted", decision.human_reason_codes)
        self.assertEqual(decision.reply_text, "")
        self.assertIsNotNone(result.human_task)

    def test_draft_with_salary_number_is_rejected_to_human(self):
        """草稿出现薪资数字时转人工并返回 salary_number_disclosure。"""

        target = "请问您期望薪资多少？"
        output = self._model_output("hr-1", target, reply="薪资大概6K左右。")
        result = self._decide(self._view(("hr-1", MessageDirection.INBOUND, target)), output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "human_review")
        self.assertIn("salary_number_disclosure", decision.human_reason_codes)
        self.assertEqual(decision.reply_text, "")

    def test_range_below_floor_returns_fixed_refusal_and_skips_top_actions(self):
        """区间上限低于本机底线时返回固定婉拒句并跳过顶部三动作。"""

        target = "岗位薪资8-10K，有兴趣吗？"
        output = self._model_output("hr-1", target, reply="好的，我想了解一下。")
        result = self._decide(
            self._view(("hr-1", MessageDirection.INBOUND, target)), output, floor=12,
        )

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "draft")
        self.assertEqual(decision.reply_text, _BELOW_FLOOR_REFUSAL)
        self.assertIn("below_salary_floor", decision.human_reason_codes)
        self.assertTrue(decision.skip_top_actions)
        self.assertIsNotNone(result.human_task)
        self.assertIsNone(re.search(r"\d", _BELOW_FLOOR_REFUSAL))
        self.assertIsNone(re.search(r"\d", decision.reply_text))

    def test_unconfigured_floor_keeps_normal_progression(self):
        """未配置底线时即使区间很低也正常推进。"""

        target = "岗位薪资8-10K，有兴趣吗？"
        output = self._model_output("hr-1", target, reply="好的，我想了解一下。")
        result = self._decide(self._view(("hr-1", MessageDirection.INBOUND, target)), output)

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "draft")
        self.assertNotIn("below_salary_floor", decision.human_reason_codes)
        self.assertFalse(decision.skip_top_actions)

    def test_unparseable_range_keeps_normal_progression(self):
        """区间无法明确解析时按未知处理，不触发低于底线。"""

        target = "薪资面议，欢迎沟通"
        output = self._model_output("hr-1", target, reply=self.DEFERRAL_REPLY)
        result = self._decide(
            self._view(("hr-1", MessageDirection.INBOUND, target)), output, floor=12,
        )

        self.assertTrue(result.valid, result.error_code)
        decision = result.decision
        self.assertEqual(decision.response_mode, "draft")
        self.assertNotIn("below_salary_floor", decision.human_reason_codes)
        self.assertFalse(decision.skip_top_actions)

    def test_ceiling_at_or_above_floor_keeps_normal_progression(self):
        """区间上限等于或高于本机底线时不触发低于底线，正常推进。"""

        target = "岗位薪资8-10K，有兴趣吗？"
        output = self._model_output("hr-1", target, reply="好的，我想了解一下。")
        for floor in (10, 8):
            with self.subTest(floor=floor):
                result = self._decide(
                    self._view(("hr-1", MessageDirection.INBOUND, target)),
                    output,
                    floor=floor,
                )
                self.assertTrue(result.valid, result.error_code)
                decision = result.decision
                self.assertEqual(decision.response_mode, "draft")
                self.assertNotIn("below_salary_floor", decision.human_reason_codes)
                self.assertFalse(decision.skip_top_actions)

    def test_salary_floor_stays_out_of_model_request(self):
        """本机底线只参与程序侧判断，不进入发送给模型的请求体。"""

        bodies = []
        target = "岗位薪资8-10K，有兴趣吗？"
        output = self._model_output("hr-1", target, reply="好的，我想了解一下。")

        def transport(_url, _headers, body, _timeout):
            """捕获请求体并返回固定模型输出。"""

            bodies.append(body)
            content = json.dumps(output, ensure_ascii=False)
            envelope = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            return 200, envelope

        result = decide_hr_intent(
            self._view(("hr-1", MessageDirection.INBOUND, target)),
            self._profile(12),
            self._settings(),
            disclosure_status="disclosed",
            transport=transport,
        )

        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(len(bodies), 1)
        self.assertNotIn(b"salary_floor_k", bodies[0])

    def test_profile_rejects_invalid_salary_floor(self):
        """画像底线必须是正整数或 None，非正、小数、字符串和布尔均非法。"""

        for bad in (0, -1, 30.0, "30", True):
            with self.subTest(value=bad):
                with self.assertRaises(ValidationError):
                    Profile(
                        schema_version=1,
                        source=ProfileSource(kind="fact_list_markdown", revision=0),
                        identity=ProfileIdentity(
                            disclosure=self.DISCLOSURE,
                            first_reply_order="answer_then_disclose",
                        ),
                        keeps_contact=False,
                        salary_floor_k=bad,
                        facts=[],
                    )


class FactGroundingTests(unittest.TestCase):
    """验证草稿里的数字只能来自事实，实体可来自事实或当前会话。"""

    DISCLOSURE = DEFAULT_DISCLOSURE_TEXT
    FACT_ID = "fact_availability"
    FACT_TEXT = "目前离职，可随时到岗，接受外包或派遣岗位"

    def _profile(self) -> Profile:
        """构造只含一条可答事实的合成画像。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure=self.DISCLOSURE, first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            facts=[ProfileFact(
                id=self.FACT_ID, topic="到岗与岗位形式", text=self.FACT_TEXT,
                handling="answerable", source_revision=0,
            )],
        )

    def _decide(self, target: str, reply: str):
        """用固定模型输出驱动一次已披露状态的 HR 决策。"""

        view = ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )
        output = {
            "intent": "interested",
            "response_mode": "draft",
            "sub_intents": [],
            "evidence": [{"message_key": "hr-1", "quote": target}],
            "reply_text": reply,
            "human_reason": "",
            "human_reason_codes": [],
            "used_fact_keys": [self.FACT_ID],
            "missing_fact_keys": [],
        }

        def transport(_url, _headers, _body, _timeout):
            """返回固定模型输出的 JSON 封套。"""

            content = json.dumps(output, ensure_ascii=False)
            envelope = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            return 200, envelope

        return decide_hr_intent(
            view, self._profile(),
            Settings(
                llm_base_url="http://synthetic.test/v1",
                llm_model="synthetic-model",
                llm_api_key="synthetic-key",
            ),
            disclosure_status="disclosed",
            transport=transport,
        )

    def test_draft_may_echo_project_name_from_conversation(self):
        """草稿复述 HR 自己提到的项目名不算虚构候选人事实。"""

        target = "您好，短期项目，大概年前会结束考虑吗？"
        result = self._decide(target, "您好，短期项目我可以考虑，也接受外包岗位。")

        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.response_mode, "draft")

    def test_draft_rejects_entity_and_number_outside_fact_and_conversation(self):
        """会话与事实都没有的实体、以及事实外的数字仍拒绝草稿。"""

        target = "您好，短期项目，大概年前会结束考虑吗？"
        for reply in (
            "您好，我在示例公司做过短期项目。",
            "您好，我有8年经验，短期项目可以考虑。",
        ):
            with self.subTest(reply=reply):
                result = self._decide(target, reply)

                self.assertFalse(result.valid)
                self.assertEqual(result.error_code, "model_fact_reference_invalid")

    def test_fact_grounding_failure_retries_once_with_feedback(self):
        """首次事实校验失败带纠正提示重算一次，仍失败返回稳定错误码。"""

        target = "您好，短期项目，大概年前会结束考虑吗？"
        view = ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )
        settings = Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )
        invalid = "您好，我在示例公司做过短期项目。"
        valid = "您好，短期项目我可以考虑，也接受外包岗位。"
        ok = (valid, [self.FACT_ID])
        for sequence, expected_valid, expected_check in (
            (((invalid, [self.FACT_ID]), ok), True, "draft_fact_grounding"),
            (((invalid, [self.FACT_ID]), (invalid, [self.FACT_ID])), False, "draft_fact_grounding"),
            (((valid, ["missing_fact_key"]), ok), True, "used_fact_key_unknown"),
        ):
            with self.subTest(expected_valid=expected_valid, check=expected_check):
                bodies: list[dict] = []

                def transport(_url, _headers, body, _timeout, sequence=sequence):
                    """按调用次序返回预设草稿，并记录请求体。"""

                    bodies.append(json.loads(body))
                    reply, used_keys = sequence[len(bodies) - 1]
                    output = {
                        "intent": "interested",
                        "response_mode": "draft",
                        "sub_intents": [],
                        "evidence": [{"message_key": "hr-1", "quote": target}],
                        "reply_text": reply,
                        "human_reason": "",
                        "human_reason_codes": [],
                        "used_fact_keys": used_keys,
                        "missing_fact_keys": [],
                    }
                    content = json.dumps(output, ensure_ascii=False)
                    envelope = json.dumps(
                        {"choices": [{"message": {"content": content}}]},
                        ensure_ascii=False,
                    ).encode("utf-8")
                    return 200, envelope

                result = decide_hr_intent(
                    view, self._profile(), settings,
                    disclosure_status="disclosed", transport=transport,
                )

                self.assertEqual(len(bodies), 2)
                self.assertIn(
                    f"未通过事实校验（{expected_check}）",
                    bodies[1]["messages"][0]["content"],
                )
                if expected_valid:
                    self.assertTrue(result.valid, result.error_code)
                    self.assertEqual(result.decision.reply_text, valid.rstrip("。"))
                else:
                    self.assertFalse(result.valid)
                    self.assertEqual(result.error_code, "model_fact_reference_invalid")


class IdentityDisclosureWordingTests(unittest.TestCase):
    """验证默认披露与招呼含项目实现链接并保留自定义覆盖及单次拼接。"""

    def _settings(self) -> Settings:
        """构造带合成模型配置的设置，不读取 .env 或真实模型。"""

        return Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )

    def _profile(
        self,
        disclosure: str = DEFAULT_DISCLOSURE_TEXT,
        greeting: str | None = None,
    ) -> Profile:
        """构造只含合成配置的最小画像。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure=disclosure,
                first_reply_order="answer_then_disclose",
            ),
            new_job_greeting=greeting,
            keeps_contact=False,
            facts=[],
        )

    def test_default_greeting_template_and_composition_state_independent_developer(self):
        """默认招呼与画像模板都逐字含项目实现链接，自定义招呼仍原样覆盖。"""

        from llm.preflight import load_profile
        from workflows.llm import DEFAULT_GREETING, compose_greeting

        old_disclosure = "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通"
        old_greeting = "您好，" + old_disclosure
        self.assertEqual(
            DEFAULT_DISCLOSURE_TEXT,
            "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent",
        )
        self.assertEqual(
            DEFAULT_GREETING_TEXT,
            "您好，我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent",
        )
        self.assertNotEqual(DEFAULT_DISCLOSURE_TEXT, old_disclosure)
        self.assertNotEqual(DEFAULT_GREETING_TEXT, old_greeting)
        self.assertEqual(DEFAULT_GREETING, DEFAULT_GREETING_TEXT)
        self.assertIn("独立开发", DEFAULT_GREETING)
        self.assertIn("非 BOSS 直聘官方功能", DEFAULT_GREETING)
        self.assertIn("项目实现：https://github.com/bin448482/job-agent", DEFAULT_GREETING)
        self.assertNotIn("www.miidea.top", DEFAULT_GREETING)
        self.assertNotIn("个人求职智能体", DEFAULT_GREETING)
        self.assertEqual(compose_greeting(), DEFAULT_GREETING)

        root = Path(__file__).resolve().parents[2]
        loaded = load_profile(root / "llm" / "profile" / "profile.example.json")
        self.assertTrue(loaded.valid, loaded.error_code)
        template = loaded.profile
        self.assertEqual(template.identity.disclosure, DEFAULT_DISCLOSURE_TEXT)
        self.assertIn("独立开发", template.identity.disclosure)
        self.assertIn("非 BOSS 直聘官方功能", template.identity.disclosure)
        self.assertIn("项目实现：https://github.com/bin448482/job-agent", template.identity.disclosure)
        self.assertTrue(template.new_job_greeting.startswith(DEFAULT_GREETING_TEXT))
        self.assertIn("虚构示例", template.new_job_greeting)
        self.assertIn("独立开发", template.new_job_greeting)
        self.assertIn("非 BOSS 直聘官方功能", template.new_job_greeting)
        self.assertIn("项目实现：https://github.com/bin448482/job-agent", template.new_job_greeting)
        self.assertNotIn("www.miidea.top", template.new_job_greeting)
        self.assertEqual(compose_greeting(template), template.new_job_greeting)

        self.assertEqual(
            compose_greeting(self._profile(greeting="合成自定义招呼")),
            "合成自定义招呼",
        )

    def test_holding_message_uses_exact_disclosure_and_custom_remains_supported(self):
        """等待话术必须原样含披露，缺失时回退固定模板；自定义披露不被默认值覆盖。"""

        from workflows.boss.hr_decision import generate_holding_message

        def respond(text: str):
            """构造返回指定合成等待话术的传输替身。"""

            def transport(_url, _headers, _body, _timeout):
                content = json.dumps({"text": text}, ensure_ascii=False)
                envelope = json.dumps(
                    {"choices": [{"message": {"content": content}}]},
                    ensure_ascii=False,
                ).encode("utf-8")
                return 200, envelope

            return transport

        reason_codes = ("attachment_action_requires_todo",)
        settings = self._settings()
        default_profile = self._profile()
        valid_text = f"感谢您的消息。{DEFAULT_DISCLOSURE_TEXT}"
        result = generate_holding_message(
            default_profile, "synthetic-in", reason_codes, settings,
            transport=respond(valid_text),
        )
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.text, valid_text)
        self.assertFalse(result.used_fallback)
        self.assertIn("独立开发", result.text)
        self.assertIn("非 BOSS 直聘官方功能", result.text)

        fallback = generate_holding_message(
            default_profile, "synthetic-in", reason_codes, settings,
            transport=respond("感谢您的消息。"),
        )
        self.assertTrue(fallback.valid, fallback.error_code)
        self.assertTrue(fallback.used_fallback)
        self.assertIn(DEFAULT_DISCLOSURE_TEXT, fallback.text)
        self.assertLessEqual(len(fallback.text), 120)

        custom_disclosure = "由合成自定义助手代为沟通"
        custom_profile = self._profile(disclosure=custom_disclosure)
        custom_text = f"感谢您的消息。{custom_disclosure}"
        custom_result = generate_holding_message(
            custom_profile, "synthetic-in", reason_codes, settings,
            transport=respond(custom_text),
        )
        self.assertTrue(custom_result.valid, custom_result.error_code)
        self.assertEqual(custom_result.text, custom_text)
        self.assertIn(custom_disclosure, custom_result.text)

        custom_fallback = generate_holding_message(
            custom_profile, "synthetic-in", reason_codes, settings,
            transport=respond(valid_text),
        )
        self.assertTrue(custom_fallback.valid, custom_fallback.error_code)
        self.assertTrue(custom_fallback.used_fallback)
        self.assertIn(custom_disclosure, custom_fallback.text)
        self.assertNotIn(DEFAULT_DISCLOSURE_TEXT, custom_fallback.text)

        weekday_result = generate_holding_message(
            default_profile, "synthetic-in", reason_codes, settings,
            transport=respond(f"感谢您的消息。thu {DEFAULT_DISCLOSURE_TEXT}"),
        )
        self.assertTrue(weekday_result.valid, weekday_result.error_code)
        self.assertTrue(weekday_result.used_fallback)

    def test_legacy_mapping_uses_standard_disclosure_and_custom_profile_is_preserved(self):
        """旧映射兜底改用明确默认披露，画像自定义披露在草稿追加时原样保留。"""

        from workflows.boss.hr_decision import (
            _append_disclosure,
            _legacy_profile,
            decide_hr_intent,
        )

        legacy = _legacy_profile({"sample_fact": "虚构示例"})
        self.assertEqual(legacy.identity.disclosure, DEFAULT_DISCLOSURE_TEXT)
        custom_disclosure = "由合成自定义助手代为沟通"
        self.assertEqual(
            _append_disclosure("可以进一步沟通。", custom_disclosure),
            f"可以进一步沟通。{custom_disclosure}",
        )

        target = "方便介绍一下相关经历吗？"
        view = ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )
        output = {
            "intent": "interested",
            "response_mode": "draft",
            "sub_intents": [],
            "evidence": [{"message_key": "hr-1", "quote": target}],
            "reply_text": "好的，我可以简单介绍一下。",
            "human_reason": "",
            "human_reason_codes": [],
            "used_fact_keys": [],
            "missing_fact_keys": [],
        }

        def transport(_url, _headers, _body, _timeout):
            """返回固定合规草稿的合成响应。"""

            content = json.dumps(output, ensure_ascii=False)
            envelope = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            return 200, envelope

        result = decide_hr_intent(
            view,
            self._profile(disclosure=custom_disclosure),
            self._settings(),
            disclosure_status="unknown",
            transport=transport,
        )
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(
            result.decision.reply_text,
            f"好的，我可以简单介绍一下。{custom_disclosure}",
        )

    def test_default_disclosure_length_profile_validation_and_single_append(self):
        """新默认披露超过旧 80 字符上限仍通过画像校验，拼接后链接只出现一次。"""

        from workflows.boss.hr_decision import (
            _append_disclosure,
            _legacy_profile,
            decide_hr_intent,
        )

        old_disclosure = "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通"
        self.assertNotEqual(DEFAULT_DISCLOSURE_TEXT, old_disclosure)
        self.assertEqual(len(DEFAULT_DISCLOSURE_TEXT), 83)
        with self.assertRaises(ValidationError):
            ProfileIdentity(
                disclosure="合" * 101,
                first_reply_order="answer_then_disclose",
            )
        self.assertEqual(_legacy_profile({}).identity.disclosure, DEFAULT_DISCLOSURE_TEXT)

        reply = "好的，我可以简单介绍一下。"
        repeated = f"{reply}{DEFAULT_DISCLOSURE_TEXT}"
        appended = _append_disclosure(repeated, DEFAULT_DISCLOSURE_TEXT)
        self.assertEqual(appended, repeated)
        self.assertEqual(
            appended.count("https://github.com/bin448482/job-agent"), 1,
        )

        target = "方便介绍一下相关经历吗？"
        view = ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )
        output = {
            "intent": "interested",
            "response_mode": "draft",
            "sub_intents": [],
            "evidence": [{"message_key": "hr-1", "quote": target}],
            "reply_text": repeated,
            "human_reason": "",
            "human_reason_codes": [],
            "used_fact_keys": [],
            "missing_fact_keys": [],
        }

        def transport(_url, _headers, _body, _timeout):
            """返回已含披露句的合成草稿，验证不会因链接数字触发 grounding 或重复。"""

            content = json.dumps(output, ensure_ascii=False)
            envelope = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            return 200, envelope

        result = decide_hr_intent(
            view,
            self._profile(),
            self._settings(),
            disclosure_status="unknown",
            transport=transport,
        )
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.reply_text, repeated)
        self.assertEqual(
            result.decision.reply_text.count("https://github.com/bin448482/job-agent"), 1,
        )


class _FakeUnreadRuntime:
    """未读图节点的最小假运行时，只提供决定持久化与回复节点需要的属性。"""

    def __init__(self, *, authorize_replies=False, visual_review_mode="fallback"):
        """建立独立计数、断点替身与本进程结果存储。"""

        self.ctx = RunContext(connection=None, operation_id="op-synthetic", max_seconds=120)
        self.counts = unread_graph._base_counts()
        self.checkpoint = SimpleNamespace(update=lambda *args, **kwargs: None)
        self.authorize_replies = authorize_replies
        self.authorize_actions = {"resume": True, "wechat": True, "phone": True}
        self.keyboard_package = "synthetic.ime"
        self.settings = replace(Settings(), visual_review_mode=visual_review_mode)
        self.scratch = {}
        self.scratch_lock = threading.Lock()
        self.pending_fact_keys = set()
        self.actions = None

    def owner_ctx(self, state):
        """本次运行的根 operation 上下文即可，不再重定向。"""

        return self.ctx

    def get_scratch(self, handle):
        """按句柄取回本进程暂存的私有结果。"""

        return self.scratch.get(handle) if isinstance(handle, str) else None

    def drop_scratch(self, handle):
        """删除已消费的私有结果句柄。"""

        if isinstance(handle, str):
            self.scratch.pop(handle, None)

    def record_phase(self, phase, started_at, status, *, wait_ms=None):
        """`@_timed` 节点包装会记录阶段耗时；测试不关心计时。"""

        return None


class ExchangeEntryTests(unittest.TestCase):
    """验证顶部交换入口按实际标签记录结果，并在点击未生效时只补点一次。"""

    CONVERSATION_KEY = "boss:contact:synthetic-exchange"

    def _xml(self, wechat: str) -> str:
        """构造三个唯一顶部标签的合成聊天 XML。"""

        label = 'resource-id="com.hpbr.bosszhipin:id/mTextView" enabled="true" visible-to-user="true"'
        return (
            "<hierarchy>"
            f'<node {label} text="换电话" bounds="[0,100][100,200]"/>'
            f'<node {label} text="{wechat}" bounds="[100,100][200,200]"/>'
            f'<node {label} text="发简历" bounds="[200,100][300,200]"/>'
            "</hierarchy>"
        )

    def _node(self, frames, taps):
        """装配只打桩设备点击、采集与审计写入的交换入口节点。"""

        runtime = _FakeUnreadRuntime()
        runtime.actions = MagicMock()
        runtime.actions.tap_chat_shortcut.side_effect = taps
        runtime.ui_recovery = SimpleNamespace(last_evidence_ref="frame-synthetic")
        node = unread_graph._UnreadGraphNodes(runtime)
        node._capture = MagicMock(side_effect=[
            SimpleNamespace(page=PageState(kind=PageKind.CHAT), ui_xml=self._xml(text))
            for text in frames
        ])
        return node, runtime

    def _lease(self):
        """构造已预留、尚未点击的微信入口预留。"""

        return SimpleNamespace(
            decision_id=7, state="reserved", hold=object(), inflight=False,
            action_type="unread_wechat_entry",
        )

    def test_structural_top_entry_reads_conversation_and_xml_once(self):
        """结构分类复用会话读取自带的 XML，不另行读屏、检查页面或截帧。"""

        runtime = _visual_runtime()
        runtime.actions = MagicMock()
        ref = object()
        runtime.actions.read_conversation.return_value = SimpleNamespace(
            ref=ref, ui_xml=self._xml("换微信"),
        )
        node = unread_graph._UnreadGraphNodes(runtime)

        result = node._read_structural_top_entry({}, ref, "wechat")

        self.assertEqual(result, "executable")
        runtime.actions.read_conversation.assert_called_once_with(
            expected_ref=ref, timeout_s=unread_graph._timeout(runtime.ctx))
        runtime.actions.device.dump_ui.assert_not_called()
        runtime.actions.inspect_page.assert_not_called()

    def test_structural_top_entry_keeps_identity_page_and_read_errors_unknown(self):
        """身份不符、非聊天页拒绝和读取异常均继续走 unknown 回退。"""

        ref = object()
        other_ref = object()
        cases = (
            (SimpleNamespace(ref=other_ref, ui_xml=self._xml("换微信")), None),
            (None, BossActionError(
                reason="unsupported_page", page=None, trace_id=None,
                operation_id=None)),
            (None, BossActionError(
                reason="read_failed", page=None, trace_id=None,
                operation_id=None)),
        )
        for current, error in cases:
            with self.subTest(error=getattr(error, "reason", None), identity=current):
                runtime = _visual_runtime()
                runtime.actions = MagicMock()
                runtime.actions.read_conversation.return_value = current
                if error is not None:
                    runtime.actions.read_conversation.side_effect = error
                node = unread_graph._UnreadGraphNodes(runtime)

                self.assertEqual(
                    node._read_structural_top_entry({}, ref, "wechat"), "unknown")
                runtime.actions.inspect_page.assert_not_called()
                runtime.actions.device.dump_ui.assert_not_called()

    def test_structural_top_entry_missing_or_corrupt_xml_stays_unknown(self):
        """复用 XML 缺失、为空或损坏时仍判 unknown，不追加读屏或截帧。"""

        ref = object()
        for xml in (None, "", "<hierarchy>", "<"):
            with self.subTest(xml=xml):
                runtime = _visual_runtime()
                runtime.actions = MagicMock()
                runtime.actions.read_conversation.return_value = SimpleNamespace(
                    ref=ref, ui_xml=xml,
                )
                node = unread_graph._UnreadGraphNodes(runtime)

                self.assertEqual(
                    node._read_structural_top_entry({}, ref, "wechat"), "unknown")
                runtime.actions.device.dump_ui.assert_not_called()
                runtime.actions.device.screenshot.assert_not_called()
                runtime.actions.inspect_page.assert_not_called()

    def test_structural_top_entry_unknown_label_stays_unknown(self):
        """三个入口任一标签无法分类时不把局部结构结论当成授权。"""

        runtime = _visual_runtime()
        runtime.actions = MagicMock()
        ref = object()
        runtime.actions.read_conversation.return_value = SimpleNamespace(
            ref=ref, ui_xml="<hierarchy/>",
        )
        node = unread_graph._UnreadGraphNodes(runtime)

        self.assertEqual(node._read_structural_top_entry({}, ref, "wechat"), "unknown")
        runtime.actions.device.dump_ui.assert_not_called()
        runtime.actions.device.screenshot.assert_not_called()

    def test_structural_resume_done_from_sent_system_message(self):
        """简历已发送的系统提示可替代仍显示「发简历」的顶部标签。"""

        runtime = _visual_runtime()
        runtime.actions = MagicMock()
        ref = object()
        label = (
            'resource-id="com.hpbr.bosszhipin:id/mTextView" '
            'enabled="true" visible-to-user="true"'
        )
        xml = (
            "<hierarchy>"
            f'<node {label} text="换电话" bounds="[0,100][100,200]"/>'
            f'<node {label} text="换微信" bounds="[100,100][200,200]"/>'
            f'<node {label} text="发简历" bounds="[200,100][300,200]"/>'
            '<node class="android.widget.TextView" '
            'text="对方已同意，您的附件简历已发送给对方"/>'
            "</hierarchy>"
        )
        runtime.actions.read_conversation.return_value = SimpleNamespace(
            ref=ref, ui_xml=xml,
        )
        node = unread_graph._UnreadGraphNodes(runtime)

        self.assertEqual(node._read_structural_top_entry({}, ref, "resume"), "done")
        runtime.actions.device.screenshot.assert_not_called()

    def test_structural_top_entry_stashes_reused_evidence_only_when_executable(self):
        """结构可执行时用同一页 XML 配对截图并暂存；请求中不截图。"""

        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x04\x38\x00\x00\x09\x60"
        page = PageState(
            PageKind.CHAT, "com.hpbr.bosszhipin",
            "com.hpbr.bosszhipin.chat.single.activity.ChatRoomActivity",
        )
        for label, executable in (("换微信", True), ("请求中", False)):
            with self.subTest(label=label):
                runtime = _visual_runtime()
                runtime.actions = MagicMock()
                runtime.actions.device.screenshot.return_value = png
                ref = object()
                xml = self._xml(label)
                runtime.actions.read_conversation.return_value = SimpleNamespace(
                    ref=ref, ui_xml=xml, page=page,
                )
                node = unread_graph._UnreadGraphNodes(runtime)

                result = node._read_structural_top_entry(
                    {"conversation_key": "conv-1"}, ref, "wechat")

                self.assertEqual(result, "executable" if executable else "requested")
                self.assertEqual(
                    runtime.actions.device.screenshot.call_count,
                    1 if executable else 0,
                )
                if executable:
                    key, kind, evidence = runtime.top_action_before
                    self.assertEqual((key, kind), ("conv-1", "wechat"))
                    self.assertIsInstance(evidence, RecoveryEvidence)
                    self.assertEqual(evidence.ui_xml, xml)
                    self.assertIs(evidence.page, page)
                    self.assertEqual(evidence.screenshot, png)
                else:
                    self.assertIsNone(runtime.top_action_before)

    def test_resume_click_confirmed_by_sent_system_message(self):
        """点击后标签未变但出现附件已发送系统行时记为 performed。"""

        runtime = _visual_runtime()
        runtime.actions = MagicMock()
        runtime.actions.tap_chat_shortcut.return_value = SimpleNamespace(clicks=1)
        runtime.ui_recovery = SimpleNamespace(last_evidence_ref="frame-synthetic")
        node = unread_graph._UnreadGraphNodes(runtime)
        label = (
            'resource-id="com.hpbr.bosszhipin:id/mTextView" '
            'enabled="true" visible-to-user="true"'
        )
        frame = SimpleNamespace(
            page=PageState(kind=PageKind.CHAT), ui_xml=(
                "<hierarchy>"
                f'<node {label} text="换电话" bounds="[0,100][100,200]"/>'
                f'<node {label} text="换微信" bounds="[100,100][200,200]"/>'
                f'<node {label} text="发简历" bounds="[200,100][300,200]"/>'
                '<node class="android.widget.TextView" '
                'text="对方已同意，您的附件简历已发送给对方"/>'
                "</hierarchy>"
            ),
        )
        lease = SimpleNamespace(
            decision_id=7, state="reserved", hold=object(), inflight=False,
            action_type="unread_resume",
        )
        with patch.object(node, "_capture", return_value=frame), \
                patch.object(unread_graph.records, "mark_graph_action_inflight"), \
                patch.object(unread_graph.records, "record_graph_action_result"):
            result = node._execute_resume(
                {}, lease, "boss:contact:synthetic-exchange")

        self.assertEqual(result["resume_state"], "performed")

    def test_persist_already_answered_reconciles_pending_followups(self):
        """已答持久化按已存出站对账关闭待办，再走原收尾路径。"""

        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        outbound = {
            "conversation_key": "boss:contact:synthetic",
            "message_key": "out-1", "observed_at": "2026-12-11T10:00:00+08:00",
        }
        state = {"hr_decision_result": {
            "already_answered": True, "target_message_key": "in-1"}}
        with patch.object(
                unread_graph.records, "latest_outbound_for_message",
                return_value=outbound) as latest, \
                patch.object(
                    unread_graph.records, "reconcile_pending_followups_after_outbound",
                    return_value=1) as reconcile:
            result = node._persist_decision(state, runtime.ctx, {})

        latest.assert_called_once_with(None, "in-1")
        reconcile.assert_called_once_with(
            runtime.ctx, conversation_key="boss:contact:synthetic",
            outbound_message_key="out-1",
            outbound_observed_at="2026-12-11T10:00:00+08:00")
        self.assertFalse(result["decision_saved"])
        self.assertEqual(result["pending_finish_result"], "performed")

    def _run(self, frames, taps):
        """执行一次入口点击流程并返回结果、点击次数与审计调用。"""

        node, runtime = self._node(frames, taps)
        with patch.object(unread_graph.records, "mark_graph_action_inflight"), \
                patch.object(unread_graph.records, "record_graph_action_result") as record:
            result = node._execute_exchange_entry(
                {}, self._lease(), self.CONVERSATION_KEY, "wechat",
            )
        return result, runtime.actions.tap_chat_shortcut.call_count, record

    def test_effective_entry_click_records_performed_once(self):
        """点击后入口显示请求中时只记一次 performed，不补点。"""

        result, taps, record = self._run(
            ["请求中"], [SimpleNamespace(clicks=1)],
        )

        self.assertEqual(taps, 1)
        self.assertEqual(result["wechat_state"], "performed")
        self.assertEqual(record.call_count, 1)
        self.assertEqual(record.call_args.args[2], "performed")
        self.assertEqual(record.call_args.kwargs["evidence"]["status"], "requested")

    def test_entry_after_evidence_reused_without_recapture(self):
        """点击动作返回含请求中标签的配对证据时直接复用，不再调用 _capture。"""

        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x04\x38\x00\x00\x09\x60"
        evidence = RecoveryEvidence(
            page=PageState(
                kind=PageKind.CHAT, package="com.hpbr.bosszhipin",
                activity="ChatRoomActivity"),
            ui_xml=self._xml("请求中"), screenshot=png, candidates=(),
        )
        node, runtime = self._node(
            ["换微信"], [SimpleNamespace(clicks=1, after=evidence)])
        viewed = node._capture
        with tempfile.TemporaryDirectory() as temp:
            runtime.visual = unread_graph.VisualEvidenceStore(
                root=Path(temp), operation_id="op-synthetic")
            with patch.object(unread_graph.records, "mark_graph_action_inflight"), \
                    patch.object(unread_graph.records, "record_graph_action_result"):
                result = node._execute_exchange_entry(
                    {}, self._lease(), self.CONVERSATION_KEY, "wechat",
                )

        self.assertEqual(result["wechat_state"], "performed")
        viewed.assert_not_called()

    def test_lost_entry_click_retries_once_then_records_performed(self):
        """入口仍可操作时补点一次；第二次显示请求中后只记一次 performed。"""

        result, taps, record = self._run(
            ["换微信", "请求中"],
            [SimpleNamespace(clicks=1), SimpleNamespace(clicks=1)],
        )

        self.assertEqual(taps, 2)
        self.assertEqual(result["wechat_state"], "performed")
        self.assertEqual(record.call_count, 1)
        self.assertEqual(record.call_args.args[2], "performed")
        self.assertEqual(record.call_args.kwargs["evidence"]["taps"], 2)

    def test_entry_click_keeps_unknown_when_still_executable(self):
        """两次点击后仍未生效时记 unknown 一次并结束该会话，不重放也不停批。"""

        result, taps, record = self._run(
            ["换微信", "换微信"],
            [SimpleNamespace(clicks=1), SimpleNamespace(clicks=1)],
        )

        self.assertEqual(taps, 2)
        self.assertEqual(result["wechat_state"], "unknown")
        self.assertTrue(result["skip_conversation"])
        self.assertEqual(result["pending_finish_result"], "unknown")
        self.assertNotIn("pause_reason", result)
        self.assertEqual(
            unread_graph._route_after_action(result, "wechat"), "finish_conversation")
        self.assertEqual(record.call_count, 1)
        self.assertEqual(record.call_args.args[2], "unknown")

    def test_execute_exchange_passes_structural_evidence_to_single_tap(self):
        """结构检查暂存的同页证据作为 before 传入首次点击，仍只点一次。"""

        runtime = _visual_runtime()
        runtime.actions = MagicMock()
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x04\x38\x00\x00\x09\x60"
        page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", "ChatRoomActivity")
        evidence = RecoveryEvidence(
            page=page, ui_xml=self._xml("换微信"), screenshot=png, candidates=(),
        )
        runtime.top_action_before = (self.CONVERSATION_KEY, "wechat", evidence)
        runtime.actions.tap_chat_shortcut.return_value = SimpleNamespace(clicks=1)
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = SimpleNamespace(page=page, ui_xml=self._xml("请求中"))
        with patch.object(node, "_capture", return_value=frame), \
                patch.object(unread_graph.records, "mark_graph_action_inflight"), \
                patch.object(unread_graph.records, "record_graph_action_result"):
            result = node._execute_exchange_entry(
                {}, self._lease(), self.CONVERSATION_KEY, "wechat",
            )

        self.assertEqual(result["wechat_state"], "performed")
        self.assertEqual(runtime.actions.tap_chat_shortcut.call_count, 1)
        self.assertIs(
            runtime.actions.tap_chat_shortcut.call_args.kwargs["before"], evidence)
        self.assertIsNone(runtime.top_action_before)

    def test_execute_resume_passes_structural_before_and_tap_after_to_confirm(self):
        """发简历点击复用结构证据，并把 tap.after 作为确认框 before 传入。"""

        runtime = _visual_runtime()
        runtime.actions = MagicMock()
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x04\x38\x00\x00\x09\x60"
        chat_page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", "ChatRoomActivity")
        dialog_page = PageState(
            PageKind.DIALOG, "com.hpbr.bosszhipin", "ChatRoomActivity")
        before = RecoveryEvidence(
            page=chat_page, ui_xml=self._xml("发简历"), screenshot=png, candidates=(),
        )
        tap_after = RecoveryEvidence(
            page=dialog_page, ui_xml="<hierarchy/>", screenshot=png, candidates=(),
        )
        runtime.top_action_before = (self.CONVERSATION_KEY, "resume", before)
        runtime.actions.tap_chat_shortcut.return_value = SimpleNamespace(
            clicks=1, after=tap_after,
        )
        runtime.actions.confirm_chat_shortcut.return_value = SimpleNamespace(
            clicks=1, after=None,
        )
        node = unread_graph._UnreadGraphNodes(runtime)
        dialog_frame = SimpleNamespace(page=dialog_page, ui_xml="<hierarchy/>")
        label = (
            'resource-id="com.hpbr.bosszhipin:id/mTextView" '
            'enabled="true" visible-to-user="true"'
        )
        resume_requested_xml = (
            "<hierarchy>"
            f'<node {label} text="换电话" bounds="[0,100][100,200]"/>'
            f'<node {label} text="换微信" bounds="[100,100][200,200]"/>'
            f'<node {label} text="请求中" bounds="[200,100][300,200]"/>'
            "</hierarchy>"
        )
        chat_frame = SimpleNamespace(
            page=chat_page, ui_xml=resume_requested_xml,
        )
        lease = SimpleNamespace(
            decision_id=7, state="reserved", hold=object(), inflight=False,
            action_type="unread_resume",
        )
        with patch.object(
                node, "_frame_from_after_evidence",
                side_effect=[dialog_frame, chat_frame]) as from_after, \
                patch.object(unread_graph.records, "mark_graph_action_inflight"), \
                patch.object(unread_graph.records, "record_graph_action_result"):
            result = node._execute_resume({}, lease, self.CONVERSATION_KEY)

        self.assertEqual(result["resume_state"], "performed")
        self.assertIs(
            runtime.actions.tap_chat_shortcut.call_args.kwargs["before"], before)
        self.assertIs(
            runtime.actions.confirm_chat_shortcut.call_args.kwargs["before"],
            tap_after,
        )
        self.assertEqual(runtime.actions.tap_chat_shortcut.call_count, 1)
        self.assertEqual(runtime.actions.confirm_chat_shortcut.call_count, 1)
        self.assertEqual(from_after.call_count, 2)

    def test_confirm_exchange_passes_tap_after_evidence_to_confirm(self):
        """交换确认把紧邻点击的弹窗证据作为 before 传入 confirm。"""

        runtime = _visual_runtime()
        runtime.actions = MagicMock()
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x04\x38\x00\x00\x09\x60"
        dialog_page = PageState(
            PageKind.DIALOG, "com.hpbr.bosszhipin", "ChatRoomActivity")
        chat_page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", "ChatRoomActivity")
        tap_after = RecoveryEvidence(
            page=dialog_page, ui_xml="<hierarchy/>", screenshot=png, candidates=(),
        )
        chat_after = RecoveryEvidence(
            page=chat_page, ui_xml=self._xml("请求中"), screenshot=png, candidates=(),
        )
        runtime.actions.confirm_chat_shortcut.return_value = SimpleNamespace(
            clicks=1, after=chat_after,
        )
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = SimpleNamespace(page=chat_page, ui_xml=self._xml("请求中"))
        lease = SimpleNamespace(
            decision_id=7, state="reserved", hold=object(), inflight=False,
            action_type="unread_wechat_entry",
        )
        state = {"target": {"contact": "合成联系人", "company": "合成公司"}}
        with patch.object(node, "_reserve", return_value=lease), \
                patch.object(node, "_frame_from_after_evidence", return_value=frame), \
                patch.object(unread_graph.records, "mark_graph_action_inflight"), \
                patch.object(unread_graph.records, "record_graph_action_result"):
            result = node._confirm_exchange(
                state, self.CONVERSATION_KEY, "wechat", None, None, frame,
                before_evidence=tap_after,
            )

        self.assertEqual(result["wechat_state"], "performed")
        self.assertEqual(runtime.actions.confirm_chat_shortcut.call_count, 1)
        self.assertIs(
            runtime.actions.confirm_chat_shortcut.call_args.kwargs["before"],
            tap_after,
        )


class UnreadSkipTopActionsTests(unittest.TestCase):
    """低于本机薪资底线时跳过顶部三动作的路由、计数与回复授权合同。"""

    def test_route_bypasses_top_entries_and_actions_when_skip_true(self):
        """skip_top_actions 为真时即使三入口全授权也直接进入文本回复。"""

        state = {
            "decision_saved": True, "skip_top_actions": True,
            "intent": "declined", "top_authorized": True,
        }
        for route in (unread_graph._route_after_decide, unread_graph._route_after_persist):
            with self.subTest(route=getattr(route, "__name__", str(route))):
                self.assertEqual(route(state), "reply")
        self.assertNotIn(
            unread_graph._route_after_decide(state),
            {"review_top_entries", "resume_action", "wechat_action", "phone_action"},
        )

    def test_route_keeps_joint_review_when_skip_false_or_missing(self):
        """标记为假或旧检查点缺字段时仍走联合审核与原三动作顺序。"""

        for state in (
            {"decision_saved": True, "skip_top_actions": False},
            {"decision_saved": True},
        ):
            with self.subTest(state=state):
                self.assertEqual(
                    unread_graph._route_after_decide(state), "review_top_entries")
                self.assertEqual(
                    unread_graph._route_after_persist(state), "review_top_entries")
        self.assertEqual(
            unread_graph._route_after_top_entries({"skip_top_actions": False}),
            "resume_action",
        )
        self.assertEqual(
            unread_graph._route_after_action({"skip_top_actions": False}, "resume"),
            "wechat_action",
        )

    def test_route_precedence_preserves_existing_terminals(self):
        """未保存决定、恢复请求与终态优先于跳过分支。"""

        self.assertEqual(
            unread_graph._route_after_decide(
                {"decision_saved": False, "skip_top_actions": True}),
            "finish_conversation",
        )
        self.assertEqual(
            unread_graph._route_after_decide(
                {"skip_top_actions": True, "recover_stage": "open_capture"}),
            "recover",
        )
        self.assertEqual(
            unread_graph._route_after_decide(
                {"skip_top_actions": True, "terminal": "paused"}),
            "finalize",
        )

    def test_skip_helper_honors_field_and_legacy_reason_code(self):
        """决定字段优先；旧记录用与之一并写入的原因码保守识别。"""

        self.assertTrue(unread_graph._skip_top_actions(
            {"skip_top_actions": True, "human_reason_codes": []}))
        self.assertTrue(unread_graph._skip_top_actions(
            {"human_reason_codes": ["below_salary_floor"]}))
        self.assertFalse(unread_graph._skip_top_actions(
            {"human_reason_codes": ["salary_insisted"]}))

    def _persist_decision(self, parameters, *, runtime=None, handle="handle-1",
                          prior_skip=None):
        """用假运行时执行一次串行决定落库，返回运行时与节点结果。"""

        runtime = runtime or _FakeUnreadRuntime()
        runtime.scratch[handle] = {
            "message_key": "synthetic-message",
            "parameters": parameters,
            "reply_text": "synthetic reply",
            "decision_text": "synthetic decision",
            "mode": parameters.get("response_mode", "draft"),
        }
        state = {"hr_decision_result": {"result_handle": handle}}
        if prior_skip is not None:
            state["skip_top_actions"] = prior_skip
        node = unread_graph._UnreadGraphNodes(runtime)
        with patch.object(unread_graph.records, "save_hr_decision", return_value=None):
            result = node._persist_decision(
                state, runtime.ctx, {"result": "performed"})
        return runtime, result

    def test_persist_marks_skip_and_counts_legacy_reason_once(self):
        """落库把低于底线决定写成 skip_top_actions 并计一次会话。"""

        runtime, result = self._persist_decision({
            "response_mode": "draft", "intent": "declined",
            "human_reason_codes": ["below_salary_floor"],
        })

        self.assertTrue(result["skip_top_actions"])
        self.assertTrue(result["decision_saved"])
        self.assertEqual(runtime.counts["skipped_below_floor"], 1)

    def test_persist_does_not_double_count_same_conversation(self):
        """同一会话因新入站重新判定时不再重复计数。"""

        runtime = _FakeUnreadRuntime()
        self._persist_decision(
            {"response_mode": "draft", "human_reason_codes": ["below_salary_floor"]},
            runtime=runtime, handle="handle-1",
        )
        self._persist_decision(
            {"response_mode": "draft", "human_reason_codes": ["below_salary_floor"]},
            runtime=runtime, handle="handle-2", prior_skip=True,
        )

        self.assertEqual(runtime.counts["skipped_below_floor"], 1)

    def test_persist_normal_decision_keeps_top_actions(self):
        """未被标记的决定保持 skip_top_actions 为假且不计数。"""

        runtime, result = self._persist_decision({
            "response_mode": "draft", "human_reason_codes": [],
            "skip_top_actions": False,
        })

        self.assertFalse(result["skip_top_actions"])
        self.assertEqual(runtime.counts["skipped_below_floor"], 0)

    def test_persist_collects_unique_missing_fact_keys(self):
        """落库汇总本批次唯一缺失事实键，重复键与非列表值不破坏计数。"""

        runtime = _FakeUnreadRuntime()
        self._persist_decision(
            {
                "response_mode": "draft",
                "missing_fact_keys": ["years_experience", "years_experience", "custom_metric"],
            },
            runtime=runtime, handle="handle-1",
        )
        self._persist_decision(
            {
                "response_mode": "draft",
                "missing_fact_keys": ["custom_metric", "salary_expectation"],
            },
            runtime=runtime, handle="handle-2",
        )
        self._persist_decision(
            {"response_mode": "draft", "missing_fact_keys": "not-a-list"},
            runtime=runtime, handle="handle-3",
        )

        self.assertEqual(
            runtime.pending_fact_keys,
            {"years_experience", "custom_metric", "salary_expectation"},
        )

    def _reply(
        self, *, authorize_replies, visual_review_mode="fallback",
        action_confirmation_pending=False, action_states=None, top_authorized=False,
        input_ambiguous=False, capture_target="synthetic-message",
        send_status="performed",
        previous_reply_text="synthetic reply", previous_parameters=None,
        known_draft_hashes=(), send_page=None, send_ui_xml=None,
    ):
        """在假运行时与假设备动作上执行一次回复节点，并返回实际发起的审核阶段。"""

        runtime = _FakeUnreadRuntime(
            authorize_replies=authorize_replies, visual_review_mode=visual_review_mode)
        sent = []
        send_kwargs = []
        review_stages = []

        def record_review(*args, **kwargs):
            """记录被调用的视觉审核阶段，并统一放行。"""

            review_stages.append(kwargs.get("stage"))
            return SimpleNamespace(
                route="proceed", status="passed", observation=None, reason=None)

        def read_conversation(*, expected_ref, timeout_s):
            """新合同禁止回复前重读；发送后回读由动作层独立验证。"""

            raise AssertionError("reply must not reread conversation")

        def send_text(ref, text, **kwargs):
            """记录一次发送，并在发送前触发既有的输入审核回调。"""

            sent.append(text)
            send_kwargs.append(kwargs)
            if input_ambiguous and not kwargs["before_send"]():
                raise AssertionError("synthetic input rescue rejected")
            before = kwargs.get("on_input_verified")
            if before is not None and not before():
                raise AssertionError("synthetic before_send rejected")
            result = SimpleNamespace(
                status=send_status, new_outbound_messages=int(send_status == "performed"),
                reason=None if send_status == "performed" else "send_control_unavailable",
                input_method_restore="restored",
            )
            if send_page is not None:
                result.page = send_page
            if send_ui_xml is not None:
                result.ui_xml = send_ui_xml
            return result

        runtime.actions = SimpleNamespace(
            read_conversation=read_conversation, send_text=send_text)
        runtime.profile = SimpleNamespace(
            identity=SimpleNamespace(disclosure="合成披露身份"),
        )
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = SimpleNamespace(reference="frame-synthetic")
        lease = SimpleNamespace(
            state="reserved", hold=object(), decision_id=7, inflight=False)
        state = {
            "target": {"contact": "合成联系人", "company": "合成公司"},
            "target_message_key": "synthetic-message",
            "conversation_key": "synthetic-conversation",
            "capture_key": "synthetic-capture",
            "action_confirmation_pending": action_confirmation_pending,
            "top_authorized": top_authorized,
            **(action_states or {}),
        }
        parameters = previous_parameters or {"response_mode": "draft"}
        save_decision = MagicMock(return_value=99)
        graph_records = MagicMock(return_value=None)
        with patch.object(
                unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
                patch.object(
                    unread_graph._UnreadGraphNodes, "_review", record_review), \
                patch.object(unread_nodes_reply, "_recast", lambda frame, role, caption: frame), \
                patch.object(node, "_load_saved_frame_local", return_value=frame), \
                patch.object(unread_graph.records, "load_hr_capture", return_value={
                    "target_message_key": capture_target,
                    "conversation_key": "synthetic-conversation",
                }), \
                patch.object(unread_graph.records, "previous_hr_decision", return_value={
                    "id": 1,
                    "payload": {
                        "reply_text": previous_reply_text,
                        "parameters": parameters,
                    },
                }), \
                patch.object(unread_helpers, "_disclosure_status", return_value="disclosed"), \
                patch.object(unread_graph.records, "save_hr_decision", save_decision), \
                patch.object(
                    unread_graph.records, "latest_root_graph_action", return_value=None), \
                patch.object(unread_graph.records, "reserve_hr_reply", return_value=(1, True)), \
                patch.object(
                    unread_graph.records, "reserve_graph_action", return_value=lease), \
                patch.object(
                    unread_graph.records, "record_graph_action_result", graph_records), \
                patch.object(
                    unread_graph.records, "mark_graph_action_inflight", return_value=None), \
                patch.object(unread_graph.records, "latest_hr_reply", return_value={
                    "id": 1, "action_result": "pending",
                    "operation_id": "op-synthetic",
                }), \
                patch.object(
                    unread_graph.records, "known_auto_draft_hashes",
                    return_value=tuple(known_draft_hashes)), \
                patch.object(
                    unread_graph.records, "record_hr_reply_result", return_value=None):
            result = node.reply(state)
        runtime.saved_decision = save_decision
        runtime.graph_records = graph_records
        runtime.send_kwargs = send_kwargs
        return runtime, result, sent, review_stages

    def test_reply_success_stashes_final_chat_evidence_outside_state(self):
        """发送成功后只在运行时暂存最终聊天页面/XML，节点返回状态不含原始 XML。"""

        page = PageState(
            PageKind.CHAT, "com.hpbr.bosszhipin", "ChatRoomActivity")
        xml = "<synthetic-private-chat-window/>"
        runtime, result, sent, _ = self._reply(
            authorize_replies=True, send_page=page, send_ui_xml=xml,
        )

        self.assertEqual(result["reply_state"], "sent")
        self.assertEqual(sent, ["synthetic reply"])
        self.assertEqual(
            runtime.return_to_before, ("synthetic-conversation", page, xml))
        self.assertNotIn(xml, json.dumps(result, ensure_ascii=False))

    def test_reply_passes_known_auto_draft_hashes_to_send_text(self):
        """回复节点把业务库中已核实的旧自动草稿哈希交给动作层安全替换。"""

        known = (sha256("旧自动草稿".encode("utf-8")).hexdigest(),)
        runtime, result, sent, _ = self._reply(
            authorize_replies=True, known_draft_hashes=known)
        self.assertEqual(result["reply_state"], "sent")
        self.assertEqual(runtime.send_kwargs[0]["replace_verified_draft_sha256"], known)

        runtime_default, _, _, _ = self._reply(authorize_replies=True)
        self.assertEqual(runtime_default.send_kwargs[0]["replace_verified_draft_sha256"], ())

    def test_reply_still_sends_authorized_draft_when_skipping_top_actions(self):
        """跳过顶部动作的会话仍按 --authorize-replies 发送草稿一次。"""

        runtime, result, sent, _ = self._reply(authorize_replies=True)

        self.assertEqual(result["reply_state"], "sent")
        self.assertEqual(sent, ["synthetic reply"])
        self.assertEqual(runtime.counts["replies_sent"], 1)

    def test_reply_records_without_sending_when_replies_unauthorized(self):
        """显式 --no-authorize-replies（运行时 False）只记录决定，不调用发送路径。

        默认值已改为执行，因此未发送场景现在只对应显式关闭，而不是缺省。
        """

        runtime, result, sent, _ = self._reply(authorize_replies=False)

        self.assertEqual(result["reply_state"], "not_authorized")
        self.assertTrue(result["finish_leave_open"])
        self.assertEqual(sent, [])
        self.assertEqual(runtime.counts["replies_sent"], 0)

    def test_attachment_confirmation_authorization_overrides_human_review(self):
        """附件待办按授权转换固定句，动作 unknown 仍可发送一次。"""

        runtime, result, sent, _ = self._reply(
            authorize_replies=True,
            action_confirmation_pending=True,
            action_states={"resume_state": "unknown"}, top_authorized=True,
            previous_reply_text=None,
            previous_parameters={
                "intent": "needs_human", "response_mode": "human_review",
                "human_reason_codes": ["attachment_action_requires_todo"],
                "missing_fact_keys": ["resume_status"], "used_fact_keys": [],
            },
        )

        self.assertEqual(sent, [unread_graph.ATTACHMENT_CONTACT_CONFIRMATION])
        self.assertEqual(result["reply_state"], "sent")
        self.assertEqual(result["response_mode"], "draft")
        self.assertEqual(result["intent"], "interested")
        saved = runtime.saved_decision.call_args.args[2]
        self.assertEqual(saved.parameters["response_mode"], "draft")
        self.assertEqual(saved.parameters["intent"], "interested")
        self.assertEqual(saved.parameters["human_reason_codes"], [])
        self.assertEqual(saved.parameters["missing_fact_keys"], [])
        self.assertEqual(saved.parameters["used_fact_keys"], [])

    def test_attachment_confirmation_without_authorization_keeps_human_review(self):
        """附件动作未授权时不构造固定确认句，原人工决定保持且零发送。"""

        runtime, result, sent, _ = self._reply(
            authorize_replies=True,
            action_confirmation_pending=True,
            action_states={"resume_state": "not_performed"},
            previous_reply_text=None,
            previous_parameters={
                "intent": "needs_human", "response_mode": "human_review",
                "human_reason_codes": ["attachment_action_requires_todo"],
            },
        )

        self.assertEqual(result["reply_state"], "no_reply")
        self.assertEqual(sent, [])
        runtime.saved_decision.assert_not_called()

    def test_attachment_confirmation_sends_when_decision_mode_is_none(self):
        """模型把附件请求判为 none 时，动作完成后仍只发一次固定确认句。"""

        runtime, result, sent, _ = self._reply(
            authorize_replies=True,
            action_confirmation_pending=True,
            action_states={"phone_state": "not_performed"}, top_authorized=True,
            previous_reply_text=None,
            previous_parameters={
                "intent": "needs_human", "response_mode": "none",
                "human_reason_codes": ["attachment_action_requires_todo"],
            },
        )

        self.assertEqual(sent, [unread_graph.ATTACHMENT_CONTACT_CONFIRMATION])
        self.assertEqual(result["reply_state"], "sent")

    def test_action_confirmation_requirement_accepts_none_but_not_mixed(self):
        """附件/联系方式单一原因在 none 或 human_review 下成立，混合原因不成立。"""

        base = {
            "intent": "needs_human",
            "human_reason_codes": ["attachment_action_requires_todo"],
        }
        for mode in ("none", "human_review"):
            with self.subTest(mode=mode):
                self.assertTrue(unread_graph._action_confirmation_required(
                    {**base, "response_mode": mode},
                ))
        self.assertFalse(unread_graph._action_confirmation_required({
            "intent": "needs_human", "response_mode": "none",
            "human_reason_codes": [
                "attachment_action_requires_todo", "salary_requires_human",
            ],
        }))

    def test_mixed_salary_review_is_not_overridden_by_attachment_action(self):
        """附件与薪资混合原因不满足确认覆盖条件，即使简历已发也不发固定句。"""

        runtime, result, sent, _ = self._reply(
            authorize_replies=True,
            action_confirmation_pending=False,
            action_states={"resume_state": "performed"},
            previous_reply_text=None,
            previous_parameters={
                "intent": "needs_human", "response_mode": "human_review",
                "human_reason_codes": [
                    "attachment_action_requires_todo", "salary_requires_human",
                ],
            },
        )

        self.assertEqual(result["reply_state"], "no_reply")
        self.assertEqual(sent, [])
        runtime.saved_decision.assert_not_called()


class GraphActionHoldTests(unittest.TestCase):
    """验证图动作 OS 锁的互斥、幂等释放与节点异常清理。"""

    def test_graph_action_hold_release_is_idempotent_and_unlocks(self):
        """重复释放安全，首个句柄释放后另一个进程句柄可取得锁。"""

        with tempfile.TemporaryDirectory() as temp:
            connection = sqlite3.connect(Path(temp) / "business.sqlite")
            try:
                first = records.acquire_graph_action_hold(connection, 81001)
                self.assertIsNotNone(first)
                self.assertIsNone(records.acquire_graph_action_hold(connection, 81001))

                first.release()
                first.release()

                second = records.acquire_graph_action_hold(connection, 81001)
                self.assertIsNotNone(second)
                second.release()
            finally:
                connection.close()

    def test_timed_node_releases_replaced_holds_on_normal_and_exception_exit(self):
        """节点完成或异常时清理全部当前/被替换 lease 的锁句柄。"""

        created_holds = []

        class Node(unread_nodes_actions._UnreadActionNodes):
            @unread_helpers._timed("synthetic")
            def run(self, state):
                """取得两个替代 lease 后返回或抛错，覆盖节点 finally。"""

                for decision_id in (1, 2):
                    hold = MagicMock()
                    created_holds.append(hold)
                    self._track_graph_action_lease(SimpleNamespace(
                        hold=hold, decision_id=decision_id))
                if state["fail"]:
                    raise RuntimeError("synthetic node failure")
                return {"result": "ok"}

        runtime = SimpleNamespace(record_phase=MagicMock())
        node = Node(runtime)
        node.run({"fail": False})
        self.assertEqual(node._graph_action_holds, [])
        for hold in created_holds:
            hold.release.assert_called_once_with()

        created_holds.clear()
        node = Node(runtime)
        with self.assertRaisesRegex(RuntimeError, "synthetic node failure"):
            node.run({"fail": True})
        self.assertEqual(node._graph_action_holds, [])
        for hold in created_holds:
            hold.release.assert_called_once_with()
        self.assertEqual(runtime.record_phase.call_count, 2)


class UnreadTopActionsSettledTests(unittest.TestCase):
    """验证同一会话五种顶部动作全 performed 时跳过顶部分支，直接进入回复。"""

    CONVERSATION_KEY = "boss:contact:synthetic-settled"
    TOP_TYPES = (
        "unread_resume", "unread_wechat_entry", "unread_wechat_confirm",
        "unread_phone_entry", "unread_phone_confirm",
    )

    def _ctx(self, *operation_ids):
        """建立内存业务库与对应的 unread_hr operation 记录。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            for operation_id in operation_ids:
                insert_model(connection, OperationRecord(
                    operation_id=operation_id,
                    platform="boss",
                    workflow_id=records.HR_WORKFLOW_ID,
                    started_at="2026-12-13T00:00:00+08:00",
                ))
        return RunContext(
            connection=connection, operation_id=operation_ids[0], max_seconds=60)

    def _insert_action(
        self, ctx, action_type, state, *, operation_id=None,
        subject_type="conversation", subject_key=None, decision_value=None,
    ):
        """直接写入一行合成 graph_action 记录，避免预留动作的 OS 文件锁。"""

        now = "2026-12-13T00:00:00+08:00"
        key = subject_key or self.CONVERSATION_KEY
        if decision_value is None:
            decision_value = json.dumps({
                "version": 1, "state": state, "action_type": action_type,
                "subject_type": subject_type, "subject_key": key, "transitions": [],
            })
        insert_model(ctx.connection, WorkflowDecisionRecord(
            operation_id=operation_id or ctx.operation_id,
            workflow_id=records.HR_WORKFLOW_ID,
            decision_type=records.GRAPH_ACTION_DECISION,
            subject_type=subject_type,
            subject_key=key,
            decision_value=decision_value,
            authorized=False,
            authorization_source="none",
            authorization_note="synthetic",
            action_taken=state == "performed",
            action_result=state,
            created_at=now,
            updated_at=now,
        ))

    def _settled_ctx(self, operation_id="op-settled", **overrides):
        """按覆盖表写入五种顶部动作记录；值为 None 表示该类型缺失。"""

        ctx = self._ctx(operation_id)
        with transaction(ctx.connection):
            for action_type in self.TOP_TYPES:
                state = overrides.get(action_type, "performed")
                if state is None:
                    continue
                self._insert_action(ctx, action_type, state, operation_id=operation_id)
        return ctx

    def _runtime(self, ctx, *, actions=None, visual=None):
        """装配真实运行时并指向给定业务库连接。"""

        runtime = _visual_runtime(actions=actions, visual=visual)
        runtime.ctx = ctx
        return runtime

    def _state(self, **overrides):
        """构造已采集且已授权顶部动作的合成图状态。"""

        state = {
            "capture_result": "performed",
            "top_authorized": True,
            "page_kind": "chat",
            "capture_key": "cap-1",
            "conversation_key": self.CONVERSATION_KEY,
            "target": {"contact": "合成联系人", "company": "合成公司"},
        }
        state.update(overrides)
        return state

    def test_latest_graph_action_states_keeps_newest_per_action_type(self):
        """跨 operation 只取每个动作类型的最新状态；坏 JSON/缺字段行跳过。"""

        ctx = self._ctx("op-old", "op-new")
        with transaction(ctx.connection):
            self._insert_action(ctx, "unread_resume", "performed", operation_id="op-old")
            self._insert_action(ctx, "unread_resume", "not_performed", operation_id="op-new")
            self._insert_action(ctx, "unread_wechat_entry", "performed")
            self._insert_action(
                ctx, "unread_wechat_entry", "performed", decision_value="{not-json")
            self._insert_action(
                ctx, "unread_phone_entry", "performed",
                decision_value=json.dumps({"version": 1, "state": "performed"}))
            self._insert_action(ctx, "unread_resume", "performed", subject_type="message")
            self._insert_action(ctx, "unread_resume", "performed", subject_key="other")

        states = records.latest_graph_action_states(
            ctx.connection,
            workflow_id=records.HR_WORKFLOW_ID,
            subject_type="conversation",
            subject_key=self.CONVERSATION_KEY,
        )

        self.assertEqual(states, {
            "unread_resume": "not_performed",
            "unread_wechat_entry": "performed",
        })
        with self.assertRaises(records.RecordError):
            records.latest_graph_action_states(
                ctx.connection, workflow_id=records.HR_WORKFLOW_ID,
                subject_type="operation", subject_key=self.CONVERSATION_KEY,
            )

    def test_settled_serial_review_returns_without_frame_or_model(self):
        """五种记录全 performed：串行节点零帧零模型返回 settled 并路由到回复。"""

        ctx = self._settled_ctx()
        actions, calls = _no_device_actions()
        visual = SimpleNamespace(
            sequence=0,
            load_frame=lambda *a, **k: self.fail("settled must not load frames"),
            save=lambda *a, **k: self.fail("settled must not save evidence"),
        )
        node = unread_graph._UnreadGraphNodes(self._runtime(ctx, actions=actions, visual=visual))
        state = self._state()

        with patch.object(
            unread_nodes_actions, "run_top_entry_review",
            side_effect=AssertionError("settled must not call the model"),
        ):
            result = node.review_top_entries(state)
            prefetch = node._decision_prefetch(
                ctx, {"result": "needs_review",
                      "conversation_key": self.CONVERSATION_KEY})
            unauthorized = node.review_top_entries({**state, "top_authorized": False})

        self.assertEqual(result, {
            "stage": "top_entries",
            "top_actions_settled": True,
            "top_entry_result": {
                "evidence_ref": None, "page": "chat",
                "entries": {
                    "resume": "requested", "wechat": "requested", "phone": "requested",
                },
                "source": "records",
            },
        })
        self.assertEqual(unread_graph._route_after_top_entries({**state, **result}), "reply")
        self.assertEqual(unread_graph._route_after_reply(result), "finish_conversation")
        self.assertIs(prefetch["top_actions_settled"], True)
        self.assertEqual(unauthorized, {"stage": "top_entries", "top_entry_result": None})
        self.assertEqual(sum(calls.values()), 0)

    def test_parallel_settled_prefetch_skips_frame_and_model(self):
        """并行分支只读 scratch 标记；缺标记/False 或未授权保持原 deferred 行为。"""

        actions, calls = _no_device_actions()

        def missing_frame(*_a, **_k):
            raise OSError("synthetic saved frame missing")

        visual = SimpleNamespace(
            sequence=0, load_frame=missing_frame, save=lambda *a, **k: "ref")
        runtime = _visual_runtime(actions=actions, visual=visual)
        node = unread_graph._UnreadGraphNodes(runtime)
        state = self._state(capture_frame_ref="frame-missing")

        with patch.object(
            unread_nodes_actions, "run_top_entry_review",
            side_effect=AssertionError("settled must not call the model"),
        ):
            handle = runtime.put_scratch(
                {"capture": {}, "decision_prefetch": {"top_actions_settled": True}})
            settled = node.review_top_entries_parallel({**state, "capture_handle": handle})
            unauthorized = node.review_top_entries_parallel(
                {**state, "capture_handle": handle, "top_authorized": False})
            deferred_results = []
            for prefetch in (None, {"top_actions_settled": False}):
                handle = runtime.put_scratch(
                    {"capture": {}, "decision_prefetch": prefetch})
                deferred_results.append(node.review_top_entries_parallel(
                    {**state, "capture_handle": handle}))

        self.assertEqual(settled, {"stage": "top_entries", "top_actions_settled": True})
        self.assertTrue(unauthorized["top_entry_parallel_deferred"])
        for deferred in deferred_results:
            self.assertTrue(deferred["top_entry_parallel_deferred"])
        self.assertEqual(sum(calls.values()), 0)

    def test_non_terminal_action_records_keep_joint_review(self):
        """not_performed、缺失确认记录与 unknown 都不算 settled，仍走联合审核。"""

        scenarios = {
            "not_performed": {"unread_resume": "not_performed"},
            "missing_confirm": {"unread_wechat_confirm": None},
            "unknown": {"unread_phone_entry": "unknown"},
        }
        for label, overrides in scenarios.items():
            with self.subTest(label=label):
                ctx = self._settled_ctx(f"op-{label}", **overrides)
                actions, calls = _no_device_actions()
                node = unread_graph._UnreadGraphNodes(
                    self._runtime(ctx, actions=actions))
                state = self._state()
                with patch.object(
                        node, "_reuse_or_capture_chat_frame", return_value=_fake_frame()), \
                        patch.object(
                            node, "_run_top_entry_review",
                            return_value={"stage": "top_entries"}):
                    result = node.review_top_entries(state)

                self.assertNotIn("top_actions_settled", result)
                self.assertEqual(
                    unread_graph._route_after_top_entries({**state, **result}),
                    "resume_action",
                )
                self.assertEqual(sum(calls.values()), 0)

    def test_settled_route_keeps_terminal_recover_precedence_and_graph_edge(self):
        """终态/恢复优先于 settled；显式 False 或旧检查点缺字段仍走首个动作。"""

        settled = {"top_actions_settled": True}
        self.assertEqual(
            unread_graph._route_after_top_entries({**settled, "terminal": "paused"}),
            "finalize",
        )
        self.assertEqual(
            unread_graph._route_after_top_entries(
                {**settled, "recover_stage": "review_top_entries"}),
            "recover",
        )
        self.assertEqual(unread_graph._route_after_top_entries(settled), "reply")
        for state in ({"top_actions_settled": False}, {}):
            with self.subTest(state=state):
                self.assertEqual(
                    unread_graph._route_after_top_entries(state), "resume_action")

        graph = unread_graph.build_unread_graph(_visual_runtime(), None)
        edges = {(edge.source, edge.target) for edge in graph.get_graph().edges}
        self.assertIn(("review_top_entries", "reply"), edges)


class _FakeRejectedRuntime:
    """明确拒绝删除节点的最小假运行时：提供计数、动作、恢复与断点替身。"""

    def __init__(self, *, authorize_delete_rejected: bool = True, recover=None):
        """建立独立计数、动作占位、恢复替身与本进程结果存储。"""

        self.ctx = RunContext(connection=None, operation_id="op-rejected", max_seconds=120)
        self.counts = unread_graph._base_counts()
        self.checkpoint = SimpleNamespace(update=lambda *args, **kwargs: None)
        self.authorize_replies = False
        self.authorize_delete_rejected = authorize_delete_rejected
        self.authorize_actions = {"resume": False, "wechat": False, "phone": False}
        self.keyboard_package = "synthetic.ime"
        self.scratch = {}
        self.recovery = {"attempts": 0, "events": []}
        self.actions = SimpleNamespace()
        self.ui_recovery = SimpleNamespace(
            evidence_count=0,
            evidence_root=Path("synthetic-evidence"),
            recover=recover or (lambda **kwargs: RecoveryOutcome("paused", None, "no_recovery")),
        )

    def owner_ctx(self, state):
        """本次运行的根 operation 上下文即可，不再重定向。"""

        return self.ctx

    def get_scratch(self, handle):
        """按句柄取回本进程暂存的私有结果。"""

        return self.scratch.get(handle) if isinstance(handle, str) else None

    def put_scratch(self, value):
        """沿用真实运行时的随机句柄格式保存本次列表。"""

        handle = unread_graph.secrets.token_hex(16)
        self.scratch[handle] = value
        return handle

    def drop_scratch(self, handle):
        """删除已消费的私有结果句柄。"""

        if isinstance(handle, str):
            self.scratch.pop(handle, None)

    def drop_top_entries(self, conversation_key):
        """联合审核缓存在本测试替身中为空操作。"""

        return None

    def record_phase(self, *args, **kwargs):
        """节点计时在本测试中无意义。"""

        return None


class UnreadRejectedDeleteTests(unittest.TestCase):
    """明确拒绝后手机端删除的路由、审计、计数与有界恢复合同。"""

    REF = ConversationRef(contact="合成联系人", company="合成公司")

    def _runtime(self, *, authorize=True, recover=None):
        """建立带删除授权与恢复替身的假运行时。"""

        return _FakeRejectedRuntime(
            authorize_delete_rejected=authorize, recover=recover)

    def _state(self, ref=None):
        """构造已保存拒绝决定的图状态。"""

        ref = ref or self.REF
        return {
            "target": {"contact": ref.contact, "company": ref.company},
            "conversation_key": "boss:contact:synthetic",
            "target_message_key": "msg-1",
            "pending_decision_id": 1,
            "capture_key": "cap-1",
        }

    def _listing(self, *refs, filter_active=True):
        """构造只含目标行、筛选状态已知的合成列表视口。"""

        return ListPage(
            items=tuple(ConversationSummary(ref=ref) for ref in refs),
            filter_active=filter_active,
            page=PageState(PageKind.MESSAGES), ui_xml="<synthetic-private-list/>",
        )

    def _execute(
        self, runtime, state, *, list_returns=None, delete_results=(),
        audit_error=False, return_pages=None, list_errors=None,
    ):
        """执行一次拒绝删除节点，返回结果、审计调用与删除调用。"""

        audits = []
        events = []

        def fake_audit(
            ctx, *, conversation_key, result, authorized, attempt=1,
            device_operation_id=None, evidence_ref=None, reason=None,
        ):
            """记录一次审计调用并返回递增行号。"""

            events.append(("audit", result, attempt, reason))
            audit_number = sum(event[0] == "audit" for event in events)
            if audit_error is True or audit_error == audit_number:
                raise records.RecordError("synthetic_audit_failure")
            if reason == "delete_inflight":
                return len(events)
            audits.append({
                "conversation_key": conversation_key, "result": result,
                "authorized": authorized, "attempt": attempt,
                "device_operation_id": device_operation_id,
                "evidence_ref": evidence_ref, "reason": reason,
            })
            return len(audits)

        def fake_finish(self, ctx, decision_id, result, *, attempt,
                        device_operation_id=None, evidence_ref=None, reason=None):
            """记录预留核销顺序，按指定审计序号模拟终态写失败。"""

            events.append(("audit", result, attempt, reason))
            audit_number = sum(event[0] == "audit" for event in events)
            if audit_error is True or audit_error == audit_number:
                return False
            audits.append({
                "conversation_key": "boss:contact:synthetic", "result": result,
                "authorized": True, "attempt": attempt,
                "device_operation_id": device_operation_id,
                "evidence_ref": evidence_ref, "reason": reason,
            })
            return True

        delete_calls = []

        def fake_delete(ref, *, timeout_s, before=None):
            """按测试给定的结果序列返回一次删除结果。"""

            delete_calls.append(before)
            events.append(("delete", len(delete_calls)))
            return delete_results[len(delete_calls) - 1]

        pages = list(return_pages) if return_pages is not None else [
            PageState(kind=PageKind.MESSAGES), PageState(kind=PageKind.MESSAGES),
        ]

        def fake_return_to(target, *, timeout_s):
            """按调用顺序模拟删除前导航与 unknown 后只读返回。"""

            return pages.pop(0) if len(pages) > 1 else pages[0]

        runtime.actions = SimpleNamespace(
            return_to=fake_return_to, delete_conversation=fake_delete,
        )
        listings = list(list_returns) if list_returns is not None else [
            self._listing(self.REF)
        ]
        errors = list(list_errors or [])

        def fake_read(*args, **kwargs):
            """按调用次序返回预先给定的列表视口，耗尽后复用最后一个。"""

            if errors:
                error = errors.pop(0)
                if error is not None:
                    raise error
            if not listings:
                raise AssertionError("unexpected read_conversation_list")
            return listings.pop(0) if len(listings) > 1 else listings[0]

        node = unread_graph._UnreadGraphNodes(runtime)
        with patch.object(unread_nodes_exit, "_read_message_list", side_effect=fake_read), \
                patch.object(unread_graph.records, "save_rejected_delete", side_effect=fake_audit), \
                patch.object(
                    unread_nodes_exit._UnreadExitNodes,
                    "_finish_rejected_delete_reservation", fake_finish,
                ), \
                patch.object(unread_graph.records, "load_hr_capture", return_value={}), \
                patch.object(unread_graph.records, "finish_unread_discovery", return_value=None), \
                patch.object(
                    unread_graph._UnreadGraphNodes, "_save_rejected_delete_evidence",
                    lambda self, stage: "ev-ref",
                ):
            result = node.rejected_delete(state)
        self.last_events = events
        return result, audits, delete_calls

    def test_not_authorized_records_audit_without_delete(self):
        """显式 --no-authorize-delete-rejected 时零删除，只记 not_authorized 并回落。

        删除默认已开启，因此未删除路径现在只对应显式关闭，而不是缺省。
        """

        runtime = self._runtime(authorize=False)
        result, audits, delete_calls = self._execute(
            runtime, self._state(), list_returns=[])

        self.assertEqual(delete_calls, [])
        self.assertEqual([item["result"] for item in audits], ["not_authorized"])
        self.assertFalse(audits[0]["authorized"])
        self.assertEqual(runtime.counts["rejected_delete_not_authorized"], 1)
        self.assertFalse(result["rejected_delete_continue"])
        self.assertEqual(unread_graph._route_after_rejected_delete(result), "reply")

    def test_authorized_unique_hit_deletes_once_and_continues(self):
        """唯一命中时删除一次、计 rejected_deleted 并继续后续会话。"""

        runtime = self._runtime()
        result, audits, delete_calls = self._execute(
            runtime, self._state(),
            delete_results=[SimpleNamespace(
                status="deleted", reason=None, effect_may_have_occurred=False)],
        )

        self.assertEqual(len(delete_calls), 1)
        self.assertEqual([item["result"] for item in audits], ["performed"])
        self.assertEqual(self.last_events[:2], [
            ("audit", "unknown", 1, "delete_inflight"), ("delete", 1),
        ])
        self.assertTrue(audits[0]["authorized"])
        self.assertEqual(runtime.counts["rejected_deleted"], 1)
        self.assertTrue(result["rejected_delete_continue"])
        self.assertEqual(result["stage"], "rejected_deleted")
        self.assertIn(unread_graph._identity_key(self.REF), result["handled"])
        self.assertEqual(unread_graph._route_after_rejected_delete(result), "scan_list")
        self.assertIsNone(result.get("restore_filter_listing_handle"))
        self.assertEqual(runtime.scratch, {})

    def test_identity_ambiguous_or_missing_skips_without_delete(self):
        """身份歧义或缺失时零删除，记 skipped 审计并继续后续会话。"""

        cases = (
            ("ambiguous", self.REF, [self.REF, self.REF], True),
            ("absent", self.REF, [], True),
            ("filter_unknown", self.REF, [self.REF], None),
            ("missing", ConversationRef(contact=None, company=None), [self.REF], True),
        )
        for name, ref, rows, active in cases:
            with self.subTest(name=name):
                runtime = self._runtime()
                listing = self._listing(*rows, filter_active=active)
                result, audits, delete_calls = self._execute(
                    runtime, self._state(ref),
                    list_returns=[listing],
                )

                self.assertEqual(delete_calls, [])
                self.assertEqual(
                    [item["result"] for item in audits],
                    ["skipped_identity_unresolved"],
                )
                self.assertEqual(runtime.counts["rejected_delete_skipped"], 1)
                self.assertTrue(result["rejected_delete_continue"])
                handle = result.get("restore_filter_listing_handle")
                if name == "missing":
                    self.assertIsNone(handle)
                else:
                    self.assertIs(runtime.get_scratch(handle), listing)
                self.assertNotIn(listing.ui_xml, json.dumps(result))
                self.assertEqual(audits[0]["reason"],
                                 "filter_state_unknown" if name == "filter_unknown" else "identity_unresolved")

    def test_not_performed_recovers_and_retries_once_then_deletes(self):
        """无副作用失败保存证据、有界恢复后最多再删一次并成功继续。"""

        recover_calls = []

        def recover(**kwargs):
            """记录恢复调用并返回已回到消息列表。"""

            recover_calls.append(kwargs)
            return RecoveryOutcome("recovered", PageState(kind=PageKind.MESSAGES), None)

        runtime = self._runtime(recover=recover)
        result, audits, delete_calls = self._execute(
            runtime, self._state(),
            delete_results=[
                SimpleNamespace(
                    status="not_performed", reason="target_unavailable",
                    effect_may_have_occurred=False),
                SimpleNamespace(
                    status="deleted", reason=None, effect_may_have_occurred=False),
            ],
        )

        self.assertEqual(len(recover_calls), 1)
        self.assertEqual(len(delete_calls), 2)
        self.assertEqual(
            [(item["result"], item["attempt"]) for item in audits],
            [("not_performed", 1), ("performed", 2)],
        )
        self.assertEqual(
            self.last_events,
            [("audit", "unknown", 1, "delete_inflight"), ("delete", 1),
             ("audit", "not_performed", 1, "target_unavailable"),
             ("audit", "unknown", 2, "delete_inflight"), ("delete", 2),
             ("audit", "performed", 2, None)],
        )
        self.assertEqual(runtime.counts["rejected_deleted"], 1)
        self.assertEqual(runtime.counts["rejected_delete_not_performed"], 0)
        self.assertTrue(result["rejected_delete_continue"])
        self.assertIsNone(result.get("restore_filter_listing_handle"))
        self.assertEqual(runtime.scratch, {})

    def test_rejected_listing_restore_reuses_only_without_delete(self):
        """跳过后恢复仅新读取消结果；删除已派发或前台变化仍完整重读，点击一次。"""

        from actions.boss import messages
        from actions.device import ForegroundApp
        from actions.device.trace import TraceContext
        from tests.test_boss_messages import _FakeDevice, _actions, _messages_xml

        for case in ("filter_unknown", "ambiguous", "performed", "not_performed", "activity", "package"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as log_dir:
                trace = TraceContext.create("rejected-restore", log_dir=log_dir)
                device = _FakeDevice(trace, [_messages_xml(filter_active=True), _messages_xml()])
                actions = _actions(device)
                listing = messages.parse_conversation_list(
                    PageState(PageKind.MESSAGES, actions.boss_package, ".MainActivity"),
                    _messages_xml(filter_active=True),
                )
                ref = listing.items[0].ref
                if case == "filter_unknown":
                    listing = replace(listing, filter_active=None)
                elif case != "performed" and case != "not_performed":
                    listing = replace(listing, items=listing.items + (listing.items[0],))
                runtime = self._runtime()
                runtime.settings = replace(Settings(), visual_review_mode="fallback")
                state = {**self._state(ref), "filter_touched": True, "original_filter_active": False}
                deletes = [SimpleNamespace(
                    status="deleted" if case == "performed" else "not_performed",
                    reason=None, effect_may_have_occurred=False,
                )] if case in {"performed", "not_performed"} else []
                result, audits, delete_calls = self._execute(
                    runtime, state, list_returns=[listing], delete_results=deletes,
                )
                state.update(result)
                self.assertEqual(len(delete_calls), int(case in {"performed", "not_performed"}))
                self.assertEqual(runtime.get_scratch(state.get("restore_filter_listing_handle")) is listing,
                                 case not in {"performed", "not_performed"})
                runtime.actions = actions
                fresh = ForegroundApp(actions.boss_package, ".MainActivity")
                first = ForegroundApp("synthetic.other" if case == "package" else actions.boss_package,
                                      ".OtherActivity" if case == "activity" else ".MainActivity")
                with patch.object(device, "get_foreground_app", side_effect=[first, fresh, fresh]), \
                        patch.object(messages, "_read_list_snapshot", wraps=messages._read_list_snapshot) as reads:
                    restored = unread_graph._UnreadGraphNodes(runtime).restore_filter(state)
                expected_reads = 1 if case in {"filter_unknown", "ambiguous"} else 2
                self.assertEqual(reads.call_count, expected_reads)
                self.assertEqual(device.dump_count, expected_reads)
                self.assertEqual([c[0] for c in device.calls].count("screenshot"), expected_reads - 1)
                self.assertEqual([c[0] for c in device.calls].count("tap"), 1)
                self.assertEqual(restored["stage"], "filter_restored")
                self.assertFalse(restored["current_filter_active"])
                self.assertIsNone(restored["restore_filter_listing_handle"])
                self.assertEqual(runtime.scratch, {})

    def test_not_performed_recovery_failure_stops_without_second_delete(self):
        """恢复未通过（如模型选到删除类候选被拒）时不再派发第二次删除。"""

        def recover(**kwargs):
            """模拟程序拒绝删除类恢复计划后暂停。"""

            return RecoveryOutcome(
                "paused", PageState(kind=PageKind.DIALOG),
                "recovery_semantics_unsupported")

        runtime = self._runtime(recover=recover)
        result, audits, delete_calls = self._execute(
            runtime, self._state(),
            delete_results=[SimpleNamespace(
                status="not_performed", reason="blocking_dialog",
                effect_may_have_occurred=False)],
        )

        self.assertEqual(len(delete_calls), 1)
        self.assertEqual(
            [(item["result"], item["attempt"]) for item in audits],
            [("not_performed", 1)],
        )
        self.assertEqual(runtime.counts["rejected_delete_not_performed"], 1)
        self.assertEqual(result["terminal"], "paused")
        self.assertEqual(unread_graph._route_after_rejected_delete(result), "finalize")
        self.assertIsNone(result.get("restore_filter_listing_handle"))
        self.assertEqual(runtime.scratch, {})

    def test_second_attempt_failure_stops_without_third(self):
        """恢复后第二次仍失败即停止，不产生第三次删除。"""

        def recover(**kwargs):
            """返回已回到消息列表。"""

            return RecoveryOutcome("recovered", PageState(kind=PageKind.MESSAGES), None)

        runtime = self._runtime(recover=recover)
        failed = SimpleNamespace(
            status="not_performed", reason="target_unavailable",
            effect_may_have_occurred=False)
        result, audits, delete_calls = self._execute(
            runtime, self._state(), delete_results=[failed, failed])

        self.assertEqual(len(delete_calls), 2)
        self.assertEqual(
            [(item["result"], item["attempt"]) for item in audits],
            [("not_performed", 1), ("not_performed", 2)],
        )
        self.assertEqual(runtime.counts["rejected_delete_not_performed"], 1)
        self.assertEqual(result["terminal"], "paused")
        self.assertIsNone(result.get("restore_filter_listing_handle"))
        self.assertEqual(runtime.scratch, {})

    def test_unknown_returns_to_readable_list_without_retry(self):
        """unknown 保留待核对现场，列表可读时继续且不重试。"""

        runtime = self._runtime()
        result, audits, delete_calls = self._execute(
            runtime, self._state(),
            delete_results=[SimpleNamespace(
                status="unknown", reason="delete_unknown",
                effect_may_have_occurred=True)],
        )

        self.assertEqual(len(delete_calls), 1)
        self.assertEqual([item["result"] for item in audits], ["unknown"])
        self.assertEqual(runtime.counts["rejected_delete_unknown"], 1)
        self.assertTrue(result["rejected_delete_continue"])
        self.assertTrue(result["preserve_pending"])
        self.assertEqual(unread_graph._route_after_rejected_delete(result), "scan_list")

    def test_unknown_pauses_when_returned_page_or_list_is_unreadable(self):
        """unknown 后页面、列表或筛选无法核实时暂停，且绝不派发第二次删除。"""

        unknown = SimpleNamespace(
            status="unknown", reason="delete_unknown", effect_may_have_occurred=True)
        cases = (
            ("page", [PageState(kind=PageKind.MESSAGES), PageState(kind=PageKind.CHAT)],
             None, [self._listing(self.REF)], "rejected_delete_unknown_page_unconfirmed"),
            ("list_error", None, [None, RuntimeError("synthetic read failure")],
             [self._listing(self.REF)], "rejected_delete_unknown_list_unavailable"),
            ("filter_unknown", None, None,
             [self._listing(self.REF), self._listing(self.REF, filter_active=None)],
             "rejected_delete_unknown_filter_unconfirmed"),
        )
        for name, pages, errors, listings, expected_reason in cases:
            with self.subTest(case=name):
                runtime = self._runtime()
                result, audits, delete_calls = self._execute(
                    runtime, self._state(), delete_results=[unknown],
                    return_pages=pages, list_errors=errors, list_returns=listings,
                )
                self.assertEqual(result["terminal"], "paused")
                self.assertEqual(result["pause_reason"], expected_reason)
                self.assertEqual(len(delete_calls), 1)
                self.assertEqual([item["result"] for item in audits], ["unknown"])

    def test_audit_failure_stops_before_retry(self):
        """动作前预留审计失败时不调用删除。"""

        recover_calls = []

        def recover(**kwargs):
            """不应被调用的恢复替身。"""

            recover_calls.append(kwargs)
            return RecoveryOutcome("recovered", PageState(kind=PageKind.MESSAGES), None)

        runtime = self._runtime(recover=recover)
        result, audits, delete_calls = self._execute(
            runtime, self._state(), audit_error=True,
            delete_results=[SimpleNamespace(
                status="not_performed", reason="target_unavailable",
                effect_may_have_occurred=False)],
        )

        self.assertEqual(len(delete_calls), 0)
        self.assertEqual(audits, [])
        self.assertEqual(recover_calls, [])
        self.assertEqual(runtime.counts["rejected_delete_not_performed"], 0)
        self.assertEqual(result["terminal"], "paused")

    def test_terminal_audit_failure_keeps_inflight_and_recovery_never_redeletes(self):
        """动作已返回但终态审计失败时保留 inflight，后续恢复不再调用删除。"""

        runtime = self._runtime()
        result, audits, delete_calls = self._execute(
            runtime, self._state(), audit_error=2,
            delete_results=[SimpleNamespace(
                status="deleted", reason=None, effect_may_have_occurred=False)],
        )
        self.assertEqual(len(delete_calls), 1)
        self.assertEqual(audits, [])
        self.assertEqual(result["pause_reason"], "rejected_delete_audit_failed")

        runtime = self._runtime()
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.execute(
            "CREATE TABLE workflow_decisions (id INTEGER PRIMARY KEY, workflow_id TEXT, "
            "decision_type TEXT, subject_key TEXT, decision_value TEXT)"
        )
        connection.execute(
            "INSERT INTO workflow_decisions (workflow_id, decision_type, subject_key, decision_value) "
            "VALUES (?, ?, ?, ?)",
            (unread_graph.UNREAD_GRAPH_WORKFLOW_ID, "rejected_delete",
             "boss:contact:synthetic", json.dumps({"reason": "delete_inflight"})),
        )
        runtime.ctx.connection = connection
        result, _audits, delete_calls = self._execute(runtime, self._state(), delete_results=[])
        self.assertEqual(delete_calls, [])
        self.assertEqual(result["pause_reason"], "rejected_delete_inflight_review_required")
        connection.close()

    def test_non_rejected_intents_never_route_to_delete(self):
        """非拒绝意图即使已保存决定也永不进入删除分支。"""

        for intent in ("interested", "needs_human", "uncertain", "declined"):
            with self.subTest(intent=intent):
                route = unread_graph._route_after_decide({
                    "decision_saved": True, "intent": intent,
                })
                self.assertNotEqual(route, "rejected_delete")
        self.assertEqual(
            unread_graph._route_after_decide(
                {"decision_saved": True, "intent": "rejected"}),
            "rejected_delete",
        )

    def test_recovery_planner_refuses_delete_candidate(self):
        """恢复计划即使选中“删除”类候选，程序也按非关闭语义拒绝点击。"""

        evidence = RecoveryEvidence(
            page=PageState(kind=PageKind.DIALOG),
            ui_xml="<hierarchy/>", screenshot=b"", candidates=(),
        )
        delete_candidate = ClickableCandidate(
            candidate_id="cand_delete", label="删除", bounds=(0, 0, 10, 10),
            ambiguous=False,
        )
        plan = UiRecoveryPlan(
            anomaly="blocking_dialog", candidate_id="cand_delete",
            recovery_intent="dismiss_dialog",
        )
        recovery = UnreadRecovery(
            ctx=SimpleNamespace(remaining_seconds=lambda: 30.0, operation_id="op"),
            actions=SimpleNamespace(),
            settings=SimpleNamespace(),
            checkpoint=SimpleNamespace(state={}, update=lambda *args, **kwargs: None),
            evidence_root=Path("synthetic-evidence"),
        )
        with patch.object(
                unread_recovery, "dialog_candidates", return_value=(delete_candidate,)), \
                patch.object(
                    unread_recovery, "request_json",
                    return_value=JsonCallResult(value=plan)), \
                patch.object(
                    unread_recovery, "validate_prompt_file",
                    return_value=SimpleNamespace(valid=True, version="v1", text="p")):
            result = recovery._model_plan(evidence, PageKind.MESSAGES)

        self.assertEqual(result, (None, "model", "recovery_semantics_unsupported"))


class DeviceRecoveryPlanTests(unittest.TestCase):
    """验证设备失败恢复模型只能选程序允许的无破坏动作。"""

    def _recovery(self):
        """构造不触碰设备、模型或持久化资源的恢复编排器。"""

        return UnreadRecovery(
            ctx=SimpleNamespace(remaining_seconds=lambda: 30.0, operation_id="synthetic-op"),
            actions=SimpleNamespace(), settings=SimpleNamespace(),
            checkpoint=SimpleNamespace(state={}, update=lambda *args, **kwargs: None),
            evidence_root=Path("synthetic-evidence"),
        )

    def test_retry_action_is_accepted_from_allowlist(self):
        """只有本次请求白名单中的重读动作会被接受。"""

        recovery = self._recovery()
        evidence = RecoveryEvidence(
            page=PageState(kind=PageKind.MESSAGES), ui_xml="<hierarchy/>",
            screenshot=b"", candidates=(),
        )
        with patch.object(unread_recovery, "request_json",
                          return_value=JsonCallResult(value={"action": "retry_same"})), \
                patch.object(unread_recovery, "validate_prompt_file",
                             return_value=SimpleNamespace(valid=True, version="v1", text="p")):
            self.assertEqual(
                recovery.device_failure_plan(evidence, stage="scan_list", reason="timeout"),
                ("retry_same", None),
            )

    def test_send_or_delete_plan_is_rejected(self):
        """发送或删除类模型输出不能通过受限恢复合同。"""

        recovery = self._recovery()
        evidence = RecoveryEvidence(
            page=PageState(kind=PageKind.MESSAGES), ui_xml="<hierarchy/>",
            screenshot=b"", candidates=(),
        )
        with patch.object(unread_recovery, "request_json",
                          return_value=JsonCallResult(value={"action": "delete"})), \
                patch.object(unread_recovery, "validate_prompt_file",
                             return_value=SimpleNamespace(valid=True, version="v1", text="p")):
            action, reason = recovery.device_failure_plan(
                evidence, stage="scan_list", reason="timeout",
            )
        self.assertIsNone(action)
        self.assertEqual(reason, "recovery_plan_rejected")


class UnreadResumeAbandonTests(unittest.TestCase):
    """旧 pending 发现无法定位时应放弃并继续新扫描，而不是整批永久暂停。"""

    def _runtime(self):
        """构造只需计数、断点与运行上下文的最小图运行时替身。"""

        stages = []

        class _Checkpoint:
            def update(self, stage, **fields):
                stages.append(stage)

        runtime = SimpleNamespace(
            ctx=RunContext(connection=object(), operation_id="unread-current", max_seconds=60),
            counts={"resume_abandoned": 0},
            checkpoint=_Checkpoint(),
            actions=SimpleNamespace(),
            ui_recovery=SimpleNamespace(begin_target=lambda ref: None),
        )
        return runtime, stages

    def _pending(self):
        """构造一条旧 operation 下的 pending 发现记录。"""

        return {
            "decision_id": 7,
            "operation_id": "unread-old",
            "action_result": "pending",
            "subject_key": "obs-1",
            "decision_value": "{}",
        }

    def _run(self, runtime, error, *, finish_error=False):
        """执行一次 resume_pending，返回结果与收尾调用替身。"""

        node = unread_graph._UnreadGraphNodes(runtime)
        state = {"pending_decision_id": 7, "entry_mode": "resume"}
        finish = MagicMock(
            side_effect=records.RecordError("synthetic") if finish_error else None)
        with patch.object(
            unread_graph.records, "unresolved_unread_discoveries",
            return_value=[self._pending()],
        ), patch.object(unread_nodes_capture, "_pending_target", return_value=None), \
                patch.object(unread_nodes_capture, "begin_resume_unread", side_effect=error), \
                patch.object(unread_graph.records, "finish_unread_discovery", finish):
            result = node.resume_pending(state)
        return result, finish

    def test_identity_mismatch_abandons_pending_and_routes_to_fresh_scan(self):
        """身份不一致时把旧发现标为 not_performed，并回到全新扫描入口。"""

        runtime, stages = self._runtime()
        error = BossActionError(
            reason="identity_mismatch", page=None, trace_id=None,
            operation_id=None, effect_may_have_occurred=True,
        )
        result, finish = self._run(runtime, error)

        finish.assert_called_once()
        self.assertEqual(finish.call_args.args[1], 7)
        self.assertEqual(finish.call_args.args[2], "not_performed")
        self.assertEqual(result["stage"], "resume_abandoned")
        self.assertEqual(result["entry_mode"], "fresh")
        self.assertIsNone(result["pending_decision_id"])
        self.assertIsNone(result["target"])
        self.assertEqual(runtime.counts["resume_abandoned"], 1)
        self.assertIn("resume_abandoned", stages)
        self.assertEqual(
            unread_graph._route_after_resume_capture(result), "open_messages")

    def test_pending_identity_unavailable_record_error_also_abandons(self):
        """旧发现缺少完整身份时同样放弃，避免永久阻塞。"""

        runtime, _stages = self._runtime()
        result, finish = self._run(
            runtime, records.RecordError("pending_identity_unavailable"))

        finish.assert_called_once()
        self.assertEqual(result["stage"], "resume_abandoned")
        self.assertEqual(runtime.counts["resume_abandoned"], 1)
        self.assertEqual(
            unread_graph._route_after_resume_capture(result), "open_messages")

    def test_stale_pending_answered_needs_review_abandons(self):
        """续接采集为 needs_review 且会话已答复时放弃断点，不每轮重复打开。"""

        runtime, stages = self._runtime()
        runtime.counts = {"resume_stale_abandoned": 0, "resume_abandoned": 0}
        node = unread_graph._UnreadGraphNodes(runtime)
        opened = {
            "ref": ConversationRef(contact="合成联系人", company="合成公司"),
            "conversation_key": "boss:contact:synthetic",
        }
        capture = {
            "result": "needs_review", "conversation_key": "boss:contact:synthetic",
        }
        with patch.object(
            unread_graph.records, "unresolved_unread_discoveries",
            return_value=[self._pending()],
        ), patch.object(unread_nodes_capture, "_pending_target", return_value=None), \
                patch.object(unread_nodes_capture, "begin_resume_unread", return_value=opened), \
                patch.object(node, "_review_open", return_value=None), \
                patch.object(unread_nodes_capture, "collect_capture", return_value=capture), \
                patch.object(
                    unread_graph.records, "conversation_last_message_answered",
                    return_value=True), \
                patch.object(unread_graph.records, "finish_unread_discovery") as finish:
            result = node.resume_pending(
                {"pending_decision_id": 7, "entry_mode": "resume"})

        finish.assert_called_once()
        self.assertEqual(finish.call_args.args[2], "superseded")
        self.assertEqual(result["stage"], "resume_abandoned")
        self.assertEqual(result["abandon_reason"], "resume_stale_answered")
        self.assertEqual(runtime.counts["resume_stale_abandoned"], 1)
        self.assertEqual(runtime.counts["resume_abandoned"], 0)
        self.assertIn("resume_abandoned", stages)
        self.assertEqual(
            unread_graph._route_after_resume_capture(result), "open_messages")

    def test_unanswered_needs_review_keeps_pending(self):
        """会话尚未答复时保持原行为，不放弃断点。"""

        runtime, _stages = self._runtime()
        runtime.counts = {
            "resume_stale_abandoned": 0, "opened": 0, "resumed_pending": 0,
            "evidence_saved": 0,
        }
        node = unread_graph._UnreadGraphNodes(runtime)
        opened = {
            "ref": ConversationRef(contact="合成联系人", company="合成公司"),
            "conversation_key": "boss:contact:synthetic",
        }
        capture = {
            "result": "needs_review", "conversation_key": "boss:contact:synthetic",
        }
        with patch.object(
            unread_graph.records, "unresolved_unread_discoveries",
            return_value=[self._pending()],
        ), patch.object(unread_nodes_capture, "_pending_target", return_value=None), \
                patch.object(unread_nodes_capture, "begin_resume_unread", return_value=opened), \
                patch.object(node, "_review_open", return_value=None), \
                patch.object(unread_nodes_capture, "collect_capture", return_value=capture), \
                patch.object(
                    unread_graph.records, "conversation_last_message_answered",
                    return_value=False), \
                patch.object(unread_graph.records, "finish_unread_discovery") as finish:
            result = node.resume_pending(
                {"pending_decision_id": 7, "entry_mode": "resume"})

        finish.assert_not_called()
        self.assertEqual(result["stage"], "pending_captured")
        self.assertEqual(runtime.counts["resume_stale_abandoned"], 0)

    def test_review_blocked_answered_pending_abandons(self):
        """采集审核未通过但会话已答复时放弃断点，不再每轮暂停在同一处。"""

        paused = {"stage": "resume_pending", "terminal": "paused",
                  "reason": "capture_visual_not_confirmed"}
        for answered, expected_stage in ((True, "resume_abandoned"), (False, "resume_pending")):
            with self.subTest(answered=answered):
                runtime, _stages = self._runtime()
                runtime.counts = {"resume_stale_abandoned": 0, "resume_abandoned": 0}
                node = unread_graph._UnreadGraphNodes(runtime)
                opened = {
                    "ref": ConversationRef(contact="合成联系人", company="合成公司"),
                    "conversation_key": "boss:contact:synthetic",
                }
                with patch.object(
                    unread_graph.records, "unresolved_unread_discoveries",
                    return_value=[self._pending()],
                ), patch.object(unread_nodes_capture, "_pending_target", return_value=None), \
                        patch.object(unread_nodes_capture, "begin_resume_unread", return_value=opened), \
                        patch.object(node, "_review_open", return_value=None), \
                        patch.object(
                            unread_nodes_capture, "collect_capture",
                            side_effect=unread_graph._CaptureReviewBlocked(paused)), \
                        patch.object(
                            unread_graph.records, "conversation_last_message_answered",
                            return_value=answered), \
                        patch.object(unread_graph.records, "finish_unread_discovery") as finish:
                    result = node.resume_pending(
                        {"pending_decision_id": 7, "entry_mode": "resume"})

                self.assertEqual(result["stage"], expected_stage)
                if answered:
                    finish.assert_called_once()
                    self.assertEqual(finish.call_args.args[2], "superseded")
                    self.assertEqual(runtime.counts["resume_stale_abandoned"], 1)
                else:
                    finish.assert_not_called()
                    self.assertEqual(result["terminal"], "paused")
                    self.assertEqual(runtime.counts["resume_stale_abandoned"], 0)

    def test_resume_preview_shortcut_preserves_records_and_falls_back_on_uncertainty(self):
        """预览一致才提前 superseded；不一致、重行或读取失败仍完整采集。"""

        from database.models import HRMessage

        for case in ("match", "changed", "duplicate", "read_error", "unanswered"):
            with self.subTest(case=case):
                ctx = ConversationKeyTests._ctx(self)
                ref = ConversationRef(contact="合成联系人", company="合成公司")
                key = records.register_boss_hr(ctx, ref)
                with transaction(ctx.connection):
                    insert_model(ctx.connection, HRMessage(
                        message_key="synthetic-last", conversation_key=key, platform="boss",
                        direction="inbound" if case == "unanswered" else "outbound",
                        message_type="text", content="合成回复预览",
                        observed_at="2026-12-11T10:00:00+08:00"))
                decision_id, _, _ = records.save_unread_observation(ctx, {
                    "ref": unread_graph.target_payload(ref),
                })
                preview = "合成新消息" if case == "changed" else "合成回复预览"
                row = ConversationSummary(
                    ref=replace(ref, message_id=sha256(preview.encode()).hexdigest()),
                    kind=ConversationKind.HR, unread=True,
                )
                listing = ListPage(
                    items=(row, row) if case == "duplicate" else (row,),
                    page=PageState(kind=PageKind.MESSAGES), filter_active=True,
                )
                runtime = _visual_runtime()
                runtime.ctx = ctx
                runtime.ui_recovery.begin_target = lambda ref: None
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {"pending_decision_id": decision_id, "entry_mode": "resume",
                         "conversation_key": key, "filter_touched": True,
                         "original_filter_active": False}
                with patch.object(unread_nodes_capture, "_read_message_list", return_value=listing,
                                  side_effect=OSError("synthetic") if case == "read_error" else None) as read, \
                        patch.object(unread_nodes_capture, "begin_resume_unread", return_value={
                            "ref": ref, "conversation_key": key}) as begin, \
                        patch.object(node, "_review_open", return_value=None), \
                        patch.object(unread_nodes_capture, "collect_capture", return_value={
                            "result": "performed", "conversation_key": key}) as collect:
                    result = node.resume_pending(state)
                    if case == "match":
                        begin.assert_not_called()
                        collect.assert_not_called()
                        self.assertEqual(runtime.counts["resume_stale_abandoned"], 1)
                        self.assertEqual(unread_graph._route_after_resume_capture(result), "open_messages")
                        state.update(result)
                        state.update(node.open_messages(state))
                        state.update(node.apply_filter(state))
                        with patch.object(node, "_already_answered", return_value=False):
                            self.assertIsNotNone(node.scan_list(state)["candidate"])
                        read.assert_called_once()
                        self.assertIsNone(runtime.take_prefetched_listing())
                    else:
                        begin.assert_called_once()
                        collect.assert_called_once()
                        self.assertEqual(result["stage"], "pending_captured")
                        self.assertEqual(runtime.counts["resume_stale_abandoned"], 0)
                saved = ctx.connection.execute(
                    "SELECT action_result, action_taken, decision_value FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()
                self.assertEqual(saved["action_result"], "superseded" if case == "match" else "pending")
                self.assertFalse(saved["action_taken"])
                if case == "match":
                    self.assertEqual(json.loads(saved["decision_value"])["state"], "superseded")
                    self.assertEqual(records.unresolved_unread_discoveries(ctx.connection), [])
                self.assertEqual(ctx.connection.execute("SELECT count(*) FROM hr_messages").fetchone()[0], 1)
                self.assertEqual(ctx.connection.execute("SELECT count(*) FROM hr_conversations").fetchone()[0], 1)

    def test_finalize_supersedes_only_this_operation_pending_discoveries(self):
        """终态收尾收敛本 operation 的 pending 发现，保留其他 operation 与 unknown。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            for operation_id in ("unread-current", "unread-other"):
                insert_model(connection, OperationRecord(
                    operation_id=operation_id,
                    platform="boss",
                    workflow_id=records.HR_WORKFLOW_ID,
                    started_at="2026-12-13T00:00:00+08:00",
                ))
        current = RunContext(
            connection=connection, operation_id="unread-current", max_seconds=60)
        other = RunContext(
            connection=connection, operation_id="unread-other", max_seconds=60)
        observation = {"ref": {"contact": "synthetic"}}
        pending_id, _, _ = records.save_unread_observation(
            current, observation, observation_key="boss:observation:current")
        unknown_id, _, _ = records.save_unread_observation(
            current, observation, observation_key="boss:observation:unknown")
        records.finish_unread_discovery(current, unknown_id, "unknown")
        other_id, _, _ = records.save_unread_observation(
            other, observation, observation_key="boss:observation:other")
        runtime = SimpleNamespace(
            ctx=current,
            counts=dict(unread_graph._base_counts()),
            checkpoint=SimpleNamespace(resolve=lambda reason: None),
            recovery={},
        )

        result = unread_graph._UnreadGraphNodes(runtime).finalize(
            {"status": "completed", "page_kind": "chat"})

        rows = {
            int(row["id"]): row for row in connection.execute(
                "SELECT id, action_result, decision_value FROM workflow_decisions"
                " WHERE decision_type = 'unread_discovery'")
        }
        self.assertEqual(rows[pending_id]["action_result"], "superseded")
        self.assertEqual(
            json.loads(rows[pending_id]["decision_value"])["state"], "superseded")
        self.assertEqual(rows[unknown_id]["action_result"], "unknown")
        self.assertEqual(rows[other_id]["action_result"], "pending")
        # 保留的 unknown/其他 operation pending 仍让本次结果保守报 partial。
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reason"], "unread_items_pending")
        final = connection.execute(
            "SELECT ended_at, final_status, final_reason FROM operation_records"
            " WHERE operation_id = 'unread-current'"
        ).fetchone()
        self.assertIsNotNone(final["ended_at"])
        self.assertEqual(final["final_status"], "partial")
        self.assertEqual(final["final_reason"], "unread_items_pending")

    def test_other_action_failure_still_pauses_batch(self):
        """非身份类失败仍按原合同暂停，不放弃旧发现。"""

        runtime, _stages = self._runtime()
        error = BossActionError(
            reason="read_failed", page=None, trace_id=None, operation_id=None)
        result, finish = self._run(runtime, error)

        finish.assert_not_called()
        self.assertEqual(result["terminal"], "paused")
        self.assertEqual(result["pause_reason"], "read_failed")
        self.assertEqual(runtime.counts["resume_abandoned"], 0)
        self.assertEqual(
            unread_graph._route_after_resume_capture(result), "finalize")

    def test_abandon_audit_failure_pauses_without_continuing(self):
        """放弃写入失败时保持暂停，不把未知状态当成已放弃。"""

        runtime, _stages = self._runtime()
        error = BossActionError(
            reason="identity_mismatch", page=None, trace_id=None,
            operation_id=None, effect_may_have_occurred=True)
        result, _finish = self._run(runtime, error, finish_error=True)

        self.assertEqual(result["terminal"], "paused")
        self.assertEqual(result["pause_reason"], "resume_abandon_failed")
        self.assertEqual(runtime.counts["resume_abandoned"], 0)


class RejectedDeleteRecordTests(unittest.TestCase):
    """rejected_delete 审计决定写入的数据库合同。"""

    def _ctx(self, authorization_sources=None) -> RunContext:
        """建立内存业务库与 unread_hr operation 记录。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-rejected-record",
                platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-10T00:00:00+08:00",
            ))
        return RunContext(
            connection=connection, operation_id="op-rejected-record", max_seconds=60,
            authorization_sources=authorization_sources or {})

    def test_writes_rejected_delete_audit_row(self):
        """每次尝试写一行 rejected_delete，含会话键、结果与可选证据引用。"""

        ctx = self._ctx()
        decision_id = records.save_rejected_delete(
            ctx,
            conversation_key="boss:contact:synthetic",
            result="not_performed",
            authorized=True,
            attempt=2,
            evidence_ref="ev/000-rejected_delete",
            reason="target_unavailable",
        )
        row = ctx.connection.execute(
            "SELECT * FROM workflow_decisions WHERE id = ?", (decision_id,)
        ).fetchone()

        self.assertEqual(row["decision_type"], records.REJECTED_DELETE_DECISION)
        self.assertEqual(row["subject_type"], "conversation")
        self.assertEqual(row["subject_key"], "boss:contact:synthetic")
        self.assertEqual(row["action_result"], "not_performed")
        self.assertEqual(row["authorized"], 1)
        self.assertEqual(row["action_taken"], 0)
        payload = json.loads(row["decision_value"])
        self.assertEqual(payload["attempt"], 2)
        self.assertEqual(payload["evidence_ref"], "ev/000-rejected_delete")
        self.assertEqual(payload["reason"], "target_unavailable")
        self.assertNotIn("device_operation_id", payload)

    def test_rejected_delete_uses_transmitted_authorization_source(self):
        """拒绝删除记录保存 CLI 透传来源，未授权记录仍使用 none。"""

        ctx = self._ctx({"delete_rejected": "user_explicit"})
        decision_id = records.save_rejected_delete(
            ctx, conversation_key="boss:contact:synthetic", result="not_performed",
            authorized=True,
        )
        row = ctx.connection.execute(
            "SELECT authorized, authorization_source FROM workflow_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()
        self.assertEqual((row["authorized"], row["authorization_source"]), (1, "user_explicit"))

    def test_rejects_unknown_result_value(self):
        """未知结果值属于调用错误，不得写入审计表。"""

        ctx = self._ctx()
        with self.assertRaises(records.RecordError):
            records.save_rejected_delete(
                ctx, conversation_key="boss:contact:synthetic",
                result="bogus", authorized=True,
            )


class JobListingAliasTests(unittest.TestCase):
    """列表别名键收敛：招聘者由空变有不为同一职位新增第二行别名。"""

    def _ctx(self) -> RunContext:
        """建立内存业务库并登记 new_jobs operation 记录。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-job-alias",
                platform="boss",
                workflow_id=records.WORKFLOW_ID,
                started_at="2026-12-11T00:00:00+08:00",
            ))
        return RunContext(
            connection=connection, operation_id="op-job-alias", max_seconds=60)

    def _summary(self, recruiter):
        """构造一个列表摘要替身，身份字段除招聘者外固定。"""

        return SimpleNamespace(
            ref=SimpleNamespace(
                title="合成职位", company="合成公司",
                recruiter=recruiter, stable_id=None),
            salary="10-15K", location="深圳",
        )

    def test_recruiter_filled_after_detail_reuses_single_alias_row(self):
        """首次招聘者缺失、详情回填后再保存，只保留一行且键迁移为有值版本。"""

        ctx = self._ctx()
        job_id, inserted = records.save_job_discovery(ctx, self._summary(None), {})
        self.assertTrue(inserted)
        # 详情保存会把招聘者写回职位行（save_job_detail 的合同），此处等价回填。
        with transaction(ctx.connection):
            ctx.connection.execute(
                "UPDATE jobs SET recruiter = '合成招聘者' WHERE id = ?", (job_id,))

        again, inserted_again = records.save_job_discovery(
            ctx, self._summary("合成招聘者"), {})
        self.assertEqual(again, job_id)
        self.assertFalse(inserted_again)

        aliases = ctx.connection.execute(
            "SELECT alias_key FROM job_listing_aliases WHERE job_id = ?", (job_id,)
        ).fetchall()
        self.assertEqual(len(aliases), 1)
        expected_key = records._listing_alias_key(
            records._identity_payload(self._summary("合成招聘者")), None)
        none_key = records._listing_alias_key(
            records._identity_payload(self._summary(None)), None)
        self.assertEqual(aliases[0]["alias_key"], expected_key)
        self.assertNotEqual(aliases[0]["alias_key"], none_key)
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM job_discoveries").fetchone()[0], 1)

    def test_stable_job_id_reuses_dedupe_key_without_dead_column(self):
        """平台稳定 ID 继续通过既有 dedupe_key 定位，不依赖已删除列。"""

        ctx = self._ctx()
        first_summary = self._summary("合成招聘者")
        first_summary.ref.stable_id = "platform-id-1"
        job_id, inserted = records.save_job_discovery(ctx, first_summary, {})
        self.assertTrue(inserted)

        changed_summary = self._summary("合成招聘者")
        changed_summary.ref.stable_id = "platform-id-1"
        changed_summary.ref.title = "更新后的展示职位"
        resolved_id, inserted_again = records.save_job_discovery(ctx, changed_summary, {})

        self.assertEqual(resolved_id, job_id)
        self.assertFalse(inserted_again)
        self.assertEqual(ctx.connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(ctx.connection.execute(
            "SELECT dedupe_key FROM jobs WHERE id = ?", (job_id,),
        ).fetchone()[0], "boss:platform:platform-id-1")


class UnreadReplyEntryTests(unittest.TestCase):
    """单会话回复入口：定位/打开/读取、决策、视觉审核、发送一次与幂等审计。"""

    DISCLOSURE = DEFAULT_DISCLOSURE_TEXT
    CONVERSATION_KEY = "boss:contact:synthetic"
    CONTACT = "合成联系人"
    COMPANY = "合成公司"

    def _profile(self) -> Profile:
        """构造不含个人事实、披露文案固定的合成画像。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure=self.DISCLOSURE, first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            facts=[],
        )

    def _ctx(self, operation_id: str = "op-unread-reply") -> RunContext:
        """建立内存业务库并登记目标会话行，返回运行上下文。"""

        from database.models import HRConversation

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name=self.CONTACT, company=self.COMPANY, position="合成职位",
            ))
        return RunContext(connection=connection, operation_id=operation_id, max_seconds=120)

    def _ref(self) -> ConversationRef:
        """目标会话列表引用：公司+联系人身份。"""

        return ConversationRef(contact=self.CONTACT, company=self.COMPANY)

    def test_saved_target_ref_comes_from_business_conversation(self):
        """目标模式通过已保存会话键取回定位引用，不依赖设备列表行。"""

        ref = unread_capture.load_saved_conversation_ref(
            self._ctx().connection, self.CONVERSATION_KEY,
        )

        self.assertEqual(ref, ConversationRef(
            contact=self.CONTACT, company=self.COMPANY, job="合成职位",
        ))

    def test_already_answered_reconcile_closes_followup_and_scan_predicate(self):
        """已存出站对账关闭待办；预览仍是最后出站时去重命中，预览变化不命中。"""

        from database.models import HRConversation, HRMessage
        from database.queries import boss_conversation_key
        from workflows.boss.unread_messages import _task_record

        key = boss_conversation_key(self.COMPANY, self.CONTACT)
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ctx = RunContext(connection=connection, operation_id="op-reconcile", max_seconds=120)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name=self.CONTACT,
                company=self.COMPANY, position="合成职位"))
            insert_model(connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-11T10:00:00+08:00"))
            insert_model(connection, HRMessage(
                message_key="synthetic-in", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成入站问题",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-11T10:00:00+08:00"))
            insert_model(connection, HRMessage(
                message_key="synthetic-out", conversation_key=key, platform="boss",
                direction="outbound", message_type="text", content="合成回复预览",
                observed_at="2026-12-11T10:01:00+08:00"))
        task = _task_record(
            "synthetic-in", "合成入站问题",
            {"intent": "interested", "human_reason_codes": ["other_review_required"]}, None)
        records.save_hr_followup(ctx, "synthetic-in", task)

        outbound = records.latest_outbound_for_message(connection, "synthetic-in")
        self.assertEqual(outbound["message_key"], "synthetic-out")
        closed = records.reconcile_pending_followups_after_outbound(
            ctx, conversation_key=key, outbound_message_key="synthetic-out",
            outbound_observed_at="2026-12-11T10:01:00+08:00")
        self.assertEqual(closed, 1)
        self.assertEqual(records.pending_hr_followup_count(connection), 0)
        ref = ConversationRef(
            contact=self.CONTACT, company=self.COMPANY,
            message_id=sha256("合成回复预览".encode("utf-8")).hexdigest())
        self.assertTrue(records.conversation_already_answered(connection, ref))
        changed = ConversationRef(
            contact=self.CONTACT, company=self.COMPANY,
            message_id=sha256("合成新消息".encode("utf-8")).hexdigest())
        self.assertFalse(records.conversation_already_answered(connection, changed))

        self.assertTrue(records.conversation_last_message_answered(connection, key))
        with transaction(connection):
            insert_model(connection, HRMessage(
                message_key="synthetic-in-2", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成后续追问",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-11T10:05:00+08:00"))
        self.assertFalse(records.conversation_last_message_answered(connection, key))

    def _capture_fixture(self, kind):
        """建立内存库、已读目标和可追踪调用顺序的合成页面动作。"""

        ctx = self._ctx()
        with transaction(ctx.connection):
            insert_model(ctx.connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-11T00:00:00+08:00",
            ))
        row = ConversationSummary(ref=self._ref(), kind=ConversationKind.HR, unread=False)
        view = replace(_view([]), ref=row.ref)
        actions = MagicMock()
        actions.inspect_page.return_value = PageState(kind=kind)
        actions.open_conversation.return_value = view
        actions.read_conversation.return_value = view
        return ctx, row, view, actions

    def test_target_capture_reads_matching_open_chat_without_navigation(self):
        """目标聊天已经打开时只读一次，身份核验仍传入目标引用。"""

        ctx, row, view, actions = self._capture_fixture(PageKind.CHAT)

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, allow_read=True, include_history=False,
        )

        self.assertIs(opened["view"], view)
        actions.inspect_page.assert_called_once()
        actions.read_conversation.assert_called_once_with(
            expected_ref=row.ref, timeout_s=unittest.mock.ANY,
        )
        actions.open_conversation.assert_not_called()
        actions.return_to.assert_not_called()
        actions.scroll_conversation.assert_not_called()

    def test_target_capture_reopens_from_messages_after_chat_identity_failure(self):
        """身份不可读/不一致时退回普通读取；页面类可回退错误仍先返回列表再打开。"""

        for reason in (
            "unsupported_page", "invalid_page",
        ):
            with self.subTest(reason=reason):
                ctx, row, view, actions = self._capture_fixture(PageKind.CHAT)
                actions.read_conversation.side_effect = [BossActionError(
                    reason=reason, page=PageState(kind=PageKind.CHAT), trace_id=None,
                    operation_id=ctx.operation_id, effect_may_have_occurred=False,
                ), view]

                opened = unread_capture.begin_capture_unread(
                    ctx, actions, row, allow_read=True, include_history=False,
                )

                self.assertIs(opened["view"], view)
                self.assertEqual(actions.mock_calls, [
                    call.inspect_page(timeout_s=unittest.mock.ANY),
                    call.read_conversation(expected_ref=row.ref, timeout_s=unittest.mock.ANY),
                    call.return_to("messages", timeout_s=unittest.mock.ANY),
                    call.open_conversation(row.ref, timeout_s=unittest.mock.ANY),
                ])

    def test_target_capture_continues_without_identity_when_header_unreadable(self):
        """聊天头身份不可读或与列表不一致时不拦截该会话，直接按普通读取继续处理。"""

        for reason in ("identity_unavailable", "identity_mismatch"):
            with self.subTest(reason=reason):
                ctx, row, view, actions = self._capture_fixture(PageKind.CHAT)
                actions.read_conversation.side_effect = [BossActionError(
                    reason=reason, page=PageState(kind=PageKind.CHAT), trace_id=None,
                    operation_id=ctx.operation_id, effect_may_have_occurred=False,
                ), view]

                opened = unread_capture.begin_capture_unread(
                    ctx, actions, row, allow_read=True, include_history=False,
                )

                self.assertIs(opened["view"], view)
                actions.return_to.assert_not_called()
                actions.open_conversation.assert_not_called()
                self.assertEqual(actions.read_conversation.call_count, 2)

    def test_target_capture_does_not_reopen_after_read_error_with_possible_effect(self):
        """读取错误可能已产生副作用时原样上抛，不返回列表或重开。"""

        ctx, row, _, actions = self._capture_fixture(PageKind.CHAT)
        error = BossActionError(
            reason="unsupported_page", page=PageState(kind=PageKind.MESSAGES),
            trace_id=None, operation_id=ctx.operation_id,
            effect_may_have_occurred=True,
        )
        actions.read_conversation.side_effect = error

        with self.assertRaises(BossActionError) as raised:
            unread_capture.begin_capture_unread(
                ctx, actions, row, allow_read=True, include_history=False,
            )

        self.assertIs(raised.exception, error)
        actions.read_conversation.assert_called_once()
        actions.return_to.assert_not_called()
        actions.open_conversation.assert_not_called()

    def test_target_capture_navigates_from_non_list_page_before_open(self):
        """BOSS 恢复到职位等非列表页时，先进入消息列表再打开目标会话。"""

        ctx, row, view, actions = self._capture_fixture(PageKind.JOBS)
        actions.open_messages.return_value = PageState(kind=PageKind.MESSAGES)

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, allow_read=True, include_history=False,
        )

        self.assertIs(opened["view"], view)
        self.assertEqual(actions.mock_calls, [
            call.inspect_page(timeout_s=unittest.mock.ANY),
            call.open_messages(timeout_s=unittest.mock.ANY),
            call.open_conversation(row.ref, timeout_s=unittest.mock.ANY),
        ])

    def test_target_capture_pauses_when_messages_navigation_unconfirmed(self):
        """导航后仍不在消息列表时以稳定原因暂停，不继续打开会话。"""

        ctx, row, _, actions = self._capture_fixture(PageKind.JOBS)
        actions.open_messages.return_value = PageState(kind=PageKind.CHAT)

        with self.assertRaises(records.RecordError) as raised:
            unread_capture.begin_capture_unread(
                ctx, actions, row, allow_read=True, include_history=False,
            )

        self.assertEqual(raised.exception.reason, "messages_navigation_unconfirmed")
        actions.open_conversation.assert_not_called()
        actions.read_conversation.assert_not_called()

    def test_target_capture_opens_from_messages_without_extra_navigation(self):
        """当前已是消息列表时不重复导航，保持原打开路径。"""

        ctx, row, view, actions = self._capture_fixture(PageKind.MESSAGES)

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, allow_read=True, include_history=False,
        )

        self.assertIs(opened["view"], view)
        actions.open_messages.assert_not_called()
        actions.return_to.assert_not_called()
        actions.open_conversation.assert_called_once()

    def _capture_node_fixture(self):
        """用内存业务库和合成设备装配正式采集节点，保留真实身份与快照处理。"""

        ctx, row, _, actions = self._capture_fixture(PageKind.CHAT)
        actions.boss_package = "com.hpbr.bosszhipin"
        actions.read_conversation.return_value = replace(_view([
            _message("synthetic-inbound", MessageDirection.INBOUND, "合成问题"),
        ], tail=True, top=True), ref=row.ref)
        runtime = _visual_runtime(actions=actions)
        runtime.ctx = ctx
        runtime.recovery.update(attempts=0, events=[])
        runtime.ui_recovery = SimpleNamespace(
            begin_target=MagicMock(), recovery_inflight=False, action_count=0,
            budget=2, attempts=0, evidence_count=0, evidence_root=Path("synthetic"),
            device_failure_plan=MagicMock(return_value=(None, "recovery_plan_no_action")),
        )
        state = {
            "target_conversation": self.CONVERSATION_KEY,
            "candidate": unread_graph._summary_payload(row),
        }
        return unread_graph._UnreadGraphNodes(runtime), state, actions

    def test_open_capture_success_clears_stale_recovery_and_runs_readonly_branches(self):
        """成功采集清除旧恢复请求；新运行与带旧恢复的状态均进入三路审核。"""

        for stale in (False, True):
            with self.subTest(stale=stale):
                node, state, actions = self._capture_node_fixture()
                if stale:
                    state.update(
                        recover_stage="open_capture", recover_reason="timeout",
                        recover_expected_page="chat", recover_target_stage="open_capture",
                        recover_device_failure={"stage": "open_capture", "reason": "timeout"},
                        top_actions_settled=True,
                    )
                with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
                    state.update(node.open_capture(state))

                self.assertEqual(state["capture_result"], "performed")
                self.assertIs(state["top_actions_settled"], False)
                self.assertEqual(unread_graph._route_after_capture(state), [
                    "review_context_frame", "infer_hr_intent", "review_top_entries_parallel",
                ])
                for field in ("recover_stage", "recover_reason", "recover_expected_page",
                              "recover_target_stage", "recover_device_failure"):
                    self.assertIsNone(state.get(field))
                self.assertEqual(node.review_context_frame(state)["capture_review_result"]["status"], "ok")
                with patch.object(node, "_decision_result", return_value={"status": "ok"}) as decide:
                    self.assertEqual(node.infer_hr_intent(state)["hr_decision_result"]["status"], "ok")
                decide.assert_called_once()
                self.assertIn("top_entry_parallel_deferred", node.review_top_entries_parallel(state))
                self.assertEqual(node.r.ui_recovery.attempts, 0)
                actions.capture_recovery_evidence.assert_not_called()
                actions.open_conversation.assert_not_called()
                actions.return_to.assert_not_called()

    def test_open_capture_reuses_chat_open_frame_once_and_keeps_fallback_skip(self):
        """打开会话与采集上下文共用同一帧，fallback 跳过正常且证据引用稳定。"""

        node, state, _actions = self._capture_node_fixture()
        frame = _fake_frame(reference="shared-frame")
        with patch.object(
                unread_nodes_actions, "capture_frame",
                return_value=frame) as capture_frame:
            state.update(node.open_capture(state))

        self.assertEqual(state["stage"], "target_captured")
        self.assertEqual(state["capture_frame_ref"], "shared-frame")
        self.assertEqual(capture_frame.call_count, 1)
        self.assertTrue(
            node.review_context_frame(state)["capture_review_result"]["skipped"]
        )
        self.assertEqual(node.r.counts["visual_review_skipped"], 2)
        self.assertNotIn(frame.ui_xml, json.dumps(state))
        self.assertNotIn(frame.ui_xml, str(node.r.checkpoint))

    def test_confirm_capture_reuses_review_open_frame_once(self):
        """续接路径的采集上下文审核复用打开会话审核的同一帧。"""

        runtime = _visual_runtime(mode="always")
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = _fake_frame(kind=PageKind.DIALOG, verified=True, reference="open-frame")
        ref = ConversationRef(contact="合成联系人", company="合成公司")
        captured_frames = []

        def record_review(**kwargs):
            captured_frames.append(kwargs["frames"][0])
            return _visual_result(route="proceed")

        with patch.object(node, "_capture", return_value=frame) as capture, \
                patch.object(unread_nodes_actions, "review_stage", record_review), \
                patch.object(unread_graph.records, "save_visual_review", return_value=1):
            self.assertIsNone(
                node._review_open({}, ref, "conv-shared", "resume_pending"))
            result = node._confirm_capture(
                {}, ref, "conv-shared", "resume_pending", {"result": "performed"})

        self.assertEqual(result, {"stage": "resume_pending"})
        self.assertEqual(capture.call_count, 1)
        self.assertEqual(len(captured_frames), 2)
        self.assertIs(captured_frames[0], frame)
        self.assertIs(captured_frames[1], frame)

    def test_target_open_capture_page_errors_skip_device_recovery(self):
        """目标模式最终遇到页面状态错误时暂停，不请求设备恢复。"""

        for reason in ("unsupported_page", "invalid_page"):
            with self.subTest(reason=reason):
                node, state, _ = self._capture_node_fixture()
                error = BossActionError(
                    reason=reason, page=PageState(kind=PageKind.MESSAGES),
                    trace_id=None, operation_id=node.r.ctx.operation_id,
                    effect_may_have_occurred=False,
                )
                with patch.object(unread_nodes_capture, "begin_capture_unread", side_effect=error):
                    with patch.object(node, "_request_device_recovery") as device_recovery:
                        result = node.open_capture(state)

                self.assertEqual(result["reason"], reason)
                self.assertEqual(result["stage"], "open_capture")
                device_recovery.assert_not_called()

    def test_target_open_capture_page_switch_reopens_and_continues(self):
        """聊天读取遇到无副作用页面切换时重开目标并继续采集节点。"""

        node, state, actions = self._capture_node_fixture()
        ref = unread_graph._summary_from_payload(state["candidate"]).ref
        view = actions.read_conversation.return_value
        # 打开动作返回已核验视口，节点直接复用它，不再二次读取聊天页。
        actions.open_conversation.return_value = view
        actions.read_conversation.side_effect = [BossActionError(
            reason="unsupported_page", page=PageState(kind=PageKind.MESSAGES),
            trace_id=None, operation_id=node.r.ctx.operation_id,
            effect_may_have_occurred=False,
        )]

        with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
            result = node.open_capture(state)

        self.assertEqual(result["stage"], "target_captured")
        self.assertEqual(result["capture_result"], "performed")
        device_calls = [
            entry for entry in actions.mock_calls
            if entry[0] in {
                "inspect_page", "read_conversation", "return_to", "open_conversation",
            }
        ]
        self.assertEqual(device_calls, [
            call.inspect_page(timeout_s=unittest.mock.ANY),
            call.read_conversation(expected_ref=ref, timeout_s=unittest.mock.ANY),
            call.return_to("messages", timeout_s=unittest.mock.ANY),
            call.open_conversation(ref, timeout_s=unittest.mock.ANY),
        ])
        node.r.ui_recovery.device_failure_plan.assert_not_called()

    def test_open_capture_passes_scan_listing_and_falls_back_when_missing(self):
        """扫描句柄有效时透传列表打开；缺失或类型不符时回退完整读取。"""

        for case in ("present", "absent", "wrong_type"):
            with self.subTest(case=case):
                node, state, actions = self._capture_node_fixture()
                state.pop("target_conversation")
                state["candidate"]["unread"] = True
                ref = unread_graph._summary_from_payload(state["candidate"]).ref
                listing = ListPage(
                    items=(), page=PageState(PageKind.MESSAGES),
                    filter_active=True, ui_xml="<synthetic-private-list/>",
                )
                if case == "present":
                    state["candidate_listing_handle"] = node.r.put_scratch(listing)
                elif case == "wrong_type":
                    state["candidate_listing_handle"] = node.r.put_scratch("not a listing")
                view = replace(_view([
                    _message("synthetic-inbound", MessageDirection.INBOUND, "合成问题"),
                ], tail=True, top=True), ref=ref)
                actions.open_conversation.return_value = view
                with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
                    result = node.open_capture(state)

                self.assertEqual(result["stage"], "target_captured")
                self.assertEqual(result["capture_result"], "performed")
                self.assertIsNone(result.get("candidate_listing_handle"))
                if case == "present":
                    self.assertIs(actions.open_conversation.call_args.kwargs["listing"], listing)
                else:
                    self.assertNotIn("listing", actions.open_conversation.call_args.kwargs)
                # 打开返回视口被复用，未再追加一次聊天读取。
                actions.read_conversation.assert_not_called()

    def test_capture_review_hold_continues_without_committing_messages(self):
        """采集审核 hold 先记审核审计再保留 pending，既不恢复也不提交正式消息。"""

        node, state, actions = self._capture_node_fixture()
        with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
            state.update(node.open_capture(state))
        node.r.settings = replace(node.r.settings, visual_review_mode="always")
        node.r.visual.load_frame = MagicMock(return_value=_fake_frame())
        with patch.object(node, "_review_readonly", return_value=("review-ref", _visual_result("hold"))), \
                patch.object(node, "_review_payload", return_value={"route": "hold"}):
            state.update(node.review_context_frame(state))
        state.update(node.merge_conversation_results(state))
        self.assertEqual(unread_graph._route_after_merge(state), "audit_capture_failure")
        with patch.object(node, "_save_review", return_value=True) as save:
            state.update(node.audit_capture_failure(state))
        save.assert_called_once()
        self.assertEqual(state["reason"], "capture_visual_not_confirmed")
        self.assertTrue(state["preserve_pending"])
        self.assertEqual(unread_graph._route_after_serial_intent(state), "finish_conversation")
        self.assertIsNone(state.get("recover_stage"))
        actions.capture_recovery_evidence.assert_not_called()
        self.assertEqual(node.r.ctx.connection.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0], 0)

    def test_capture_needs_review_records_discovery_and_returns_to_scan(self):
        """无文本入站的 needs_review 采集记 needs_review 并回列表继续扫描，不整批收尾。"""

        node, state, actions = self._capture_node_fixture()
        state.pop("target_conversation")
        state["candidate"]["unread"] = True
        ref = unread_graph._summary_from_payload(state["candidate"]).ref
        view = replace(_view([
            _message("synthetic-out", MessageDirection.OUTBOUND, "合成出站"),
            _system_notice("合成系统提示"),
        ], tail=True, top=True), ref=ref)
        actions.open_conversation.return_value = view
        actions.read_conversation.return_value = view
        with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
            state.update(node.open_capture(state))
        self.assertEqual(state["capture_result"], "needs_review")
        self.assertEqual(node.r.ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_messages").fetchone()[0], 0)
        state["capture_review_result"] = {
            "status": "ok", "route": "proceed", "reason": None, "skipped": True,
        }
        state.update(node.persist_conversation_results(state))
        self.assertEqual(state["pending_finish_result"], "needs_review")
        self.assertEqual(unread_graph._route_after_persist(state), "finish_conversation")
        state.update(node.finish_conversation(state))
        self.assertEqual(state["stage"], "conversation_finished")
        self.assertIn(unread_graph._identity_key(ref), state["handled"])
        self.assertEqual(unread_graph._route_after_finish(state), "return_list")
        row = node.r.ctx.connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions"
            " WHERE decision_type = 'unread_discovery'"
        ).fetchone()
        self.assertEqual(row["action_result"], "needs_review")
        payload = json.loads(row["decision_value"])
        self.assertEqual(payload["state"], "needs_review")
        self.assertEqual(payload["conversation_key"], self.CONVERSATION_KEY)
        self.assertIn("capture_key", payload)
        review_row = node.r.ctx.connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions"
            " WHERE decision_type = 'unread_review'"
        ).fetchone()
        self.assertIsNotNone(review_row)
        self.assertEqual(review_row["action_result"], "pending")
        review_payload = json.loads(review_row["decision_value"])
        self.assertEqual(review_payload["kind"], "capture_needs_review")
        self.assertEqual(review_payload["category"], "B")
        self.assertNotIn(self.CONVERSATION_KEY, review_row["decision_value"])

    def test_preserve_pending_records_review_item(self):
        """审核 hold 的 preserve_pending 分支写入持久 unread_review 待审核项。"""

        node, state, actions = self._capture_node_fixture()
        with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
            state.update(node.open_capture(state))
        state.update({
            "preserve_pending": True,
            "reason": "capture_visual_not_confirmed",
            "handled": [],
            "pending_finish_result": "needs_review",
        })
        state.update(node.finish_conversation(state))
        self.assertEqual(state["stage"], "conversation_review_pending")
        row = node.r.ctx.connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions"
            " WHERE decision_type = 'unread_review'"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["action_result"], "pending")
        payload = json.loads(row["decision_value"])
        self.assertEqual(payload["kind"], "capture_review_pending")
        self.assertEqual(payload["reason"], "capture_visual_not_confirmed")
        self.assertEqual(payload["category"], "B")
        self.assertNotIn(self.CONVERSATION_KEY, row["decision_value"])

    def test_capture_device_failure_still_requests_bounded_recovery(self):
        """确定无副作用的读取错误仍请求受限恢复，unknown/身份错误保持暂停。"""

        for reason, effect, eligible in (
            ("timeout", False, True), ("timeout", True, False),
            ("identity_mismatch", True, False), ("device_busy", False, False),
        ):
            with self.subTest(reason=reason, effect=effect):
                node, state, actions = self._capture_node_fixture()
                actions.read_conversation.side_effect = BossActionError(
                    reason=reason, page=PageState(kind=PageKind.CHAT), trace_id=None,
                    operation_id=node.r.ctx.operation_id, effect_may_have_occurred=effect,
                )
                state.update(node.open_capture(state))
                if eligible:
                    self.assertEqual(unread_graph._route_after_capture(state), "recover")
                    self.assertEqual(state["recover_stage"], "open_capture")
                    self.assertEqual(state["recover_reason"], "timeout")
                    actions.capture_recovery_evidence.return_value = SimpleNamespace(
                        page=PageState(kind=PageKind.CHAT),
                    )
                    with patch.object(unread_nodes_exit, "save_evidence", return_value="synthetic-ref"):
                        state.update(node.recover(state))
                    self.assertEqual(state["reason"], "recovery_plan_no_action")
                    self.assertEqual(node.r.ui_recovery.attempts, 1)
                    node.r.ui_recovery.device_failure_plan.assert_called_once()
                    result = unread_graph._result_payload(
                        node.r, state, resumed=False, created=True,
                        checkpoint_file=Path("synthetic.sqlite3"),
                    )
                    self.assertEqual(
                        (result["recover_stage"], result["recovery_reason"], result["recovery_attempts"]),
                        ("open_capture", "timeout", 1),
                    )
                else:
                    self.assertEqual(unread_graph._route_after_capture(state), "finalize")
                    self.assertIsNone(state.get("recover_stage"))
                    actions.capture_recovery_evidence.assert_not_called()
                actions.send_text.assert_not_called()
                actions.delete_conversation.assert_not_called()

    def test_target_capture_opens_from_messages(self):
        """目标模式位于消息列表时打开目标并复用已核验的会话视口。"""

        ctx, row, view, actions = self._capture_fixture(PageKind.MESSAGES)

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, allow_read=True, include_history=False,
        )

        self.assertIs(opened["view"], view)
        self.assertEqual(actions.mock_calls, [
            call.inspect_page(timeout_s=unittest.mock.ANY),
            call.open_conversation(row.ref, timeout_s=unittest.mock.ANY),
        ])

    def test_target_capture_dialog_uses_existing_recovery(self):
        """弹窗仍交给已有打开恢复步骤，恢复成功后只读目标聊天。"""

        ctx, row, view, actions = self._capture_fixture(PageKind.DIALOG)
        actions.open_conversation.side_effect = BossActionError(
            reason="dialog_present", page=PageState(kind=PageKind.DIALOG), trace_id=None,
            operation_id=ctx.operation_id, effect_may_have_occurred=False,
        )
        recovery = MagicMock()
        recovery.recover.return_value = SimpleNamespace(
            recovered=True, page=PageState(kind=PageKind.CHAT),
        )

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, recovery=recovery, allow_read=True, include_history=False,
        )

        self.assertIs(opened["view"], view)
        actions.open_conversation.assert_called_once_with(row.ref, timeout_s=unittest.mock.ANY)
        recovery.recover.assert_called_once_with(
            expected_page=PageKind.CHAT, target=row.ref,
            stage="capture_open", reason="dialog_present",
        )
        # 恢复后动作层只读一次目标聊天，返回视口即被采集复用，不再二次读取。
        self.assertEqual(actions.read_conversation.call_args_list, [
            call(expected_ref=row.ref, timeout_s=unittest.mock.ANY),
        ])
        actions.return_to.assert_not_called()

    def test_batch_capture_always_opens_without_target_page_probe(self):
        """批量模式在聊天或列表起点均先打开并复用返回视口，不再二次读取。"""

        for kind in (PageKind.CHAT, PageKind.MESSAGES):
            with self.subTest(kind=kind):
                ctx, row, view, actions = self._capture_fixture(kind)
                row = replace(row, unread=True)

                opened = unread_capture.begin_capture_unread(
                    ctx, actions, row, allow_read=False, include_history=False,
                )

                self.assertIs(opened["view"], view)
                self.assertEqual(actions.mock_calls, [
                    call.open_conversation(row.ref, timeout_s=unittest.mock.ANY),
                ])
                actions.read_conversation.assert_not_called()

    def test_target_capture_does_not_retry_other_or_unknown_read_errors(self):
        """非身份读取错误和未知结果原样抛出，不返回列表或重开会话。"""

        for reason, effect in (
            ("read_failed", False), ("timeout", True),
            ("identity_mismatch", True), ("identity_unavailable", True),
        ):
            with self.subTest(reason=reason, effect=effect):
                ctx, row, _, actions = self._capture_fixture(PageKind.CHAT)
                error = BossActionError(
                    reason=reason, page=PageState(kind=PageKind.CHAT), trace_id=None,
                    operation_id=ctx.operation_id, effect_may_have_occurred=effect,
                )
                actions.read_conversation.side_effect = error

                with self.assertRaises(BossActionError) as raised:
                    unread_capture.begin_capture_unread(
                        ctx, actions, row, allow_read=True, include_history=False,
                    )

                self.assertIs(raised.exception, error)
                actions.read_conversation.assert_called_once()
                actions.return_to.assert_not_called()
                actions.open_conversation.assert_not_called()

    def test_target_summary_keeps_read_state_and_routes_around_list_scan(self):
        """显式目标保留已读状态，并从识页直达目标装载与会话收尾。"""

        summary = unread_graph._summary_payload(
            ConversationSummary(ref=self._ref(), kind=ConversationKind.HR, unread=False)
        )
        restored = unread_graph._summary_from_payload(summary)

        self.assertFalse(restored.unread)
        self.assertEqual(
            unread_graph._route_after_identify({"target_conversation": self.CONVERSATION_KEY}),
            "load_target",
        )
        self.assertEqual(
            unread_graph._route_after_finish({"target_conversation": self.CONVERSATION_KEY}),
            "finalize",
        )

    def test_run_target_graph_starts_with_saved_conversation_and_fake_actions(self):
        """目标图续跑清除旧恢复控制，加载已保存会话并抵达假设备打开步骤。"""

        from database.models import HRConversation

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "business.sqlite3"
            connection = open_db(db_path)
            with transaction(connection):
                insert_model(connection, HRConversation(
                    conversation_key=self.CONVERSATION_KEY, platform="boss",
                    contact_name=self.CONTACT, company=self.COMPANY, position="合成职位",
                ))
            opened_refs = []

            class FakeDevice:
                """仅返回合成前台信息，不连接 ADB。"""

                def get_foreground_app(self, **kwargs):
                    return SimpleNamespace(
                        package="com.hpbr.bosszhipin", activity="SyntheticActivity",
                    )

            class FakeActions:
                """让图完成识页和目标加载，并在打开边界安全暂停。"""

                boss_package = "com.hpbr.bosszhipin"
                device = FakeDevice()

                def read_page_snapshot(self, *, timeout_s):
                    """返回合成识页及 XML，支持图入口的快照合同。"""
                    return self.inspect_page(timeout_s=timeout_s), "<hierarchy/>"

                def inspect_page(self, *, timeout_s):
                    return PageState(kind=PageKind.MESSAGES, package=self.boss_package)

                def open_conversation(self, ref, *, timeout_s):
                    opened_refs.append(ref)
                    raise BossActionError(
                        reason="synthetic_open_boundary", page=None, trace_id=None,
                        operation_id="op-target-startup", effect_may_have_occurred=False,
                    )

            try:
                settings = replace(
                    Settings(), db_path=str(db_path),
                    trace_log_dir=str(Path(directory) / "logs"),
                )
                with unread_graph.checkpoint_session(db_path) as saver:
                    graph = unread_graph.build_unread_graph(_visual_runtime(), saver)
                    graph.update_state(unread_graph.graph_config("op-target-startup"), {
                        "stage": "recover", "status": "paused", "finished": True,
                        "terminal": "paused", "recover_stage": "open_capture",
                        "recover_expected_page": "chat", "recover_reason": "timeout",
                        "recover_target_stage": "open_capture",
                        "recover_device_failure": {"reason": "timeout", "page_kind": "chat"},
                    }, as_node="open_capture")
                result = unread_graph.run_unread_graph(
                    connection,
                    ctx=RunContext(
                        connection=connection, operation_id="op-target-startup",
                        max_seconds=60,
                    ),
                    actions=FakeActions(), settings=settings, profile=self._profile(),
                    business_db_path=db_path, target_conversation=self.CONVERSATION_KEY,
                    keyboard_package="synthetic.ime", max_seconds=60,
                    recovery_dir=Path(directory) / "recovery",
                )
            finally:
                connection.close()

        self.assertEqual(len(opened_refs), 1)
        self.assertEqual(opened_refs[0], ConversationRef(
            contact=self.CONTACT, company=self.COMPANY, job="合成职位",
        ))
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["reason"], "synthetic_open_boundary")
        self.assertTrue(result["resumed"])
        self.assertIsNone(result["recover_stage"])
        self.assertIsNone(result["recovery_reason"])
        self.assertEqual(result["recovery_attempts"], 0)

    def test_action_confirmation_requires_only_attachment_or_contact_review(self):
        """固定确认语只延迟附件/联系方式单一人工原因，薪资混合原因不匹配。"""

        base = {"intent": "needs_human", "response_mode": "human_review"}
        self.assertTrue(unread_graph._action_confirmation_required({
            **base, "human_reason_codes": ["attachment_action_requires_todo"],
        }))
        self.assertTrue(unread_graph._action_confirmation_required({
            **base, "human_reason_codes": ["contact_exchange_requires_todo"],
        }))
        self.assertFalse(unread_graph._action_confirmation_required({
            **base, "human_reason_codes": [
                "attachment_action_requires_todo", "salary_requires_human",
            ],
        }))
        self.assertFalse(unread_graph._action_confirmation_required({
            **base, "human_reason_codes": ["suspicious_information_request"],
        }))

    def test_fixed_action_confirmation_needs_authorization(self):
        """至少一个顶部动作授权才允许固定确认语，结果不影响该措辞。"""

        self.assertFalse(unread_graph._attachment_confirmation_authorized({
            "resume_state": "unknown", "wechat_state": "not_performed",
            "phone_state": "skipped",
        }))
        for action in ("resume", "wechat", "phone"):
            with self.subTest(action=action):
                self.assertTrue(unread_graph._attachment_confirmation_authorized({
                    "top_authorized": True, f"{action}_state": "unknown",
                }))
        # 薪资低于底线时顶部动作整体跳过，不得声称简历已发送。
        self.assertFalse(unread_graph._attachment_confirmation_authorized({
            "top_authorized": True, "skip_top_actions": True,
        }))
        self.assertEqual(
            unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
            "简历已经发您了，方便的话我们可以进一步沟通。",
        )
        self.assertIsNone(re.search(r"\d", unread_graph.ATTACHMENT_CONTACT_CONFIRMATION))
        profile = SimpleNamespace(identity=SimpleNamespace(disclosure="合成披露身份"))
        with patch.object(unread_graph.records, "load_hr_capture", return_value={}), \
                patch.object(unread_helpers, "_disclosure_status", return_value="unknown"):
            reply = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                None, "synthetic-capture", profile,
            )
            numeric_disclosure = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                None, "synthetic-capture",
                SimpleNamespace(identity=SimpleNamespace(disclosure="合成披露2")),
            )
            numeric_body = unread_graph._confirmation_reply_text(
                "已发送2份材料。",
                None, "synthetic-capture", profile,
            )
            long_disclosure = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                None, "synthetic-capture",
                SimpleNamespace(identity=SimpleNamespace(disclosure="合成" * 1_000)),
            )
            default_reply = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                None, "synthetic-capture",
                SimpleNamespace(identity=SimpleNamespace(
                    disclosure=DEFAULT_DISCLOSURE_TEXT,
                )),
            )
        self.assertEqual(
            reply, unread_graph.ATTACHMENT_CONTACT_CONFIRMATION + "合成披露身份",
        )
        self.assertEqual(
            default_reply,
            unread_graph.ATTACHMENT_CONTACT_CONFIRMATION + DEFAULT_DISCLOSURE_TEXT,
        )
        self.assertIn("独立开发", default_reply)
        self.assertIn("非 BOSS 直聘官方功能", default_reply)
        self.assertIn("项目实现：https://github.com/bin448482/job-agent", default_reply)
        self.assertEqual(
            default_reply.count("https://github.com/bin448482/job-agent"), 1,
        )
        self.assertEqual(
            numeric_disclosure,
            unread_graph.ATTACHMENT_CONTACT_CONFIRMATION + "合成披露2",
        )
        self.assertIsNone(numeric_body)
        self.assertIsNone(long_disclosure)

    def _view(self) -> ConversationView:
        """只含一条出站和一条入站的合成聊天视口。"""

        return ConversationView(
            ref=self._ref(),
            messages=(
                Message(message_id="m1", direction=MessageDirection.OUTBOUND,
                        type=MessageType.TEXT, content="您好", order=0),
                Message(message_id="m2", direction=MessageDirection.INBOUND,
                        type=MessageType.TEXT, content="方便聊一下吗", order=1),
            ),
            read_scope="current_viewport",
            latest_tail_visible=True,
            history_start_visible=False,
        )

    def test_hash_target_reproduces_input_invalid(self):
        """把证据哈希键当决策目标会复现 input_invalid，证明修复点。"""

        from workflows.boss.hr_decision import decide_hr_intent
        from workflows.boss.unread_capture import _target_message_key
        from workflows.boss.unread_messages import _model_result

        view = self._view()
        profile = self._profile()
        settings = Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )
        evidence_key = _target_message_key(
            list(view.messages), ref=self._ref(),
            conversation_key=self.CONVERSATION_KEY, history_start=False,
        )
        self.assertTrue(evidence_key and evidence_key.startswith("boss:unread:"))
        output = {
            "intent": "interested", "response_mode": "draft", "sub_intents": [],
            "evidence": [{"message_key": "m2", "quote": "方便聊一下吗"}],
            "reply_text": "好的，简单聊聊这个岗位",
            "human_reason": "", "human_reason_codes": [],
            "used_fact_keys": [], "missing_fact_keys": [],
        }

        def transport(_url, _headers, _body, _timeout):
            """返回固定合规模型输出的 JSON 封套。"""

            content = json.dumps(output, ensure_ascii=False)
            return 200, json.dumps(
                {"choices": [{"message": {"content": content}}]}, ensure_ascii=False,
            ).encode("utf-8")

        ok_params, ok_text = _model_result(
            view, profile, settings, "m2", "disclosed", transport=transport,
            prompt_dir=None, decision_adapter=decide_hr_intent,
        )
        self.assertIsNone(ok_params.get("model_error_code"))
        self.assertEqual(ok_params.get("response_mode"), "draft")
        self.assertTrue(ok_text)

        bad_params, bad_text = _model_result(
            view, profile, settings, evidence_key, "disclosed", transport=transport,
            prompt_dir=None, decision_adapter=decide_hr_intent,
        )
        self.assertEqual(bad_params.get("model_error_code"), "input_invalid")
        self.assertIsNone(bad_text)


def _visual_result(route="proceed", observed_page="chat"):
    """构造一个脱敏视觉审核结果，供兜底策略测试断言是否发起请求。"""

    status = "passed" if route == "proceed" else route
    observation = SimpleNamespace(observed_page=observed_page, identity="not_applicable")
    return VisualReviewResult(
        status=status, route=route, reason=None, observation=observation,
        frames=(), image_bytes=0,
    )


def _fake_frame(kind=PageKind.CHAT, verified=True, reference="frame-1"):
    """构造采集帧替身：页面类别、前台核验与证据引用足以驱动节点判定。"""

    return SimpleNamespace(
        page=PageState(kind=kind),
        input=SimpleNamespace(foreground=SimpleNamespace(capture_verified=verified)),
        reference=reference,
        ui_xml="<hierarchy/>",
        dimensions=(1080, 1920),
    )


def _reusable_saved_frame(
    *, contact="合成联系人", company="合成公司", reference="frame-top",
):
    """构造可纯本地复用的已存帧：聊天页、前台包、尺寸、顶部控件与身份都齐全。"""

    ui_xml = (
        "<hierarchy>"
        f'<node resource-id="com.example/tv_title" text="{contact}" />'
        f'<node resource-id="com.example/tv_company_name" text="{company}" />'
        '<node resource-id="com.example/mTextView" text="发简历" />'
        '<node resource-id="com.example/mTextView" text="换微信" />'
        '<node resource-id="com.example/mTextView" text="换电话" />'
        "</hierarchy>"
    )
    return SimpleNamespace(
        page=PageState(kind=PageKind.CHAT),
        input=SimpleNamespace(foreground=SimpleNamespace(
            capture_verified=True, package="com.hpbr.bosszhipin")),
        reference=reference,
        ui_xml=ui_xml,
        dimensions=(1080, 1920),
    )


def _no_device_actions():
    """构造一个任何设备动作都会报错的假 actions，并统计被调用次数。"""

    calls = {
        "inspect_page": 0, "read_conversation": 0, "get_screen_size": 0,
        "dump_ui": 0, "screenshot": 0, "tap": 0, "swipe": 0,
    }

    def counter(name):
        def run(*_a, **_k):
            calls[name] += 1
            raise AssertionError(f"unexpected device action: {name}")
        return run

    device = SimpleNamespace(
        trace=SimpleNamespace(trace_id="synthetic-trace"),
        get_screen_size=counter("get_screen_size"),
        dump_ui=counter("dump_ui"),
        screenshot=counter("screenshot"),
        tap=counter("tap"),
        swipe=counter("swipe"),
    )
    actions = SimpleNamespace(
        boss_package="com.hpbr.bosszhipin",
        device=device,
        inspect_page=counter("inspect_page"),
        read_conversation=counter("read_conversation"),
    )
    return actions, calls


def _visual_runtime(*, mode="fallback", actions=None, visual=None, counts=None):
    """用真实 ``_UnreadRuntime`` 装配测试运行时，复用其计数、计时与缓存方法。"""

    def default_load_frame(*_args, **_kwargs):
        raise AssertionError("load_frame should not be called in this scenario")

    return unread_graph._UnreadRuntime(
        ctx=RunContext(connection=None, operation_id="op-visual", max_seconds=120),
        actions=actions or SimpleNamespace(boss_package="com.hpbr.bosszhipin"),
        settings=replace(Settings(), visual_review_mode=mode),
        profile=SimpleNamespace(),
        authorize_replies=False,
        authorize_delete_rejected=False,
        authorize_actions={"resume": True, "wechat": True, "phone": True},
        keyboard_package="synthetic.ime",
        decision_adapter=None,
        holding_adapter=None,
        transport=None,
        prompt_dir=None,
        business_db_path="synthetic.sqlite3",
        checkpoint=SimpleNamespace(update=lambda *a, **k: None, summary=lambda: {}),
        ui_recovery=SimpleNamespace(
            evidence_count=0, evidence_root=Path("synthetic"),
            recover=lambda **k: None,
        ),
        visual=visual or SimpleNamespace(
            sequence=0, load_frame=default_load_frame, save=lambda *a, **k: "ref",
        ),
        counts=counts if counts is not None else unread_graph._base_counts(),
        recovery={"filter_restore": {"status": "not_required", "reason": None}},
        max_conversations=None,
        max_seconds=120,
    )


class VisualFallbackModeTests(unittest.TestCase):
    """验证程序优先、模型兜底的视觉审核策略与各审核点结构确定性判定。"""

    REF = ConversationRef(contact="合成联系人", company="合成公司")

    def test_open_messages_reads_structure_without_screenshot_and_keeps_identity(self):
        """入口不截图仍解析筛选状态及会话身份；后续扫描保留默认截图读取。"""

        from actions.device.trace import TraceContext
        from tests.test_boss_messages import _FakeDevice, _actions, _messages_xml

        for active in (False, True):
            with self.subTest(active=active), tempfile.TemporaryDirectory() as log_dir:
                device = _FakeDevice(TraceContext.create("entry-list", log_dir=log_dir),
                                     [_messages_xml(filter_active=active)])
                actions = _actions(device)
                runtime = _visual_runtime(actions=actions)
                node = unread_graph._UnreadGraphNodes(runtime)
                page = PageState(PageKind.MESSAGES, actions.boss_package, ".MainActivity")
                with patch.object(actions, "open_messages", return_value=page):
                    opened = node.open_messages({})
                listing = runtime.get_scratch(opened["filter_listing_handle"])
                self.assertEqual(opened["original_filter_active"], active)
                self.assertEqual(opened["current_filter_active"], active)
                self.assertFalse(opened["filter_control_absent"])
                self.assertEqual(listing.items[0].ref.contact, "张三")
                self.assertEqual(listing.items[0].ref.company, "示例公司")
                self.assertEqual(listing.items[0].ref.message_id, sha256("你好，最近怎么样".encode()).hexdigest())
                self.assertTrue(listing.ui_xml)
                self.assertEqual(device.dump_count, 1)
                self.assertNotIn("screenshot", [c[0] for c in device.calls])
                node.scan_list(opened)
                self.assertIn("screenshot", [c[0] for c in device.calls])

    def test_identify_page_stores_snapshot_only_in_runtime_scratch(self):
        """识页及检查点语义保持，图状态只含句柄，不含 XML 或列表正文。"""

        for kind in (PageKind.MESSAGES, PageKind.LOGIN, PageKind.UNKNOWN, PageKind.DIALOG):
            with self.subTest(kind=kind):
                snapshot = (PageState(kind, "com.hpbr.bosszhipin", ".MainActivity"),
                            "<synthetic-private-page/>")
                actions = SimpleNamespace(read_page_snapshot=MagicMock(return_value=snapshot))
                runtime = _visual_runtime(actions=actions)
                runtime.checkpoint.update = MagicMock()
                old_handle = runtime.put_scratch("expired page")
                node = unread_graph._UnreadGraphNodes(runtime)
                with patch.object(node, "_pending_surface", return_value="resume"):
                    result = node.identify_page({"page_snapshot_handle": old_handle})
                self.assertEqual(result["page_kind"], kind.value)
                self.assertEqual(result["surface_action"], "resume" if kind == PageKind.DIALOG else None)
                handle = result["page_snapshot_handle"]
                self.assertEqual(runtime.get_scratch(handle), snapshot)
                self.assertIsNone(runtime.get_scratch(old_handle))
                self.assertNotIn(snapshot[1], json.dumps(result))
                self.assertNotIn(snapshot[1], str(runtime.checkpoint.update.call_args))
                self.assertEqual(runtime.checkpoint.update.call_args.args[0], "page_identified")
                actions.read_page_snapshot.assert_called_once()

    def test_open_messages_passes_snapshot_and_list_handles_to_next_actions(self):
        """顺序消费识页和列表证据；重启、淘汰或错误类型句柄传 None 回退。"""

        for case in ("fresh", "missing", "evicted", "wrong_type"):
            with self.subTest(case=case):
                page = PageState(PageKind.MESSAGES, "com.hpbr.bosszhipin", ".MainActivity")
                snapshot = (page, "<synthetic-private-page/>")
                listing = ListPage(items=(), page=page, filter_active=False,
                                   ui_xml="<synthetic-private-list/>")
                filtered = replace(listing, filter_active=True, filter_mode="unread")
                actions = SimpleNamespace(
                    open_messages=MagicMock(return_value=page),
                    set_conversation_filter=MagicMock(return_value=filtered),
                )
                runtime = _visual_runtime(actions=actions)
                runtime.checkpoint.update = MagicMock()
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {}
                if case != "missing":
                    state["page_snapshot_handle"] = runtime.put_scratch(
                        "invalid snapshot" if case == "wrong_type" else snapshot)
                    if case == "evicted":
                        runtime.drop_scratch(state["page_snapshot_handle"])
                with patch.object(unread_nodes_entry, "_read_message_list", return_value=listing) as read_list:
                    opened = node.open_messages(state)
                self.assertEqual(opened["stage"], "messages_ready")
                self.assertEqual(actions.open_messages.call_args.kwargs["before"],
                                 snapshot if case == "fresh" else None)
                read_list.assert_called_once_with(
                    runtime.ctx, actions, runtime.recovery, runtime.ui_recovery,
                    include_screenshot=False,
                )
                self.assertIsNone(runtime.get_scratch(state.get("page_snapshot_handle")))
                self.assertIsNone(opened["page_snapshot_handle"])
                handle = opened["filter_listing_handle"]
                self.assertIs(runtime.get_scratch(handle), listing)
                self.assertNotIn(listing.ui_xml, json.dumps(opened))
                self.assertNotIn(listing.ui_xml, str(runtime.checkpoint.update.call_args))
                if case == "evicted":
                    runtime.drop_scratch(handle)
                elif case == "wrong_type":
                    runtime.drop_scratch(handle)
                    opened["filter_listing_handle"] = runtime.put_scratch("invalid listing")
                elif case == "missing":
                    runtime.drop_scratch(handle)
                    opened.pop("filter_listing_handle")
                applied = node.apply_filter(opened)
                self.assertIs(actions.set_conversation_filter.call_args.kwargs["before"],
                              listing if case == "fresh" else None)
                self.assertEqual(applied["stage"], "filter_applied")
                actions.set_conversation_filter.assert_called_once()
                self.assertIsNone(applied["filter_listing_handle"])
                self.assertEqual(runtime.scratch, {})

    def test_filter_list_handle_is_released_on_bypass_and_unconfirmed_result(self):
        """筛选保持、已应用、缺控件及未确认错误都释放入口证据，不缓存失败结果。"""

        for case in ("absent", "preserved", "touched", "unknown", "mode", "active", "error"):
            with self.subTest(case=case):
                listing = ListPage(items=(), page=PageState(PageKind.MESSAGES),
                                   filter_active=True, filter_mode="unread", ui_xml="<private/>")
                action = MagicMock(return_value=listing)
                runtime = _visual_runtime(actions=SimpleNamespace(set_conversation_filter=action))
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {"original_filter_active": False,
                         "filter_listing_handle": runtime.put_scratch(listing)}
                if case == "absent":
                    state["filter_control_absent"] = True
                elif case == "preserved":
                    state["original_filter_active"] = True
                elif case == "touched":
                    state["filter_touched"] = True
                elif case == "unknown":
                    state["original_filter_active"] = None
                elif case == "mode":
                    action.return_value = replace(listing, filter_mode="all")
                elif case == "active":
                    action.return_value = replace(listing, filter_active=False)
                else:
                    action.side_effect = BossActionError(
                        reason="filter_application_unconfirmed", page=listing.page,
                        trace_id="synthetic", operation_id="synthetic", effect_may_have_occurred=True,
                    )
                result = node.apply_filter(state)
                self.assertEqual(runtime.scratch, {})
                self.assertIsNone(result["filter_listing_handle"])
                self.assertIsNone(runtime.take_prefetched_listing())
                self.assertEqual(action.call_count, int(case in {"mode", "active", "error"}))
                expected = {"unknown": "filter_state_unavailable", "mode": "unread_filter_unconfirmed",
                            "active": "unread_filter_unconfirmed", "error": "filter_application_unconfirmed"}
                if case in expected:
                    self.assertEqual(result["reason"], expected[case])
                    self.assertEqual(runtime.counts["filter_applied"], 0)

    def test_apply_filter_takes_over_leftover_unread_filter(self):
        """上次运行留下的未读筛选按本次已应用处理，仍只在结束时清除。"""

        listing = ListPage(items=(), page=PageState(PageKind.MESSAGES),
                           filter_active=True, filter_mode="unread", ui_xml="<private/>")
        runtime = _visual_runtime(actions=SimpleNamespace(
            set_conversation_filter=MagicMock(return_value=listing)))
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {"original_filter_active": True,
                 "filter_listing_handle": runtime.put_scratch(listing)}
        with patch.object(node, "_leftover_unread_filter", return_value=True), \
                patch.object(node, "_preserve_existing_filter",
                             side_effect=AssertionError("must not preserve")):
            result = node.apply_filter(state)

        self.assertEqual(result["stage"], "filter_applied")
        self.assertFalse(result["original_filter_active"])
        self.assertTrue(result["filter_touched"])
        self.assertEqual(runtime.counts["cleared_preexisting_filter"], 1)
        self.assertIs(runtime.take_prefetched_listing(), listing)
        self.assertEqual(runtime.recovery["filter_restore"]["status"], "pending")

    def test_apply_filter_keeps_user_filter_when_record_is_not_ours(self):
        """断点记录显示原筛选本就开启时仍按用户筛选保留，不改写状态。"""

        listing = ListPage(items=(), page=PageState(PageKind.MESSAGES),
                           filter_active=True, filter_mode=None, ui_xml="<private/>")
        runtime = _visual_runtime(actions=SimpleNamespace(
            set_conversation_filter=MagicMock(return_value=listing)))
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {"original_filter_active": True,
                 "filter_listing_handle": runtime.put_scratch(listing)}
        with patch.object(node, "_leftover_unread_filter", return_value=False):
            result = node.apply_filter(state)

        self.assertEqual(result["stage"], "filter_applied")
        self.assertIsNone(result.get("original_filter_active"))
        self.assertEqual(runtime.counts["cleared_preexisting_filter"], 0)
        self.assertEqual(runtime.recovery["filter_restore"]["status"], "preserved")

    def test_message_list_screenshot_flag_survives_read_recovery(self):
        """普通读取、弹窗恢复与只读故障重读均透传截图选项，默认仍采集截图。"""

        from workflows.boss import unread_messages

        for include_screenshot in (True, False):
            for path in ("direct", "dialog", "read_fault"):
                with self.subTest(include_screenshot=include_screenshot, path=path):
                    listing = ListPage(items=(), page=PageState(PageKind.MESSAGES))
                    action = MagicMock(return_value=listing)
                    if path != "direct":
                        action.side_effect = [BossActionError(
                            reason="synthetic_read_failure",
                            page=PageState(PageKind.DIALOG if path == "dialog" else PageKind.MESSAGES),
                            trace_id="synthetic", operation_id="synthetic",
                        ), listing]
                    runtime = _visual_runtime(actions=SimpleNamespace(
                        read_conversation_list=action,
                        inspect_page=MagicMock(return_value=listing.page),
                    ))
                    recovery = {"attempts": 0, "events": []}
                    ui_recovery = SimpleNamespace(recover=MagicMock(return_value=SimpleNamespace(
                        recovered=True, page=listing.page,
                    )))
                    diagnosis = SimpleNamespace(recovery_action="reread", to_dict=lambda: {})
                    with patch.object(unread_messages, "diagnose_runtime_fault", return_value=diagnosis):
                        options = {} if include_screenshot else {"include_screenshot": False}
                        result = unread_messages._read_message_list(
                            runtime.ctx, runtime.actions, recovery, ui_recovery, **options,
                        )
                    self.assertIs(result, listing)
                    self.assertEqual(action.call_count, 1 if path == "direct" else 2)
                    self.assertEqual(
                        [c.kwargs["include_screenshot"] for c in action.call_args_list],
                        [include_screenshot] * action.call_count,
                    )

    def test_return_list_saves_structure_handle_and_restores_at_limit(self):
        """继续扫描读带截图列表供复用；会话上限只读结构，均保存随机句柄供恢复。"""

        for limit in (None, 1):
            with self.subTest(limit=limit):
                listing = ListPage(
                    items=(), filter_active=True, ui_xml="<synthetic-private-list/>",
                    page=PageState(PageKind.MESSAGES),
                )
                restored = replace(listing, filter_active=False)
                actions = SimpleNamespace(
                    return_to=MagicMock(return_value=listing.page),
                    read_conversation_list=MagicMock(return_value=listing),
                    restore_conversation_filter=MagicMock(return_value=restored),
                )
                runtime = _visual_runtime(actions=actions)
                runtime.max_conversations = limit
                runtime.checkpoint.update = MagicMock()
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {"conversation_attempts": 1, "original_filter_active": False,
                         "filter_touched": True}
                result = node.return_list(state)
                self.assertEqual(result["stage"], "messages_ready" if limit is None else "conversation_limit")
                # 继续扫描需要截图证据判定未读；会话上限只读结构并把视口留给筛选恢复。
                self.assertEqual(
                    actions.read_conversation_list.call_args.kwargs["include_screenshot"],
                    limit is None,
                )
                handle = result["filter_listing_handle"]
                self.assertIs(runtime.get_scratch(handle), listing)
                self.assertNotIn(listing.ui_xml, json.dumps(result))
                self.assertNotIn(listing.ui_xml, str(runtime.checkpoint.update.call_args))
                state.update(result)
                if limit is not None:
                    self.assertEqual(unread_graph._route_after_return(state), "restore_filter")
                with patch.object(node, "_capture") as capture, patch.object(node, "_review") as review:
                    restored_result = node.restore_filter(state)
                self.assertIs(actions.restore_conversation_filter.call_args.kwargs["before"], listing)
                self.assertIsNone(runtime.get_scratch(handle))
                self.assertIsNone(restored_result["filter_listing_handle"])
                self.assertEqual(restored_result["stage"], "filter_restored")
                self.assertEqual(runtime.counts["filter_restored"], 1)
                self.assertEqual(runtime.counts["visual_review_skipped"], 1)
                capture.assert_not_called()
                review.assert_not_called()
                self.assertEqual(runtime.checkpoint.update.call_args.args[0], "filter_restored")

    def test_return_list_scan_reuses_listing_and_hands_it_to_open(self):
        """返回列表后只读一次带截图列表；扫描复用该视口并把句柄交给打开动作。"""

        page = PageState(PageKind.MESSAGES, "com.hpbr.bosszhipin", ".MainActivity")
        unread_row = ConversationSummary(
            ref=ConversationRef(contact="合成联系人", company="合成公司"),
            kind=ConversationKind.HR, unread=True, bounds=(0, 0, 100, 100),
        )
        read_row = ConversationSummary(
            ref=ConversationRef(contact="合成已读", company="合成已读公司"),
            kind=ConversationKind.HR, unread=False, bounds=(0, 100, 100, 200),
        )
        listing = ListPage(
            items=(read_row, unread_row), page=page, filter_active=True,
            ui_xml="<synthetic-private-list/>", viewport_id="v1",
        )
        actions = SimpleNamespace(
            boss_package="com.hpbr.bosszhipin",
            return_to=MagicMock(return_value=page),
            read_conversation_list=MagicMock(return_value=listing),
            open_conversation=MagicMock(return_value=None),
        )
        runtime = _visual_runtime(actions=actions)
        runtime.checkpoint.update = MagicMock()
        runtime.ui_recovery.begin_target = MagicMock()
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {"conversation_attempts": 1, "original_filter_active": False,
                 "filter_touched": True, "handled": []}

        returned = node.return_list(state)
        self.assertEqual(returned["stage"], "messages_ready")
        actions.read_conversation_list.assert_called_once()
        self.assertTrue(
            actions.read_conversation_list.call_args.kwargs["include_screenshot"]
        )
        state.update(returned)
        scanned = node.scan_list(state)
        self.assertIsNotNone(scanned["candidate"])
        # 扫描直接复用返回视口，没有第二次读取列表。
        self.assertEqual(actions.read_conversation_list.call_count, 1)
        handle = scanned["candidate_listing_handle"]
        self.assertIs(runtime.get_scratch(handle), listing)
        self.assertIsNone(runtime.get_scratch(returned["messages_listing_handle"]))

        state.update(scanned)
        with patch.object(
            unread_nodes_capture, "begin_capture_unread",
            side_effect=records.RecordError("synthetic_stop"),
        ) as begin:
            node.open_capture(state)
        self.assertIs(begin.call_args.kwargs["listing"], listing)
        self.assertIsNone(runtime.get_scratch(handle))

    def test_return_list_passes_sent_chat_evidence_and_reuses_returned_list_xml(self):
        """返回列表透传发送后聊天证据并在列表读取复用返回时新鲜 XML；失效不复用。"""

        chat_page = PageState(
            PageKind.CHAT, "com.hpbr.bosszhipin", "ChatRoomActivity")
        messages_page = PageState(
            PageKind.MESSAGES, "com.hpbr.bosszhipin", ".MainActivity")
        chat_xml = "<synthetic-private-chat-window/>"
        messages_xml = "<synthetic-private-messages-list/>"
        for case in ("match", "conversation_mismatch"):
            with self.subTest(case=case):
                listing = ListPage(
                    items=(), page=messages_page, filter_active=True,
                    ui_xml=messages_xml, viewport_id="v1",
                )
                calls = []

                class _ReuseActions:
                    """带快照返回与 before 列表读取的合成动作替身。"""

                    boss_package = "com.hpbr.bosszhipin"

                    def return_to_snapshot(
                        self, target, *, timeout_s, before=None,
                    ):
                        """记录返回参数并返回消息列表页面与 XML。"""

                        calls.append(("return_to", target, before))
                        return messages_page, messages_xml

                    def read_conversation_list(
                        self, *, timeout_s, include_screenshot=True, before=None,
                    ):
                        """记录列表读取参数并返回固定视口。"""

                        calls.append((
                            "read_list", before, include_screenshot,
                        ))
                        return listing

                actions = _ReuseActions()
                runtime = _visual_runtime(actions=actions)
                runtime.checkpoint.update = MagicMock()
                stored_key = "conv-1" if case == "match" else "conv-other"
                runtime.return_to_before = (stored_key, chat_page, chat_xml)
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {
                    "conversation_key": "conv-1",
                    "conversation_attempts": 1,
                    "original_filter_active": False,
                    "filter_touched": True,
                }

                result = node.return_list(state)

                self.assertEqual(result["stage"], "messages_ready")
                expected_before = (
                    (chat_page, chat_xml) if case == "match" else None
                )
                self.assertEqual(calls[0], ("return_to", "messages", expected_before))
                self.assertEqual(
                    calls[1], ("read_list", (messages_page, messages_xml), True))
                self.assertNotIn(chat_xml, json.dumps(result, ensure_ascii=False))
                self.assertNotIn(messages_xml, json.dumps(result, ensure_ascii=False))
                self.assertNotIn(
                    messages_xml, str(runtime.checkpoint.update.call_args))
                self.assertIsNone(runtime.return_to_before)

    def test_restore_filter_missing_or_invalid_handle_uses_fallback(self):
        """旧检查点、进程重启或 scratch 类型不符时传 None，让动作完整读取。"""

        for key in ("filter_listing_handle", "restore_filter_listing_handle"):
            for case in ("missing", "evicted", "wrong_type"):
                with self.subTest(key=key, case=case):
                    restored = ListPage(items=(), filter_active=False, page=PageState(PageKind.MESSAGES))
                    action = MagicMock(return_value=restored)
                    runtime = _visual_runtime(actions=SimpleNamespace(restore_conversation_filter=action))
                    state = {"filter_touched": True, "original_filter_active": False}
                    if case != "missing":
                        state[key] = runtime.put_scratch("synthetic wrong value")
                        if case == "evicted":
                            runtime.drop_scratch(state[key])
                    result = unread_graph._UnreadGraphNodes(runtime).restore_filter(state)
                    self.assertIsNone(action.call_args.kwargs["before"])
                    self.assertEqual(result["stage"], "filter_restored")
                    self.assertEqual(runtime.scratch, {})
                    self.assertIsNone(result["restore_filter_listing_handle"])
                    self.assertIsNone(result["filter_listing_handle"])

    def test_restore_filter_prioritizes_skip_handle_and_releases_both(self):
        """拒绝跳过证据优先；缺失或类型不符时使用普通返回证据，旁路不消费。"""

        for case in ("fresh", "evicted", "wrong_type", "untouched", "preserved"):
            with self.subTest(case=case):
                listing = ListPage(items=(), filter_active=True, page=PageState(PageKind.MESSAGES))
                action = MagicMock(return_value=replace(listing, filter_active=False))
                runtime = _visual_runtime(actions=SimpleNamespace(restore_conversation_filter=action))
                ordinary = replace(listing, ui_xml="<ordinary/>")
                state = {"filter_touched": case != "untouched", "original_filter_active": case == "preserved",
                         "filter_listing_handle": runtime.put_scratch(ordinary),
                         "restore_filter_listing_handle": runtime.put_scratch(
                             "invalid" if case == "wrong_type" else listing)}
                if case == "evicted":
                    runtime.drop_scratch(state["restore_filter_listing_handle"])
                with patch.object(runtime, "get_scratch", wraps=runtime.get_scratch) as get:
                    result = unread_graph._UnreadGraphNodes(runtime).restore_filter(state)
                if case in {"untouched", "preserved"}:
                    action.assert_not_called()
                    get.assert_not_called()
                else:
                    self.assertIs(action.call_args.kwargs["before"],
                                  listing if case == "fresh" else ordinary)
                self.assertEqual(result["stage"], "filter_restored")
                self.assertEqual(runtime.scratch, {})
                self.assertIsNone(result["restore_filter_listing_handle"])
                self.assertIsNone(result["filter_listing_handle"])

    def test_restore_filter_always_and_indeterminate_structure_call_visual(self):
        """always 保持视觉审核；fallback 对非列表、未知或仍筛选的结构继续审核。"""

        for mode, kind, active in (
            ("always", PageKind.MESSAGES, False),
            ("fallback", PageKind.UNKNOWN, False),
            ("fallback", PageKind.MESSAGES, None),
            ("fallback", PageKind.MESSAGES, True),
        ):
            with self.subTest(mode=mode, kind=kind, active=active):
                listing = ListPage(items=(), page=PageState(kind), filter_active=active)
                runtime = _visual_runtime(mode=mode, actions=SimpleNamespace(
                    restore_conversation_filter=MagicMock(return_value=listing),
                ))
                node = unread_graph._UnreadGraphNodes(runtime)
                with patch.object(node, "_capture", return_value=_fake_frame(PageKind.MESSAGES)) as capture, \
                        patch.object(node, "_review", return_value=_visual_result(observed_page="filter_restored")) as review:
                    result = node.restore_filter({"filter_touched": True})
                self.assertEqual(result["stage"], "filter_restored")
                self.assertEqual(runtime.counts["filter_restored"], 1)
                capture.assert_called_once()
                review.assert_called_once()

    def test_restore_filter_failures_keep_pause_reason_and_release_handle(self):
        """动作失败、无截图与视觉未确认保留原暂停原因，所有分支均释放列表证据。"""

        for case, reason in (
            ("action", "filter_restore_unconfirmed"),
            ("exception", "filter_restore_unconfirmed"),
            ("frame", "visual_frame_unavailable"),
            ("review", "filter_restore_visual_unconfirmed"),
        ):
            with self.subTest(case=case):
                listing = ListPage(items=(), page=PageState(PageKind.MESSAGES), filter_active=False)
                action = MagicMock(return_value=listing)
                if case == "action":
                    action.side_effect = BossActionError(
                        reason="filter_restore_unconfirmed", effect_may_have_occurred=True,
                        page=listing.page, trace_id="synthetic", operation_id="synthetic",
                    )
                elif case == "exception":
                    action.side_effect = RuntimeError("synthetic")
                runtime = _visual_runtime(mode="always", actions=SimpleNamespace(restore_conversation_filter=action))
                handle = runtime.put_scratch(listing)
                restore_handle = runtime.put_scratch(listing)
                node = unread_graph._UnreadGraphNodes(runtime)
                with patch.object(node, "_capture", return_value=None if case == "frame" else _fake_frame()), \
                        patch.object(node, "_review", return_value=_visual_result(observed_page="unknown")):
                    result = node.restore_filter({"filter_touched": True, "filter_listing_handle": handle,
                                                  "restore_filter_listing_handle": restore_handle})
                self.assertEqual(result["reason"], reason)
                self.assertEqual(runtime.counts["filter_restored"], 0)
                self.assertIsNone(runtime.get_scratch(handle))
                self.assertIsNone(result["filter_listing_handle"])
                self.assertIsNone(result["restore_filter_listing_handle"])
                self.assertIsNone(runtime.get_scratch(restore_handle))
                action.assert_called_once()

    def test_scan_invalidates_returned_list_before_further_device_reads(self):
        """再次扫描会释放上次列表证据，防止滚动后收尾复用旧 XML。"""

        runtime = _visual_runtime()
        handle = runtime.put_scratch(ListPage(items=(), filter_active=False))
        restore_handle = runtime.put_scratch(ListPage(items=(), filter_active=True))
        node = unread_graph._UnreadGraphNodes(runtime)
        error = BossActionError(
            reason="device_busy", page=None, trace_id="synthetic", operation_id="synthetic",
        )
        with patch.object(unread_nodes_entry, "_read_message_list", side_effect=error):
            result = node.scan_list({"filter_listing_handle": handle,
                                     "restore_filter_listing_handle": restore_handle})
        self.assertIsNone(runtime.get_scratch(handle))
        self.assertIsInstance(runtime.get_scratch(restore_handle), ListPage)
        self.assertEqual(result["reason"], "device_busy")

    def test_apply_filter_fallback_skips_visual_without_capture_or_scan(self):
        """fallback 首次扫描消费已确认列表且只消费一次；resume 仍重新读列表。"""

        for entry_mode in ("fresh", "resume"):
            with self.subTest(entry_mode=entry_mode):
                listing = ListPage(items=(), filter_active=True, filter_mode="unread",
                                   page=PageState(PageKind.MESSAGES), bottom_reached=True)
                actions = SimpleNamespace(set_conversation_filter=MagicMock(return_value=listing))
                runtime = _visual_runtime(mode="fallback", actions=actions)
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {"original_filter_active": False, "entry_mode": entry_mode}
                with patch.object(node, "_capture") as capture, \
                        patch.object(unread_nodes_actions, "review_stage") as review, \
                        patch.object(unread_nodes_entry, "_read_message_list", return_value=listing) as scan:
                    result = node.apply_filter(state)
                    scan.assert_not_called()
                    self.assertIs(runtime.prefetched_listing, listing if entry_mode == "fresh" else None)
                    state.update(result)
                    scanned = node.scan_list(state)
                    self.assertEqual(scanned["stage"], "list_exhausted")
                    self.assertEqual(scan.call_count, int(entry_mode == "resume"))
                    self.assertIsNone(runtime.prefetched_listing)
                    node.scan_list(state)
                    self.assertEqual(scan.call_count, 1 + int(entry_mode == "resume"))
                    capture.assert_not_called()
                    review.assert_not_called()
                self.assertEqual(result["stage"], "filter_applied")
                self.assertEqual(runtime.counts["visual_review_skipped"], 1)
                self.assertEqual(runtime.counts["filter_applied"], 1)

    def test_scan_skips_already_answered_unread_row(self):
        """库中已答且预览未变的未读行不再打开，计数后按列表边界收尾。"""

        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        ref = ConversationRef(contact="合成联系人", company="合成公司")
        listing = ListPage(
            items=(ConversationSummary(
                ref=ref, kind=ConversationKind.HR, unread=True),),
            filter_active=True, filter_mode="unread",
            page=PageState(PageKind.MESSAGES), bottom_reached=True)
        with patch.object(unread_nodes_entry, "_read_message_list", return_value=listing), \
                patch.object(node, "_already_answered", return_value=True):
            result = node.scan_list({})

        self.assertIsNone(result["candidate"])
        self.assertEqual(result["stage"], "list_exhausted")
        self.assertEqual(runtime.counts["already_answered_skipped"], 1)

    def test_apply_filter_always_calls_visual_and_scans_concurrently(self):
        """always 下审核与列表读取并发进行，放行后暂存列表供 scan_list 复用。"""

        listing = SimpleNamespace(
            filter_active=True, filter_mode="unread", status_evidence=())
        scanned = SimpleNamespace(status_evidence=(), items=())
        actions = SimpleNamespace(
            boss_package="com.hpbr.bosszhipin",
            set_conversation_filter=lambda *a, **k: listing,
        )
        runtime = _visual_runtime(mode="always", actions=actions)
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = _fake_frame()
        review_kwargs = []
        scan_calls = []

        def record_review(**kwargs):
            review_kwargs.append(kwargs)
            return _visual_result(route="proceed")

        def record_scan(*_a, **_k):
            scan_calls.append(1)
            return scanned

        with patch.object(
                unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
                patch.object(unread_nodes_entry, "_recast", lambda frame, role, caption: frame), \
                patch.object(unread_nodes_actions, "review_stage", record_review), \
                patch.object(unread_nodes_actions, "_read_message_list", record_scan), \
                patch.object(unread_graph.records, "save_visual_review", return_value=1):
            result = node.apply_filter({"original_filter_active": False})

        self.assertEqual(result["stage"], "filter_applied")
        self.assertEqual(len(review_kwargs), 1)
        self.assertEqual(len(scan_calls), 1)
        self.assertIs(runtime.take_prefetched_listing(), scanned)
        self.assertIn("filter_review", runtime.phase_timing_payload())
        self.assertIn("scan_wait", runtime.phase_timing_payload())
        self.assertEqual(runtime.counts["visual_review_skipped"], 0)

    def test_apply_filter_visual_failure_discards_concurrent_scan(self):
        """审核未放行时暂停，并发读到的列表被丢弃，不产生后续动作。"""

        listing = SimpleNamespace(
            filter_active=True, filter_mode="unread", status_evidence=())
        scanned = SimpleNamespace(status_evidence=(), items=())
        actions = SimpleNamespace(
            boss_package="com.hpbr.bosszhipin",
            set_conversation_filter=lambda *a, **k: listing,
        )
        runtime = _visual_runtime(mode="always", actions=actions)
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = _fake_frame()
        scan_calls = []

        def record_scan(*_a, **_k):
            scan_calls.append(1)
            return scanned

        with patch.object(
                unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
                patch.object(unread_nodes_entry, "_recast", lambda frame, role, caption: frame), \
                patch.object(unread_nodes_actions, "review_stage", lambda **k: _visual_result(route="hold")), \
                patch.object(unread_nodes_actions, "_read_message_list", record_scan), \
                patch.object(unread_graph.records, "save_visual_review", return_value=1):
            result = node.apply_filter({"original_filter_active": False})

        self.assertEqual(result["reason"], "filter_visual_not_confirmed")
        self.assertEqual(len(scan_calls), 1)
        self.assertIsNone(runtime.prefetched_listing)
        self.assertEqual(runtime.counts["filter_applied"], 0)

    def test_chat_open_fallback_skips_visual_when_chat_confirmed(self):
        """fallback 下页面识别为聊天页且前台已核验时跳过视觉。"""

        runtime = _visual_runtime(mode="fallback")
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = _fake_frame(kind=PageKind.CHAT, verified=True)

        with patch.object(
                unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
                patch.object(
                    unread_nodes_actions, "review_stage",
                    lambda **k: (_ for _ in ()).throw(AssertionError("review called"))):
            result = node._review_open({}, self.REF, "conv", "open_capture")

        self.assertIsNone(result)
        self.assertEqual(runtime.counts["visual_review_skipped"], 1)

    def test_chat_open_fallback_calls_visual_when_page_not_chat(self):
        """fallback 下页面不是聊天页（如弹窗）时回退调用一次视觉。"""

        runtime = _visual_runtime(mode="fallback")
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = _fake_frame(kind=PageKind.DIALOG, verified=True)
        review_calls = []

        def record_review(**kwargs):
            review_calls.append(kwargs)
            return _visual_result(route="proceed")

        with patch.object(
                unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
                patch.object(unread_nodes_actions, "review_stage", record_review), \
                patch.object(unread_graph.records, "save_visual_review", return_value=1):
            result = node._review_open({}, self.REF, "conv", "open_capture")

        self.assertIsNone(result)
        self.assertEqual(len(review_calls), 1)
        self.assertEqual(runtime.counts["visual_review_fallback"], 1)

    def test_chat_open_always_reviews_even_when_chat_confirmed(self):
        """always 下即使页面已明确仍保持全量审核。"""

        runtime = _visual_runtime(mode="always")
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = _fake_frame(kind=PageKind.CHAT, verified=True)
        review_calls = []

        with patch.object(
                unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
                patch.object(
                    unread_nodes_actions, "review_stage",
                    lambda **k: review_calls.append(k) or _visual_result(route="proceed")), \
                patch.object(unread_graph.records, "save_visual_review", return_value=1):
            result = node._review_open({}, self.REF, "conv", "open_capture")

        self.assertIsNone(result)
        self.assertEqual(len(review_calls), 1)

    def test_capture_review_fallback_skips_when_snapshot_performed(self):
        """fallback 下采集结果 performed（气泡方向明确）时跳过视觉且不加载帧。"""

        runtime = _visual_runtime(mode="fallback")
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {"capture_result": "performed", "capture_frame_ref": "ref-1"}

        with patch.object(
                unread_nodes_actions, "review_stage",
                lambda **k: (_ for _ in ()).throw(AssertionError("review called"))):
            result = node.review_context_frame(state)

        self.assertTrue(result["capture_review_result"]["skipped"])
        self.assertEqual(result["capture_review_result"]["status"], "ok")
        self.assertEqual(runtime.counts["visual_review_skipped"], 1)

    def test_capture_review_fallback_calls_when_snapshot_needs_review(self):
        """fallback 下 needs_review 时回退调用一次视觉并暂存待写记录。"""

        frame = _fake_frame()
        visual = SimpleNamespace(
            sequence=0, load_frame=lambda *a, **k: frame, save=lambda *a, **k: "ref",
        )
        runtime = _visual_runtime(mode="fallback", visual=visual)
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {
            "capture_result": "needs_review",
            "capture_frame_ref": "ref-1",
            "conversation_key": "conv",
            "target": {"contact": "合成联系人", "company": "合成公司"},
        }
        review_calls = []

        with patch.object(
                unread_nodes_actions, "review_stage",
                lambda **k: review_calls.append(k) or _visual_result(route="proceed")):
            result = node.review_context_frame(state)

        self.assertEqual(len(review_calls), 1)
        self.assertFalse(result["capture_review_result"].get("skipped"))
        self.assertEqual(result["capture_review_result"]["status"], "ok")
        self.assertEqual(runtime.counts["visual_review_fallback"], 1)
        self.assertIsNotNone(runtime.pop_review("ref-1"))

    def test_confirm_capture_fallback_skips_serial_review_when_performed(self):
        """串行采集确认在 fallback 且 performed 时同样跳过视觉。"""

        runtime = _visual_runtime(mode="fallback")
        node = unread_graph._UnreadGraphNodes(runtime)

        with patch.object(
                unread_graph._UnreadGraphNodes, "_capture",
                lambda *a, **k: (_ for _ in ()).throw(AssertionError("capture called"))):
            result = node._confirm_capture(
                {}, self.REF, "conv", "resume_pending", {"result": "performed"})

        self.assertEqual(result, {"stage": "resume_pending"})
        self.assertEqual(runtime.counts["visual_review_skipped"], 1)

    def test_reply_send_check_fallback_skips_after_precise_b2_evidence(self):
        """fallback 下 XML 输入明确且 B2 确认新增出站时无需视觉审核。"""

        runtime, result, sent, stages = self._reply(
            authorize_replies=True, visual_review_mode="fallback")

        self.assertEqual(result["reply_state"], "sent")
        self.assertNotIn("input_check", stages)
        self.assertNotIn("send_check", stages)
        self.assertEqual(runtime.counts["visual_review_skipped"], 1)

    def test_reply_uses_captured_target_without_rereading_and_rejects_mismatched_target(self):
        """不重读聊天即可发送；采集目标键不一致时在预留发送前拦截。"""

        for target in ("synthetic-message", "different-message"):
            with self.subTest(target=target):
                _, result, sent, stages = self._reply(
                    authorize_replies=True, capture_target=target)
                if target == "synthetic-message":
                    self.assertEqual(result["reply_state"], "sent")
                    self.assertEqual(sent, ["synthetic reply"])
                else:
                    self.assertEqual(result["reason"], "reply_target_mismatch")
                    self.assertEqual(sent, [])
                self.assertEqual(stages, [])

    def test_reply_input_visual_review_only_rescues_xml_ambiguity(self):
        """XML 明确时无输入视觉调用，歧义时审核一次后发送一次。"""

        for ambiguous, send_status in ((False, "performed"), (True, "performed"), (False, "not_performed")):
            with self.subTest(ambiguous=ambiguous, send_status=send_status):
                runtime, result, sent, stages = self._reply(
                    authorize_replies=True, input_ambiguous=ambiguous, send_status=send_status)
                self.assertEqual(result["reply_state"], "sent" if send_status == "performed" else "not_performed")
                self.assertEqual(sent, ["synthetic reply"])
                self.assertEqual(stages, ["input_check"] if ambiguous else [])
                input_results = [entry.args[2] for entry in runtime.graph_records.call_args_list
                                 if entry.kwargs["evidence"].get("step") == "input"]
                self.assertEqual(input_results, ["performed"])

    def test_reply_send_check_always_keeps_visual_review(self):
        """always 下保持发送后视觉审核。"""

        runtime, result, sent, stages = self._reply(
            authorize_replies=True, visual_review_mode="always")

        self.assertEqual(result["reply_state"], "sent")
        self.assertNotIn("input_check", stages)
        self.assertIn("send_check", stages)

    def _reply(self, **kwargs):
        """转发到跳过顶部动作测试类里共享的回复节点执行器。"""

        return UnreadSkipTopActionsTests._reply(self, **kwargs)


class VisualParallelWiringTests(unittest.TestCase):
    """验证三路只读扇出的路由、图形连边、并发重叠与结果复用。"""

    def test_joint_top_entry_hold_preserves_discovery_and_returns_to_scan(self):
        """联合审核整体 hold 时零点击/预留，收尾保留 pending 并释放缓存。"""

        ref = ConversationRef(contact="合成联系人", company="合成公司")
        conversation_key = "boss:contact:joint-hold"
        for kind in ("resume", "wechat", "phone"):
            with self.subTest(kind=kind):
                actions = MagicMock()
                actions.boss_package = "com.hpbr.bosszhipin"
                actions.read_conversation.return_value = SimpleNamespace(ref=ref)
                actions.device.dump_ui.return_value = "<hierarchy/>"
                runtime = _visual_runtime(actions=actions)
                runtime.put_top_entries(
                    conversation_key, {}, capture_key="cap-1",
                    evidence_ref="synthetic-frame", overall_route="hold",
                )
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {
                    "target": {"contact": ref.contact, "company": ref.company},
                    "conversation_key": conversation_key,
                    "capture_key": "cap-1", "handled": [],
                }
                with patch.object(unread_graph.records, "reserve_graph_action") as reserve, \
                        patch.object(unread_graph.records, "finish_unread_discovery") as finish, \
                        patch.object(unread_nodes_actions, "_ref_from_state", return_value=ref), \
                        patch.object(unread_nodes_exit, "_ref_from_state", return_value=ref):
                    result = getattr(node, f"{kind}_action")(state)
                    self.assertEqual(unread_graph._route_after_action(result, kind),
                                     "finish_conversation")
                    finished = node.finish_conversation({**state, **result})

                self.assertTrue(result["skip_conversation"])
                self.assertTrue(result["preserve_pending"])
                self.assertNotEqual(unread_graph._route_after_finish(finished), "finalize")
                self.assertIn(unread_graph._identity_key(ref), finished["handled"])
                self.assertIsNone(runtime.get_top_entries(conversation_key))
                self.assertEqual(actions.tap_chat_shortcut.call_count, 0)
                reserve.assert_not_called()
                finish.assert_not_called()

    def test_route_after_capture_fans_out_three_readonly_branches(self):
        """采集完成后同一 superstep 并行启动上下文、HR 意图与顶部入口三条分支。"""

        for result in ("performed", "needs_review"):
            with self.subTest(capture_result=result):
                self.assertEqual(
                    unread_graph._route_after_capture({"capture_result": result}),
                    ["review_context_frame", "infer_hr_intent", "review_top_entries_parallel"],
                )

    def test_real_graph_joins_three_branches_before_merge(self):
        """真实图包含三路扇出节点，且三条分支均汇合到 merge。"""

        runtime = _visual_runtime(mode="fallback")
        graph = unread_graph.build_unread_graph(runtime, None)
        drawing = graph.get_graph()
        self.assertIn("review_top_entries_parallel", drawing.nodes)
        edges = {(edge.source, edge.target) for edge in drawing.edges}
        for source in (
            "review_context_frame", "infer_hr_intent", "review_top_entries_parallel",
        ):
            with self.subTest(source=source):
                self.assertIn((source, "merge_conversation_results"), edges)

    def test_parallel_fanout_runs_branches_in_worker_threads_overlapping(self):
        """LangGraph 对列出的扇出节点用工作线程并发执行，时间区间相互重叠。"""

        class _State(TypedDict, total=False):
            merged: bool
            a: str
            b: str
            c: str

        records = []
        lock = threading.Lock()

        def worker(name):
            def run(_state):
                start = time.monotonic()
                time.sleep(0.12)
                with lock:
                    records.append(
                        (name, threading.current_thread().name, start, time.monotonic()))
                return {name: "done"}
            return run

        def route(_state):
            return ["context_review", "hr_intent", "top_entries"]

        builder = unread_graph.StateGraph(_State)
        builder.add_node("entry", lambda _s: {"merged": False})
        builder.add_node("context_review", worker("a"))
        builder.add_node("hr_intent", worker("b"))
        builder.add_node("top_entries", worker("c"))
        builder.add_node("merge", lambda _s: {"merged": True})
        builder.set_entry_point("entry")
        builder.add_conditional_edges("entry", route, {
            "context_review": "context_review",
            "hr_intent": "hr_intent",
            "top_entries": "top_entries",
        })
        builder.add_edge(
            ["context_review", "hr_intent", "top_entries"], "merge")
        builder.add_edge("merge", unread_graph.END)
        output = builder.compile().invoke({"merged": False})

        self.assertTrue(output["merged"])
        self.assertEqual(len(records), 3)
        self.assertTrue(all(name != "MainThread" for _, name, _, _ in records))
        earliest_end = min(end for _, _, _, end in records)
        latest_start = max(start for _, _, start, _ in records)
        self.assertGreaterEqual(earliest_end, latest_start)

    def test_parallel_top_entries_caches_structural_labels_without_model(self):
        """并行分支纯 XML 三入口可判时缓存，串行命中不再读设备或模型。"""

        actions, calls = _no_device_actions()
        frame = _reusable_saved_frame(reference="frame-top")
        frame.ui_xml = frame.ui_xml.replace('text="发简历"', 'text="发简历" bounds="[600,100][900,200]"').replace(
            'text="换电话"', 'text="换电话" bounds="[0,100][300,200]"').replace(
            'text="换微信"', 'text="换微信" bounds="[300,100][600,200]"')
        visual = SimpleNamespace(
            sequence=0, load_frame=lambda *a, **k: frame,
            save=lambda *a, **k: "ref",
        )
        runtime = _visual_runtime(mode="fallback", actions=actions, visual=visual)
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {
            "capture_result": "performed",
            "top_authorized": True,
            "capture_frame_ref": "frame-top",
            "capture_key": "cap-1",
            "conversation_key": "conv-1",
            "target": {"contact": "合成联系人", "company": "合成公司"},
        }
        review_calls = []

        with patch.object(unread_nodes_actions, "_recast", lambda f, r, c: f), patch.object(
                unread_nodes_actions, "run_top_entry_review",
                lambda **_kwargs: review_calls.append(1)):
            parallel = node.review_top_entries_parallel(state)
            self.assertEqual(node.review_top_entries(state), {"stage": "top_entries"})

        self.assertEqual(parallel["stage"], "top_entries")
        self.assertNotIn("top_entry_parallel_deferred", parallel)
        self.assertEqual(review_calls, [])
        cached = runtime.get_top_entries("conv-1")
        self.assertEqual(cached["capture_key"], "cap-1")
        self.assertEqual(cached["evidence_ref"], "frame-top")
        self.assertEqual(set(cached["states"]), {"resume", "wechat", "phone"})
        self.assertEqual(sum(calls.values()), 0)

    def test_parallel_top_entries_unknown_uses_one_model_and_defers_failures(self):
        """结构未知时同线程只读模型一次；失败不缓存，由串行节点兜底。"""

        for outcome in ("success", "error", "hold", "invalid"):
            with self.subTest(outcome=outcome):
                actions, calls = _no_device_actions()
                frame = _reusable_saved_frame()
                runtime = _visual_runtime(actions=actions, visual=SimpleNamespace(
                    sequence=0, load_frame=lambda *a, **k: frame,
                    save=lambda *a, **k: self.fail("parallel must not save"),
                ))
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {"capture_result": "performed", "top_authorized": True,
                         "capture_frame_ref": "frame-top", "capture_key": "cap-1",
                         "conversation_key": "conv-1",
                         "target": {"contact": "合成联系人", "company": "合成公司"}}
                review = SimpleNamespace(
                    result=SimpleNamespace(status="input_invalid" if outcome == "invalid" else "passed",
                                           route="hold" if outcome == "hold" else "proceed"),
                    entries=[SimpleNamespace(control_key="resume", status="executable",
                                             route="proceed", action="execute", control_state="enabled")],
                )
                with patch.object(unread_nodes_actions, "_recast", lambda f, r, c: f), \
                        patch.object(unread_nodes_actions, "classify_top_entry_labels", return_value={
                            "resume": "unknown", "wechat": "done", "phone": "done"}), \
                        patch.object(unread_nodes_actions, "run_top_entry_review", return_value=review,
                                     side_effect=OSError("synthetic") if outcome == "error" else None) as model:
                    result = node.review_top_entries_parallel(state)
                    model.assert_called_once()
                    if outcome == "success":
                        cached = runtime.get_top_entries("conv-1")
                        self.assertEqual(cached["capture_key"], "cap-1")
                        self.assertEqual(cached["evidence_ref"], "frame-top")
                        self.assertEqual(node.review_top_entries(state), {"stage": "top_entries"})
                        model.assert_called_once()
                    else:
                        self.assertTrue(result["top_entry_parallel_deferred"])
                        self.assertIsNone(runtime.get_top_entries("conv-1"))
                self.assertEqual(sum(calls.values()), 0)

    def test_parallel_top_entries_defers_without_device_or_model_calls(self):
        """并行分支固定零设备/模型调用，最终复核由动作后的统一节点负责。"""

        actions, calls = _no_device_actions()

        def missing_frame(*_a, **_k):
            raise OSError("saved frame missing")

        visual = SimpleNamespace(
            sequence=0, load_frame=missing_frame, save=lambda *a, **k: "ref")
        runtime = _visual_runtime(mode="fallback", actions=actions, visual=visual)
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {
            "capture_result": "performed",
            "top_authorized": True,
            "capture_frame_ref": "frame-missing",
            "capture_key": "cap-1",
            "conversation_key": "conv-1",
            "target": {"contact": "合成联系人", "company": "合成公司"},
        }
        captured = {"count": 0}
        captured_frame = _reusable_saved_frame(reference="frame-serial")
        review_calls = []

        def fake_capture(_self, _state, _kind, _role, _caption):
            captured["count"] += 1
            return captured_frame

        def fake_top_review(**_kwargs):
            review_calls.append(1)
            entries = (
                SimpleNamespace(
                    control_key="resume", status="ready", route="proceed",
                    action="execute", control_state="enabled"),
            )
            return SimpleNamespace(result=_visual_result(route="proceed"), entries=entries)

        with patch.object(unread_graph._UnreadGraphNodes, "_capture", fake_capture), \
                patch.object(unread_nodes_actions, "_recast", lambda f, r, c: f), \
                patch.object(unread_nodes_actions, "run_top_entry_review", fake_top_review):
            parallel = node.review_top_entries_parallel(state)
            self.assertTrue(parallel.get("top_entry_parallel_deferred"))
            self.assertNotIn("terminal", parallel)
            self.assertNotIn("pause_reason", parallel)
            self.assertEqual(captured["count"], 0)
            self.assertEqual(sum(calls.values()), 0)
        self.assertEqual(captured["count"], 0)
        self.assertEqual(review_calls, [])

    def test_parallel_top_entries_noop_without_authorization(self):
        """未授权或采集不可判定时并行分支零动作跳过，不发起模型请求。"""

        runtime = _visual_runtime(mode="fallback")
        node = unread_graph._UnreadGraphNodes(runtime)

        with patch.object(
                unread_nodes_actions, "run_top_entry_review",
                lambda **k: (_ for _ in ()).throw(AssertionError("review called"))):
            self.assertEqual(
                node.review_top_entries_parallel(
                    {"capture_result": "performed", "top_authorized": False}),
                {"stage": "top_entries", "top_entry_parallel_deferred": True},
            )
            self.assertEqual(
                node.review_top_entries_parallel(
                    {"capture_result": "needs_review", "top_authorized": True}),
                {"stage": "top_entries", "top_entry_parallel_deferred": True},
            )

    def test_final_top_entry_confirmation_retries_with_primary_model(self):
        """最终联合确认失败只重试一次，两次均用主模型且不触发动作。"""

        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = SimpleNamespace(reference="final-frame", page=SimpleNamespace(kind=PageKind.CHAT))
        models = []

        def review(**kwargs):
            models.append(kwargs["model"])
            entries = () if len(models) == 1 else tuple(
                SimpleNamespace(action="skip") for _ in range(3))
            return SimpleNamespace(entries=entries)

        with patch.object(unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
                patch.object(unread_nodes_actions, "_ref_from_state", lambda _s: object()), \
                patch.object(unread_nodes_actions, "run_top_entry_review", review):
            result = node.confirm_top_entries({"conversation_key": "conv-final"})

        self.assertTrue(result["top_entry_confirmed"])
        self.assertEqual(models, [None, None])
        self.assertEqual(unread_graph._route_after_top_confirm(result), "reply")

    def test_final_top_entry_confirmation_prefers_structural_states(self):
        """标签已请求中/查看微信且简历已执行时结构确认，不调用视觉模型。"""

        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        label = (
            'resource-id="com.hpbr.bosszhipin:id/mTextView" '
            'enabled="true" visible-to-user="true"'
        )
        xml = (
            "<hierarchy>"
            f'<node {label} text="请求中" bounds="[86,354][185,399]"/>'
            f'<node {label} text="查看微信" bounds="[356,354][455,399]"/>'
            f'<node {label} text="发简历" bounds="[626,354][725,399]"/>'
            "</hierarchy>"
        )
        frame = SimpleNamespace(
            reference="final-frame", page=SimpleNamespace(kind=PageKind.CHAT), ui_xml=xml,
        )

        with patch.object(unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
                patch.object(unread_nodes_actions, "_ref_from_state", lambda _s: object()), \
                patch.object(
                    unread_nodes_actions, "run_top_entry_review",
                    side_effect=AssertionError("visual must not run")):
            result = node.confirm_top_entries({
                "conversation_key": "conv-final", "resume_state": "performed",
            })

        self.assertTrue(result["top_entry_confirmed"])

    def test_final_top_entry_confirmation_reuses_stashed_action_frame(self):
        """最后一个动作暂存的完成帧可供联合确认复用，不再重新采集当前页。"""

        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        label = (
            'resource-id="com.hpbr.bosszhipin:id/mTextView" '
            'enabled="true" visible-to-user="true"'
        )
        xml = (
            "<hierarchy>"
            f'<node {label} text="请求中" bounds="[86,354][185,399]"/>'
            f'<node {label} text="查看微信" bounds="[356,354][455,399]"/>'
            f'<node {label} text="发简历" bounds="[626,354][725,399]"/>'
            "</hierarchy>"
        )
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x04\x38\x00\x00\x09\x60"
        with tempfile.TemporaryDirectory() as temp:
            evidence = RecoveryEvidence(
                page=PageState(
                    kind=PageKind.CHAT, package="com.hpbr.bosszhipin",
                    activity="ChatRoomActivity"),
                ui_xml=xml, screenshot=png, candidates=(),
            )
            frame = unread_graph.frame_from_evidence(
                store=unread_graph.VisualEvidenceStore(
                    root=Path(temp), operation_id="op-synthetic"),
                evidence=evidence, role="after", caption="确认后",
                stage="phone_after", expected_package="com.hpbr.bosszhipin",
            )
            node._stash_top_confirm_frame("conv-final", frame)

            with patch.object(
                    unread_graph._UnreadGraphNodes, "_capture",
                    side_effect=AssertionError("capture must not run")), \
                    patch.object(unread_nodes_actions, "_ref_from_state", lambda _s: object()), \
                    patch.object(
                        unread_nodes_actions, "run_top_entry_review",
                        side_effect=AssertionError("visual must not run")):
                result = node.confirm_top_entries({
                    "conversation_key": "conv-final", "resume_state": "performed",
                })

        self.assertTrue(result["top_entry_confirmed"])

    def test_final_top_entry_confirmation_falls_back_when_resume_not_recorded(self):
        """简历未执行时即便标签是发简历也不结构放行，走视觉兜底后按新合同继续回复。"""

        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        label = (
            'resource-id="com.hpbr.bosszhipin:id/mTextView" '
            'enabled="true" visible-to-user="true"'
        )
        xml = (
            "<hierarchy>"
            f'<node {label} text="请求中" bounds="[86,354][185,399]"/>'
            f'<node {label} text="查看微信" bounds="[356,354][455,399]"/>'
            f'<node {label} text="发简历" bounds="[626,354][725,399]"/>'
            "</hierarchy>"
        )
        frame = SimpleNamespace(
            reference="final-frame", page=SimpleNamespace(kind=PageKind.CHAT), ui_xml=xml,
        )
        with patch.object(unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
                patch.object(unread_nodes_actions, "_ref_from_state", lambda _s: object()), \
                patch.object(
                    unread_nodes_actions, "run_top_entry_review",
                    return_value=SimpleNamespace(entries=())):
            result = node.confirm_top_entries({"conversation_key": "conv-final"})

        self.assertFalse(result["top_entry_confirmed"])
        self.assertTrue(result["top_entry_unconfirmed"])
        self.assertEqual(unread_graph._route_after_top_confirm(result), "finish_conversation")

    def test_top_action_uses_structural_state_before_visual_fallback(self):
        """可执行直接进入动作、请求中沿用跳过语义、unknown 才回退视觉。"""

        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {"conversation_key": "conv-1"}
        ref = object()
        for status, expected in (("executable", "start"), ("requested", "skip"),
                                 ("done", "skip"),
                                 ("unknown", "visual")):
            with self.subTest(status=status):
                with patch.object(unread_nodes_actions, "_ref_from_state", lambda _s: ref), \
                        patch.object(node, "_read_structural_top_entry", return_value=status), \
                        patch.object(unread_graph._UnreadGraphNodes, "_capture") as capture, \
                        patch.object(node, "_start_resume", return_value={"resume_state": "started"}) as start, \
                        patch.object(node, "_record_resume_skip", return_value={"resume_state": "already_done"}) as skip, \
                        patch.object(node, "_run_resume", return_value={"resume_state": "visual"}) as visual:
                    result = node._top_action(state, "resume")
                self.assertEqual(result["resume_state"], {
                    "start": "started", "skip": "already_done", "visual": "visual",
                }[expected])
                self.assertEqual(start.call_count, int(expected == "start"))
                if expected == "start":
                    self.assertEqual(start.call_args.args, (state, ref, "conv-1"))
                    capture.assert_not_called()
                self.assertEqual(skip.call_count, int(expected == "skip"))
                self.assertEqual(visual.call_count, int(expected == "visual"))

    def test_top_action_exchange_executable_starts_without_entry_capture(self):
        """结构可执行的交换入口直接开始，保留空入口帧参数。"""

        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        ref = object()
        state = {"conversation_key": "conv-1"}
        with patch.object(unread_nodes_actions, "_ref_from_state", return_value=ref), \
                patch.object(node, "_read_structural_top_entry", return_value="executable"), \
                patch.object(unread_graph._UnreadGraphNodes, "_capture") as capture, \
                patch.object(
                    node, "_start_exchange_entry", return_value={"wechat_state": "performed"}
                ) as start:
            result = node._top_action(state, "wechat")

        self.assertEqual(result["wechat_state"], "performed")
        self.assertEqual(start.call_args.args, (state, ref, "conv-1", "wechat"))
        capture.assert_not_called()

    def test_final_top_entry_confirmation_failure_continues_without_replay(self):
        """两次联合确认均失败时保留待核对并继续，不重放动作。"""

        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = SimpleNamespace(reference="final-frame", page=SimpleNamespace(kind=PageKind.CHAT))
        calls = []

        def review(**kwargs):
            calls.append(kwargs["model"])
            return SimpleNamespace(entries=())

        with patch.object(unread_graph._UnreadGraphNodes, "_capture", lambda *a, **k: frame), \
                patch.object(unread_nodes_actions, "_ref_from_state", lambda _s: object()), \
                patch.object(unread_nodes_actions, "run_top_entry_review", review), \
                patch.object(node, "_top_action", side_effect=AssertionError("must not replay")):
            result = node.confirm_top_entries({"conversation_key": "conv-final"})

        self.assertNotIn("pause_reason", result)
        self.assertFalse(result["top_entry_confirmed"])
        self.assertTrue(result["top_entry_unconfirmed"])
        self.assertEqual(runtime.counts["top_entry_unconfirmed"], 1)
        self.assertEqual(calls, [None, None])
        self.assertEqual(unread_graph._route_after_top_confirm(result), "finish_conversation")


class VisualReviewModeConfigTests(unittest.TestCase):
    """验证 VISUAL_REVIEW_MODE 的默认值、覆盖值与非法值校验。"""

    def _write(self, directory, text):
        """在临时目录写入 .env 并返回路径。"""

        path = Path(directory) / ".env"
        path.write_text(text, encoding="utf-8")
        return path

    def test_default_is_fallback_and_override_is_always(self):
        """视觉模式缺省与 .env 覆盖保持有效。"""

        with tempfile.TemporaryDirectory() as directory:
            defaults = load_settings(Path(directory) / "missing.env")
            self.assertEqual(defaults.visual_review_mode, "fallback")
        with tempfile.TemporaryDirectory() as directory:
            settings = load_settings(self._write(directory, "VISUAL_REVIEW_MODE=always\n"))
        self.assertEqual(settings.visual_review_mode, "always")

    def test_invalid_mode_raises_config_error(self):
        """非法取值在加载时明确报错，避免拼写错误静默回退。"""

        for text in ("VISUAL_REVIEW_MODE=bogus\n", "VISUAL_REVIEW_MODE=\n"):
            with self.subTest(text=text):
                with tempfile.TemporaryDirectory() as directory:
                    with self.assertRaises(ConfigError) as caught:
                        load_settings(self._write(directory, text))
                self.assertIn("VISUAL_REVIEW_MODE", str(caught.exception))


class KnownAutoDraftTests(unittest.TestCase):
    """验证仅列出本系统明确失败/未发送的自动输入草稿哈希。"""

    CONVERSATION_KEY = "boss:contact:synthetic-draft"
    NOW = "2026-12-17T10:00:00+08:00"

    def _db(self):
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-jobs", platform="boss", workflow_id="boss_new_jobs",
                started_at=self.NOW))
            insert_model(connection, OperationRecord(
                operation_id="op-unread", platform="boss", workflow_id="unread_hr",
                started_at=self.NOW))
        return connection

    def test_lists_only_failed_job_drafts_for_linked_conversation(self):
        """按旧 job_id 或显式 conversation_key 关联 failed 决定，排除 unknown/未执行。"""

        connection = self._db()
        failed = sha256("旧固定招呼".encode("utf-8")).hexdigest()
        explicit = sha256("另一旧招呼".encode("utf-8")).hexdigest()
        unknown = sha256("可能已发送".encode("utf-8")).hexdigest()
        other = sha256("别的会话草稿".encode("utf-8")).hexdigest()
        with transaction(connection):
            job_id = insert_model(connection, Job(
                dedupe_key="boss:synthetic-draft", platform="boss",
                title="合成职位", company="合成公司"))
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name="合成联系人", company="合成公司", job_id=job_id))
            for subject_key, digest, result, action_taken, conversation in (
                (str(job_id), failed, "failed", False, None),
                ("117", explicit, "failed", False, self.CONVERSATION_KEY),
                ("118", unknown, "unknown", True, self.CONVERSATION_KEY),
                ("119", other, "failed", False, "boss:contact:other"),
            ):
                payload = {"sha256": digest, "characters": 5}
                if conversation is not None:
                    payload["conversation_key"] = conversation
                insert_model(connection, WorkflowDecisionRecord(
                    operation_id="op-jobs", workflow_id="boss_new_jobs",
                    decision_type="send_text", subject_type="job", subject_key=subject_key,
                    decision_value=json.dumps(payload, sort_keys=True),
                    authorized=True, authorization_source="policy_default",
                    action_taken=action_taken, action_result=result,
                    created_at=self.NOW, updated_at=self.NOW))
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY),
            tuple(sorted({failed, explicit})),
        )

    def test_lists_unread_failed_reply_draft_but_excludes_performed_reply(self):
        """未读输入已尝试且回复非 performed 的草稿可替换；已成功回复的旧草稿不列入。"""

        connection = self._db()
        failed_reply = sha256("未读失败草稿".encode("utf-8")).hexdigest()
        sent_reply = sha256("未读已发草稿".encode("utf-8")).hexdigest()
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name="合成联系人", company="合成公司"))
            for message_key, direction in (
                ("m-failed", "inbound"), ("m-sent", "inbound"),
            ):
                insert_model(connection, HRMessage(
                    message_key=message_key, conversation_key=self.CONVERSATION_KEY,
                    platform="boss", direction=direction, message_type="text",
                    content="合成入站", classification="unread_hr_evidence_v1",
                    observed_at=self.NOW))
            for message_key, reply_text, reply_result in (
                ("m-failed", "未读失败草稿", "unknown"),
                ("m-sent", "未读已发草稿", "performed"),
            ):
                insert_model(connection, WorkflowDecisionRecord(
                    operation_id="op-unread", workflow_id="unread_hr",
                    decision_type="graph_action", subject_type="message",
                    subject_key=message_key,
                    decision_value=json.dumps({
                        "version": 1, "state": "performed",
                        "action_type": "unread_reply_input",
                    }, sort_keys=True),
                    authorized=True, authorization_source="user_explicit",
                    action_taken=True, action_result="performed",
                    created_at=self.NOW, updated_at=self.NOW))
                insert_model(connection, WorkflowDecisionRecord(
                    operation_id="op-unread", workflow_id="unread_hr",
                    decision_type="hr_decision", subject_type="message",
                    subject_key=message_key,
                    decision_value=json.dumps({
                        "version": 1, "state": "recorded",
                        "reply_text": reply_text,
                    }, ensure_ascii=False, sort_keys=True),
                    authorized=True, authorization_source="user_explicit",
                    action_taken=False, action_result="not_performed",
                    created_at=self.NOW, updated_at=self.NOW))
                insert_model(connection, WorkflowDecisionRecord(
                    operation_id="op-unread", workflow_id="unread_hr",
                    decision_type="hr_reply", subject_type="message",
                    subject_key=message_key,
                    decision_value=json.dumps({"version": 1, "state": reply_result}),
                    authorized=True, authorization_source="user_explicit",
                    action_taken=reply_result == "performed", action_result=reply_result,
                    created_at=self.NOW, updated_at=self.NOW))
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY),
            (failed_reply,),
        )
        self.assertNotIn(sent_reply, records.known_auto_draft_hashes(
            connection, self.CONVERSATION_KEY))

    def test_lists_confirmed_not_sent_inbox_draft_only_after_explicit_convergence(self):
        """unknown 回复草稿不自动可替换；显式确认未发出后才列出，后续成功回复再排除。"""

        connection = self._db()
        reply_text = "合成的 Inbox 旧回复"
        reply_hash = sha256(reply_text.encode("utf-8")).hexdigest()
        residual_hash = sha256("合成的手机残留草稿".encode("utf-8")).hexdigest()
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name="合成联系人", company="合成公司"))
            insert_model(connection, HRMessage(
                message_key="m-inbox", conversation_key=self.CONVERSATION_KEY,
                platform="boss", direction="inbound", message_type="text",
                content="合成入站", classification="unread_hr_evidence_v1",
                observed_at=self.NOW))
        ctx = RunContext(connection=connection, operation_id="op-unread", max_seconds=600)
        followup_id, created = records.save_hr_followup(ctx, "m-inbox", {
            "message_key": "m-inbox", "original_question": "合成入站",
            "evidence": [{"message_key": "m-inbox"}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": reply_text,
        })
        self.assertTrue(created)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, "m-inbox", followup_id, reply_sha256=reply_hash,
        )
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(ctx, decision_id, "unknown"))
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY), (),
        )
        self.assertTrue(records.confirm_hr_followup_reply_not_sent(
            ctx, decision_id, conversation_key=self.CONVERSATION_KEY,
            verification={
                "status": "verified", "reason_code": None,
                "observed_at": "2026-12-17T10:01:00+08:00",
                "evidence_ref": "synthetic-evidence", "scan_complete": True,
                "budget_exhausted": False, "unmatched_outbound_message_keys": [],
            },
            confirmed_not_sent=True,
            residual_draft_sha256=residual_hash,
        ))
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY),
            tuple(sorted({reply_hash, residual_hash})),
        )
        retry_id, created = records.reserve_hr_followup_reply(
            ctx, "m-inbox", followup_id, reply_sha256=reply_hash,
        )
        self.assertTrue(created)
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, retry_id, "sent",
            evidence=records.VerifiedOutbound(
                message_key="synthetic-out", conversation_key=self.CONVERSATION_KEY,
                platform="boss", direction="outbound", message_type="text",
                content=reply_text, observed_at="2026-12-17T10:02:00+08:00",
                classification="new_outbound_verified",
            ),
        ))
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY), (),
        )

    def test_confirmed_replace_draft_hash_is_audited_without_authorizing_future_drafts(self):
        """用户确认替换草稿只在预留 payload 留哈希，不保存正文，也不自动加入自动草稿集合。"""

        connection = self._db()
        draft_text = "合成用户确认清空的旧草稿"
        draft_hash = sha256(draft_text.encode("utf-8")).hexdigest()
        reply_text = "合成的本次回复"
        reply_hash = sha256(reply_text.encode("utf-8")).hexdigest()
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name="合成联系人", company="合成公司"))
            insert_model(connection, HRMessage(
                message_key="m-draft", conversation_key=self.CONVERSATION_KEY,
                platform="boss", direction="inbound", message_type="text",
                content="合成入站", classification="unread_hr_evidence_v1",
                observed_at=self.NOW))
        ctx = RunContext(connection=connection, operation_id="op-unread", max_seconds=600)
        followup_id, created = records.save_hr_followup(ctx, "m-draft", {
            "message_key": "m-draft", "original_question": "合成入站",
            "evidence": [{"message_key": "m-draft"}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": reply_text,
        })
        self.assertTrue(created)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, "m-draft", followup_id, reply_sha256=reply_hash,
            confirmed_replace_draft_sha256=draft_hash,
        )
        self.assertTrue(reserved)
        row = connection.execute(
            "SELECT decision_value FROM workflow_decisions WHERE id = ?", (decision_id,),
        ).fetchone()
        payload = json.loads(row["decision_value"])
        self.assertEqual(payload["confirmed_replace_draft_sha256"], draft_hash)
        self.assertNotIn(draft_text, row["decision_value"])
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY), (),
        )
        with self.assertRaises(records.RecordError):
            records.reserve_hr_followup_reply(
                ctx, "m-draft", None, reply_sha256=reply_hash,
                confirmed_replace_draft_sha256="not-a-sha256",
            )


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

    def _run(self, ctx, actions, *, batch_size: int = 1) -> object:
        """以固定合成招呼运行一次批次，冷却由 manual 跳过。"""

        return run_new_job_batch(
            ctx, actions,
            compose_greeting=lambda detail: "您好，这是合成招呼。",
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


class InboxVerifyTailProofTests(unittest.TestCase):
    """验证真机无 XML 尾部标记时，下滚签名不变可证明尾部并完成正向核对。"""

    CONVERSATION_KEY = "boss:contact:synthetic-tail"
    REF = ConversationRef(contact="合成联系人", company="合成公司")

    def _target_key(self, messages):
        """按采集同一规则计算合成视口的最新入站键。"""
        return _target_message_key(
            list(messages), ref=self.REF,
            conversation_key=self.CONVERSATION_KEY, history_start=False,
        )

    def _request(self, message_key):
        """构造合成 Inbox 核对输入。"""
        return InboxVerifyInput(
            item_id="item-1", conversation_key=self.CONVERSATION_KEY,
            message_key=message_key, followup_id=1,
            contact_name="合成联系人", company="合成公司", preview_hash=None,
            serial="synthetic-serial", operation_id="op-inbox-test",
        )

    def _actions(self, view, scroll_side_effect):
        """构造已打开目标聊天的假动作，定位与读取按脚本返回。"""
        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        actions.inspect_page.return_value = PageState(kind=PageKind.CHAT)
        actions.locate_message.return_value = SimpleNamespace(status="found")
        actions.read_conversation.return_value = view
        actions.scroll_conversation.side_effect = scroll_side_effect
        return actions

    def _base_messages(self):
        """构造一屏合成消息：出站后跟随目标入站为最新入站。"""
        return [
            _message("out-1", MessageDirection.OUTBOUND, "合成出站"),
            _message("in-1", MessageDirection.INBOUND, "合成入站问题"),
        ]

    def test_verified_when_scroll_down_signature_unchanged_without_marker(self):
        """无尾部标记时下滚一次签名不变即证明在底部，正向核对通过。"""
        messages = self._base_messages()
        view = _view(messages, tail=None)
        actions = self._actions(view, lambda *a, **k: view)
        result = run_inbox_verify(self._request(self._target_key(messages)), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertIsNone(result.reason_code)
        self.assertEqual(actions.scroll_conversation.call_count, 1)

    def test_marker_true_skips_tail_proof_scroll(self):
        """尾部标记明确为真时直接核对，不发起证明下滚。"""
        messages = self._base_messages()
        view = _view(messages, tail=True)
        def _forbidden(*_a, **_k):
            raise AssertionError("scroll must not run when marker proves tail")
        actions = self._actions(view, _forbidden)
        result = run_inbox_verify(self._request(self._target_key(messages)), actions=actions)
        self.assertEqual(result.status, "verified")

    def test_verified_when_settled_tail_reveals_newer_inbound(self):
        """下滚后出现更新入站且再次下滚不变时，仍按会话级上下文核对通过并返回最新入站键。"""
        base = self._base_messages()
        newer = base + [_message("in-2", MessageDirection.INBOUND, "合成更新入站")]
        first = _view(base, tail=None)
        settled = _view(newer, tail=None)
        actions = self._actions(first, [settled, settled])
        result = run_inbox_verify(self._request(self._target_key(base)), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertIsNone(result.reason_code)
        self.assertEqual(result.latest_inbound_message_key, self._target_key(newer))
        self.assertEqual(actions.scroll_conversation.call_count, 2)

    def test_verified_when_old_target_not_in_viewport(self):
        """目标旧消息滚出视口且视口只有更新入站时，不再报 target_message_not_visible。"""
        base = self._base_messages()
        newer = [
            _message("in-2", MessageDirection.INBOUND, "合成新问题一"),
            _message("in-3", MessageDirection.INBOUND, "合成新问题二"),
        ]
        view = _view(newer, tail=None)
        actions = self._actions(view, lambda *a, **k: view)
        result = run_inbox_verify(self._request(self._target_key(base)), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertIsNone(result.reason_code)
        self.assertEqual(result.latest_inbound_message_key, self._target_key(newer))

    def test_verified_answered_external_for_no_id_outbound(self):
        """目标后有无平台 ID 的人工出站时判 answered_external 并派生稳定键。"""
        messages = self._base_messages() + [
            _message(None, MessageDirection.OUTBOUND, "合成人工回复"),
        ]
        view = _view(messages, tail=None)
        actions = self._actions(view, lambda *a, **k: view)
        target_messages = self._base_messages()
        result = run_inbox_verify(self._request(self._target_key(target_messages)), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertEqual(result.reason_code, "answered_external")
        self.assertEqual(len(result.unmatched_outbound_message_keys), 1)
        self.assertTrue(result.unmatched_outbound_message_keys[0].startswith("boss:unread:"))

    def test_recorded_verified_outbound_with_opaque_key_is_not_external(self):
        """库内已核验自动回复使用不透明键时，仍按完整会话记录识别为已知出站。"""

        messages = [
            _message("in-1", MessageDirection.INBOUND, "合成问题一"),
            _message("in-2", MessageDirection.INBOUND, "合成问题二"),
            _message("auto-218", MessageDirection.OUTBOUND, "合成自动回复"),
        ]
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        record = KnownOutboundMessage(
            "boss:unread:outbound:synthetic-auto", "text", "合成自动回复",
            "new_outbound_verified",
        )
        result = run_inbox_verify(
            self._request(self._target_key(messages[:2])), actions=actions,
            known_outbound_keys=frozenset({record.message_key}),
            known_outbound_messages=(record,),
        )
        self.assertEqual(result.status, "verified")
        self.assertIsNone(result.reason_code)
        self.assertEqual(result.unmatched_outbound_message_keys, [])

    def test_unrecorded_external_outbound_still_answered_external(self):
        """已有库内自动出站记录时，新增未记录人工出站仍返回 answered_external。"""

        messages = [
            _message("in-1", MessageDirection.INBOUND, "合成问题一"),
            _message("in-2", MessageDirection.INBOUND, "合成问题二"),
            _message("auto-218", MessageDirection.OUTBOUND, "合成自动回复"),
            _message("external-219", MessageDirection.OUTBOUND, "合成外部人工回复"),
        ]
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        record = KnownOutboundMessage(
            "boss:unread:outbound:synthetic-auto", "text", "合成自动回复",
            "new_outbound_verified",
        )
        result = run_inbox_verify(
            self._request(self._target_key(messages[:2])), actions=actions,
            known_outbound_keys=frozenset({record.message_key}),
            known_outbound_messages=(record,),
        )
        self.assertEqual(result.status, "verified")
        self.assertEqual(result.reason_code, "answered_external")
        self.assertEqual(
            result.unmatched_outbound_message_keys,
            [outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 3)],
        )

    def test_same_text_outbound_beyond_recorded_occurrence_stays_external(self):
        """视口内同文出站只对齐已记录的出现次数，多出的未记录同文仍判外部人工出站。"""

        messages = [
            _message("in-1", MessageDirection.INBOUND, "合成问题"),
            _message(None, MessageDirection.OUTBOUND, "合成同文回复"),
            _message(None, MessageDirection.OUTBOUND, "合成同文回复"),
        ]
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        record = KnownOutboundMessage(
            "boss:unread:outbound:synthetic-same", "text", "合成同文回复",
            "new_outbound_verified",
        )
        result = run_inbox_verify(
            self._request(self._target_key(messages[:1])), actions=actions,
            known_outbound_keys=frozenset({record.message_key}),
            known_outbound_messages=(record,),
        )
        self.assertEqual(result.status, "verified")
        self.assertEqual(result.reason_code, "answered_external")
        self.assertEqual(
            result.unmatched_outbound_message_keys,
            [outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 2)],
        )

    def test_top_action_artifact_before_recorded_holding_is_internal(self):
        """已审计顶部动作产物位于同 operation 已记录 holding 前时判内部已知。"""

        holding_key = "boss:unread:outbound:synthetic-holding-anchor"
        holding = "合成自动回复"
        messages = [
            _message("in-1", MessageDirection.INBOUND, "合成问题"),
            _message("artifact-1", MessageDirection.OUTBOUND, "合成顶部动作请求"),
            _message("out-holding", MessageDirection.OUTBOUND, holding),
        ]
        record = KnownOutboundMessage(holding_key, "text", holding, "new_outbound_verified")
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        context = TopActionContext(
            actions=(KnownTopAction(
                "unread_wechat_confirm", "performed",
                operation_id="op-auto", action_at="2026-12-20T10:05:00+08:00",
            ),),
            reply_outbound_keys=frozenset({holding_key}),
            latest_inbound_at="2026-12-20T10:00:00+08:00",
        )
        result = run_inbox_verify(
            self._request(self._target_key(messages[:1])), actions=actions,
            known_outbound_keys=frozenset({record.message_key}),
            known_outbound_messages=(record,), top_action_context=context,
        )
        self.assertEqual(result.status, "verified")
        self.assertIsNone(result.reason_code)
        self.assertEqual(result.unmatched_outbound_message_keys, [])

    def test_top_action_context_keeps_external_text_after_anchor_and_other_cases(self):
        """顶部动作上下文只归属有界产物；外部文本、旧动作及超额候选仍判外部。"""

        holding_key = "boss:unread:outbound:synthetic-holding-anchor"
        holding = "合成自动回复"
        record = KnownOutboundMessage(holding_key, "text", holding, "new_outbound_verified")
        actions_performed = TopActionContext(
            actions=(KnownTopAction(
                "unread_resume", "performed",
                operation_id="op-auto", action_at="2026-12-20T10:05:00+08:00",
            ),),
            reply_outbound_keys=frozenset({holding_key}),
            latest_inbound_at="2026-12-20T10:00:00+08:00",
        )
        cases = (
            (
                "after_anchor",
                actions_performed,
                [
                    _message("in-1", MessageDirection.INBOUND, "合成问题"),
                    _message("artifact-1", MessageDirection.OUTBOUND, "合成顶部动作请求"),
                    _message("out-holding", MessageDirection.OUTBOUND, holding),
                    _message("external-1", MessageDirection.OUTBOUND, "合成外部人工回复"),
                ],
                [3],
            ),
            (
                "before_anchor_overflow",
                actions_performed,
                [
                    _message("in-1", MessageDirection.INBOUND, "合成问题"),
                    _message("artifact-1", MessageDirection.OUTBOUND, "合成顶部动作请求"),
                    _message("external-1", MessageDirection.OUTBOUND, "合成外部人工回复"),
                    _message("out-holding", MessageDirection.OUTBOUND, holding),
                ],
                [1, 2],
            ),
            (
                "action_before_latest_inbound",
                TopActionContext(
                    actions=(KnownTopAction(
                        "unread_resume", "performed",
                        operation_id="op-old", action_at="2026-12-20T09:00:00+08:00",
                    ),),
                    reply_outbound_keys=frozenset({holding_key}),
                    latest_inbound_at="2026-12-20T10:00:00+08:00",
                ),
                [
                    _message("in-1", MessageDirection.INBOUND, "合成问题"),
                    _message("external-1", MessageDirection.OUTBOUND, "合成外部人工回复"),
                    _message("out-holding", MessageDirection.OUTBOUND, holding),
                ],
                [1],
            ),
            (
                "clock_mismatch_without_anchor",
                TopActionContext(
                    actions=(KnownTopAction(
                        "unread_resume", "performed",
                        operation_id="op-auto", action_at="2026-12-20T10:05:00+08:00",
                    ),),
                    latest_inbound_at="2026-12-20T10:00:00+08:00",
                ),
                [
                    _message("in-1", MessageDirection.INBOUND, "合成问题"),
                    Message(message_id="artifact-1", direction=MessageDirection.OUTBOUND,
                            type=MessageType.TEXT, content="合成顶部动作请求",
                            timestamp_text="10:05"),
                    Message(message_id="external-1", direction=MessageDirection.OUTBOUND,
                            type=MessageType.TEXT, content="合成外部人工回复",
                            timestamp_text="10:35"),
                ],
                [2],
            ),
        )
        for name, context, messages, unmatched_indexes in cases:
            with self.subTest(case=name):
                view = _view(messages, tail=True)
                actions = self._actions(view, lambda *a, **k: view)
                result = run_inbox_verify(
                    self._request(self._target_key(messages[:1])), actions=actions,
                    known_outbound_keys=frozenset({record.message_key}),
                    known_outbound_messages=(record,), top_action_context=context,
                )
                self.assertEqual(result.status, "verified")
                self.assertEqual(result.reason_code, "answered_external")
                self.assertEqual(
                    result.unmatched_outbound_message_keys,
                    [
                        outbound_message_key_for_view(
                            self.REF, self.CONVERSATION_KEY, messages, index,
                        )
                        for index in unmatched_indexes
                    ],
                )

    def test_outbound_key_helper_distinguishes_duplicate_no_id_texts(self):
        """同文无 ID 出站按出现次数派生不同键，非出站返回 None。"""
        messages = self._base_messages() + [
            _message(None, MessageDirection.OUTBOUND, "合成相同回复"),
            _message(None, MessageDirection.OUTBOUND, "合成相同回复"),
        ]
        first = outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 2)
        second = outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 3)
        self.assertIsNotNone(first)
        self.assertNotEqual(first, second)
        self.assertIsNone(outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 1))

    def test_wrong_chat_falls_back_to_list_locating(self):
        """当前停在其他会话时退出回列表重新定位目标，定位成功后完成核对。"""
        messages = self._base_messages()
        view = _view(messages, tail=None)
        actions = self._actions(view, lambda *a, **k: view)
        summary = SimpleNamespace(ref=self.REF)
        found = SimpleNamespace(status="found", summary=summary)
        actions.locate_message.side_effect = [
            SimpleNamespace(status="identity_mismatch"),
            SimpleNamespace(status="found"),
        ]
        actions.open_messages.return_value = PageState(kind=PageKind.MESSAGES)
        actions.read_conversation_list.return_value = SimpleNamespace(
            page=PageState(kind=PageKind.MESSAGES), filter_active=False,
        )
        actions.locate_conversation.side_effect = [found, found]
        actions.open_conversation.return_value = SimpleNamespace(
            page=PageState(kind=PageKind.CHAT),
        )
        result = run_inbox_verify(self._request(self._target_key(messages)), actions=actions)
        self.assertEqual(result.status, "verified")
        actions.open_messages.assert_called_once()
        self.assertEqual(actions.locate_conversation.call_count, 2)

    def test_unverified_when_tail_never_settles(self):
        """下滚视图持续变化（始终未证明在底部）时保持 unverified，不冒称核对成功。"""
        base = self._base_messages()
        counter = {"n": 0}
        def _changing(*_a, **_k):
            counter["n"] += 1
            return _view(
                base + [_message(f"out-x{counter['n']}", MessageDirection.OUTBOUND, f"合成填充{counter['n']}")],
                tail=None,
            )
        actions = self._actions(_view(base, tail=None), _changing)
        result = run_inbox_verify(self._request(self._target_key(base)), actions=actions)
        self.assertEqual(result.status, "unverified")
        self.assertEqual(result.reason_code, "latest_tail_not_visible")
        self.assertEqual(actions.scroll_conversation.call_count, 6)

    def test_target_scoped_outbounds_are_reported_after_target_inbound(self):
        """目标入站早于最新入站时，目标之后的未记录出站仍单独返回。"""
        base = self._base_messages()
        messages = base + [
            _message("out-target", MessageDirection.OUTBOUND, "合成回复原文"),
            _message("in-2", MessageDirection.INBOUND, "合成更新入站"),
        ]
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        result = run_inbox_verify(self._request(self._target_key(base)), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertTrue(result.target_inbound_visible)
        self.assertEqual(result.unmatched_outbound_message_keys, [])
        self.assertEqual(result.outbound_after_target_message_keys, [
            outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 2),
        ])
        self.assertEqual(result.outbound_after_target_texts, ["合成回复原文"])

    def test_target_scoped_outbounds_empty_when_target_not_visible(self):
        """目标入站不在当前视口时标记目标不可见且不伪造目标后出站证据。"""
        messages = [
            _message("in-2", MessageDirection.INBOUND, "合成更新入站"),
            _message("out-2", MessageDirection.OUTBOUND, "合成回复原文"),
        ]
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        old_target = self._target_key(self._base_messages())
        result = run_inbox_verify(self._request(old_target), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertFalse(result.target_inbound_visible)
        self.assertEqual(result.outbound_after_target_message_keys, [])
        self.assertEqual(result.outbound_after_target_texts, [])


class InboxVerifyFilterRestoreTests(unittest.TestCase):
    """验证激活筛选下 Inbox verify 用取消控件清除、按条件恢复且不误用筛选入口。"""

    REF = ConversationRef(contact="合成联系人", company="合成公司")
    CONVERSATION_KEY = "boss:contact:synthetic-filter-verify"

    def _request(self):
        """构造合成 Inbox 核对输入。"""

        return InboxVerifyInput(
            item_id="item-filter", conversation_key=self.CONVERSATION_KEY,
            message_key="synthetic-inbound", followup_id=1,
            contact_name="合成联系人", company="合成公司", preview_hash=None,
            serial="synthetic-serial", operation_id="op-inbox-filter",
        )

    def _page(self, *, active, mode=None) -> ListPage:
        """构造只含筛选状态的合成列表页。"""

        return ListPage(
            items=(), page=PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin"),
            filter_active=active, filter_mode=mode,
            filter_source="existing_filter" if active else "unfiltered",
            ui_xml="<hierarchy/>",
        )

    def _error(self, reason: str, *, effect: bool = False) -> BossActionError:
        """构造不含真实现场的动作错误。"""

        return BossActionError(
            reason=reason, page=PageState(kind=PageKind.MESSAGES),
            trace_id=None, operation_id="op-inbox-filter",
            effect_may_have_occurred=effect,
        )

    def _actions(self, *, active_mode: str | None = None, cleared=None,
                 clear_error: BossActionError | None = None,
                 restore_error: BossActionError | None = None,
                 preserved=None, restored=None, messages=None):
        """构造可按脚本清除/恢复筛选并完成只读核对的假动作。"""

        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        actions.inspect_page.return_value = PageState(kind=PageKind.MESSAGES)
        actions.read_conversation_list.return_value = self._page(
            active=True, mode=active_mode,
        )
        if clear_error is not None:
            actions.restore_conversation_filter.side_effect = [
                clear_error,
                preserved if preserved is not None else self._page(
                    active=True, mode=active_mode,
                ),
            ]
        else:
            actions.restore_conversation_filter.return_value = (
                cleared if cleared is not None else self._page(active=False, mode="all")
            )
        actions.locate_conversation.return_value = SimpleNamespace(
            status="found", summary=SimpleNamespace(ref=self.REF),
            budget_exhausted=False, scans=0,
        )
        actions.open_conversation.return_value = SimpleNamespace(
            page=PageState(kind=PageKind.CHAT),
        )
        actions.locate_message.return_value = SimpleNamespace(status="found")
        actions.read_conversation.return_value = _view(
            messages if messages is not None else [
                _message("synthetic-inbound", MessageDirection.INBOUND, "合成问题"),
            ],
            tail=True, top=True,
        )
        actions.return_to.return_value = PageState(kind=PageKind.MESSAGES)
        if restored is not None:
            actions.set_conversation_filter.side_effect = restored
        elif active_mode is not None:
            actions.set_conversation_filter.return_value = self._page(
                active=True, mode=active_mode,
            )
        return actions

    def test_unknown_mode_clears_filter_and_reports_not_restored(self):
        """只有取消控件且模式未知时清除到未筛选并如实记录未恢复原筛选。"""

        actions = self._actions(active_mode=None)
        result = run_inbox_verify(self._request(), actions=actions)

        self.assertEqual(result.status, "verified")
        self.assertEqual(result.filter_restore, "not_restored_original_mode_unknown")
        actions.restore_conversation_filter.assert_called_once()
        self.assertFalse(
            actions.restore_conversation_filter.call_args.kwargs["original_active"],
        )
        actions.set_conversation_filter.assert_not_called()
        actions.return_to.assert_called_once()
        self.assertGreaterEqual(actions.locate_conversation.call_count, 1)
        self.assertEqual(actions.open_conversation.call_count, 1)

    def test_known_mode_reapplies_and_confirms_original_filter(self):
        """原模式可明确识别为 unread 时在结束时显式恢复并确认。"""

        actions = self._actions(active_mode="unread")
        result = run_inbox_verify(self._request(), actions=actions)

        self.assertEqual(result.status, "verified")
        self.assertEqual(result.filter_restore, "restored")
        actions.restore_conversation_filter.assert_called_once()
        self.assertFalse(
            actions.restore_conversation_filter.call_args.kwargs["original_active"],
        )
        actions.set_conversation_filter.assert_called_once()
        self.assertEqual(actions.set_conversation_filter.call_args.args[0], "unread")
        calls = [call[0] for call in actions.method_calls]
        self.assertLess(calls.index("return_to"), calls.index("set_conversation_filter"))

    def test_known_mode_restore_failure_or_unconfirmed_blocks(self):
        """已知模式恢复失败或未确认均返回 filter_restore_failed，不伪报 restored。"""

        actions = self._actions(
            active_mode="read", restored=self._error("filter_option_unavailable"),
        )
        result = run_inbox_verify(self._request(), actions=actions)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.reason_code, "filter_restore_failed")
        self.assertEqual(result.filter_restore, "failed")

        actions = self._actions(active_mode="read")
        actions.set_conversation_filter.return_value = self._page(
            active=False, mode="all",
        )
        result = run_inbox_verify(self._request(), actions=actions)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.reason_code, "filter_restore_failed")
        self.assertEqual(result.filter_restore, "failed")

    def test_clear_failure_keeps_real_reason_and_original_filter(self):
        """控件缺失/面板遮挡/清除确认失败返回真实 blocked 原因，不误报 target_unavailable。"""

        cases = (
            ("control_missing", "filter_cancel_control_unavailable", False, None),
            ("panel_covered", "filter_cancel_control_unavailable", False, None),
            ("clear_unconfirmed_raise", "filter_restore_unconfirmed", True, None),
            ("clear_unconfirmed_result", None, None, "unconfirmed"),
        )
        for name, reason, effect, mode in cases:
            with self.subTest(case=name):
                if mode == "unconfirmed":
                    actions = self._actions(active_mode=None)
                    actions.restore_conversation_filter.return_value = self._page(
                        active=True, mode=None,
                    )
                    result = run_inbox_verify(self._request(), actions=actions)
                    self.assertEqual(result.status, "blocked")
                    self.assertEqual(result.reason_code, "filter_clear_unconfirmed")
                    self.assertEqual(result.filter_restore, "restored")
                    actions.locate_conversation.assert_not_called()
                    continue
                actions = self._actions(
                    active_mode=None,
                    clear_error=self._error(reason, effect=bool(effect)),
                    preserved=self._page(active=True, mode=None),
                )
                result = run_inbox_verify(self._request(), actions=actions)
                self.assertEqual(result.status, "blocked")
                self.assertEqual(result.reason_code, reason)
                self.assertEqual(result.filter_restore, "restored")
                actions.locate_conversation.assert_not_called()
                actions.set_conversation_filter.assert_not_called()

    def test_failure_after_clear_keeps_core_reason_without_unknown_mode_block(self):
        """清除成功后核对失败仍恢复报告原失败原因，不因模式未知改成 blocked。"""

        actions = self._actions(active_mode=None, messages=[])
        result = run_inbox_verify(self._request(), actions=actions)

        self.assertEqual(result.status, "unverified")
        self.assertEqual(result.reason_code, "target_message_unavailable")
        self.assertEqual(result.filter_restore, "not_restored_original_mode_unknown")
        actions.set_conversation_filter.assert_not_called()


class InboxReplyRecordTests(unittest.TestCase):
    """验证人工回复预留 unknown 后可凭已核验出站收敛为 sent。"""

    def test_unknown_reservation_reconciles_to_sent_with_evidence(self):
        """unknown 不可降级；带证据转 sent 后待办关闭且重放幂等。"""
        from database.models import HRConversation, HRMessage
        from database.queries import boss_conversation_key
        from workflows.boss.unread_messages import _task_record

        key = boss_conversation_key("合成公司", "合成联系人")
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ctx = RunContext(connection=connection, operation_id="op-inbox-reply-record", max_seconds=600)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人",
                company="合成公司", position="合成职位"))
            insert_model(connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:00:00+08:00"))
            insert_model(connection, HRMessage(
                message_key="synthetic-in", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成入站问题",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-17T09:00:00+08:00"))
        task = _task_record(
            "synthetic-in", "合成入站问题",
            {"intent": "interested", "human_reason_codes": ["other_review_required"]}, None)
        followup_id, _created = records.save_hr_followup(ctx, "synthetic-in", task)
        decision_id, reserved = records.reserve_hr_followup_reply(ctx, "synthetic-in", followup_id)
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(ctx, decision_id, "unknown"))
        with self.assertRaises(records.RecordError):
            records.record_hr_followup_reply_result(ctx, decision_id, "not_performed")
        evidence = records.VerifiedOutbound(
            message_key="boss:unread:synthetic-outbound", conversation_key=key,
            platform="boss", direction="outbound", message_type="text",
            content="合成人工回复", observed_at="2026-12-17T09:05:00+08:00",
            classification="new_outbound_verified",
        )
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "sent", evidence=evidence))
        self.assertFalse(records.record_hr_followup_reply_result(
            ctx, decision_id, "sent", evidence=evidence))
        self.assertEqual(records.pending_hr_followup_count(connection), 0)
        stored = connection.execute(
            "SELECT message_key FROM hr_messages WHERE message_key = ?",
            ("boss:unread:synthetic-outbound",),
        ).fetchone()
        self.assertIsNotNone(stored)

    def test_old_target_and_repeated_replies_are_conversation_scoped(self):
        """旧目标非最新入站也可预留；成功后可再次预留；unknown 仍阻塞重放。"""
        from database.models import HRConversation, HRMessage
        from database.queries import boss_conversation_key
        from workflows.boss.unread_messages import _task_record

        key = boss_conversation_key("合成公司", "合成联系人")
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ctx = RunContext(connection=connection, operation_id="op-inbox-conversation", max_seconds=600)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人",
                company="合成公司", position="合成职位"))
            insert_model(connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:00:00+08:00"))
            for message_key, observed in (
                ("synthetic-old-in", "2026-12-17T09:00:00+08:00"),
                ("synthetic-new-in", "2026-12-17T09:05:00+08:00"),
            ):
                insert_model(connection, HRMessage(
                    message_key=message_key, conversation_key=key, platform="boss",
                    direction="inbound", message_type="text", content=message_key,
                    classification="unread_hr_evidence_v1", observed_at=observed))
        task = _task_record(
            "synthetic-old-in", "synthetic-old-in",
            {"intent": "interested", "human_reason_codes": ["other_review_required"]}, None)
        followup_id, _created = records.save_hr_followup(ctx, "synthetic-old-in", task)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, "synthetic-old-in", followup_id,
        )
        self.assertTrue(reserved)
        first_evidence = records.VerifiedOutbound(
            message_key="boss:unread:reply-1", conversation_key=key,
            platform="boss", direction="outbound", message_type="text",
            content="合成第一条回复", observed_at="2026-12-17T09:11:00+08:00",
            classification="new_outbound_verified",
        )
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "sent", evidence=first_evidence))
        self.assertEqual(records.pending_hr_followup_count(connection), 0)

        # 同会话前一次已成功手动回复后，无 pending 绑定仍可再次手动回复（含同文）。
        second_ctx = RunContext(connection=connection, operation_id="op-inbox-conversation-2", max_seconds=600)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=second_ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:12:00+08:00"))
        second_reply, created = records.reserve_hr_followup_reply(
            second_ctx, "synthetic-old-in", None,
        )
        self.assertTrue(created)
        second_evidence = records.VerifiedOutbound(
            message_key="boss:unread:reply-2", conversation_key=key,
            platform="boss", direction="outbound", message_type="text",
            content="合成第一条回复", observed_at="2026-12-17T09:13:00+08:00",
            classification="new_outbound_verified",
        )
        self.assertTrue(records.record_hr_followup_reply_result(
            second_ctx, second_reply, "sent", evidence=second_evidence))
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'"
        ).fetchone()[0], 2)

        # unknown 预留仍阻塞后续手动回复，不重放。
        third_ctx = RunContext(connection=connection, operation_id="op-inbox-conversation-3", max_seconds=600)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=third_ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:14:00+08:00"))
        unknown_reply, created = records.reserve_hr_followup_reply(
            third_ctx, "synthetic-old-in", None,
        )
        self.assertTrue(created)
        self.assertTrue(records.record_hr_followup_reply_result(
            third_ctx, unknown_reply, "unknown"))
        fourth_ctx = RunContext(connection=connection, operation_id="op-inbox-conversation-4", max_seconds=600)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=fourth_ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:15:00+08:00"))
        with self.assertRaises(records.RecordError):
            records.reserve_hr_followup_reply(fourth_ctx, "synthetic-old-in", None)

    def _seed_unknown_reply_for_confirmation(self, operation_id: str):
        """建立一条 unknown 人工回复记录及独立新 operation，返回记录所需上下文。"""

        from database.models import HRConversation, HRMessage
        from database.queries import boss_conversation_key

        key = boss_conversation_key("合成公司", "合成联系人")
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        origin = RunContext(connection=connection, operation_id=operation_id, max_seconds=600)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人",
                company="合成公司", position="合成职位"))
            insert_model(connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:00:00+08:00"))
            insert_model(connection, HRMessage(
                message_key="synthetic-in", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成入站问题",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-17T09:00:00+08:00"))
        followup_id, _created = records.save_hr_followup(origin, "synthetic-in", {
            "message_key": "synthetic-in", "original_question": "合成入站问题",
            "evidence": [{"message_key": "synthetic-in"}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": "合成回复",
        })
        decision_id, reserved = records.reserve_hr_followup_reply(
            origin, "synthetic-in", followup_id,
        )
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(
            origin, decision_id, "unknown",
        ))
        self.assertTrue(records.mark_followup_superseded(
            origin, followup_id, reason="newer_inbound_replied",
        ))
        reconcile_id = f"{operation_id}-reconcile"
        reconcile = RunContext(connection=connection, operation_id=reconcile_id, max_seconds=600)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=reconcile_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:10:00+08:00"))
        return connection, reconcile, key, decision_id

    def _not_sent_verification(self, **overrides):
        """构造通过只读核对且未发现出站的确认证据。"""

        value = {
            "status": "verified",
            "reason_code": None,
            "observed_at": "2026-12-17T09:11:00+08:00",
            "evidence_ref": "synthetic-evidence",
            "scan_complete": True,
            "budget_exhausted": False,
            "unmatched_outbound_message_keys": [],
        }
        value.update(overrides)
        return value

    def test_confirm_not_sent_is_explicit_cross_operation_and_idempotent(self):
        """仅凭显式确认和通过核验的证据可跨 operation 收敛 unknown 并允许重试预留。"""

        from database.queries import has_unresolved_inbox_send

        connection, reconcile, key, decision_id = self._seed_unknown_reply_for_confirmation(
            "op-inbox-confirm",
        )
        self.assertTrue(has_unresolved_inbox_send(connection, key))
        with self.assertRaises(records.RecordError) as denied:
            records.confirm_hr_followup_reply_not_sent(
                reconcile, decision_id, conversation_key=key,
                verification=self._not_sent_verification(), confirmed_not_sent=False,
            )
        self.assertEqual(denied.exception.reason, "hr_followup_reply_confirmation_required")
        self.assertTrue(records.confirm_hr_followup_reply_not_sent(
            reconcile, decision_id, conversation_key=key,
            verification=self._not_sent_verification(), confirmed_not_sent=True,
        ))
        self.assertFalse(has_unresolved_inbox_send(connection, key))
        self.assertFalse(records.confirm_hr_followup_reply_not_sent(
            reconcile, decision_id, conversation_key=key,
            verification=self._not_sent_verification(), confirmed_not_sent=True,
        ))
        row = connection.execute(
            "SELECT action_result, action_taken, decision_value FROM workflow_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()
        self.assertEqual((row["action_result"], row["action_taken"]), ("not_performed", 0))
        self.assertEqual(json.loads(row["decision_value"])["resolution"], "confirmed_not_sent")
        self.assertEqual(json.loads(row["decision_value"])["state"], "not_performed")
        retry_id, created = records.reserve_hr_followup_reply(reconcile, "synthetic-in", None)
        self.assertTrue(created)
        self.assertGreater(retry_id, decision_id)

    def test_confirm_not_sent_rejects_evidence_gaps_and_non_unknown_states(self):
        """无证据、证据显示出站、未核验或非 unknown 决定均不得降级。"""

        for name, verification in (
            ("outbound", self._not_sent_verification(
                unmatched_outbound_message_keys=["synthetic-out"],
            )),
            ("unverified", self._not_sent_verification(status="unverified")),
            ("missing_ref", self._not_sent_verification(evidence_ref=None)),
            ("absolute_ref", self._not_sent_verification(evidence_ref="/tmp/evidence")),
            ("budget", self._not_sent_verification(budget_exhausted=True)),
        ):
            with self.subTest(case=name):
                connection, reconcile, key, decision_id = self._seed_unknown_reply_for_confirmation(
                    f"op-inbox-evidence-{name}",
                )
                with self.assertRaises(records.RecordError) as rejected:
                    records.confirm_hr_followup_reply_not_sent(
                        reconcile, decision_id, conversation_key=key,
                        verification=verification, confirmed_not_sent=True,
                    )
                self.assertEqual(
                    rejected.exception.reason,
                    "hr_followup_reply_confirmation_evidence_invalid",
                )
                row = connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "unknown")

        connection, reconcile, key, decision_id = self._seed_unknown_reply_for_confirmation(
            "op-inbox-mismatch",
        )
        with self.assertRaises(records.RecordError) as mismatch:
            records.confirm_hr_followup_reply_not_sent(
                reconcile, decision_id, conversation_key="boss:contact:other",
                verification=self._not_sent_verification(), confirmed_not_sent=True,
            )
        self.assertEqual(mismatch.exception.reason, "hr_followup_reply_target_mismatch")
        with self.assertRaises(records.RecordError) as bad_draft:
            records.confirm_hr_followup_reply_not_sent(
                reconcile, decision_id, conversation_key=key,
                verification=self._not_sent_verification(), confirmed_not_sent=True,
                residual_draft_sha256="not-a-sha256",
            )
        self.assertEqual(
            bad_draft.exception.reason,
            "hr_followup_reply_confirmation_evidence_invalid",
        )

        from database.models import HRMessage
        from database.queries import boss_conversation_key

        key = boss_conversation_key("合成公司2", "合成联系人2")
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ctx = RunContext(connection=connection, operation_id="op-inbox-performed", max_seconds=600)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:20:00+08:00"))
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人2",
                company="合成公司2", position="合成职位"))
            insert_model(connection, HRMessage(
                message_key="synthetic-in-2", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成入站问题2",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-17T09:20:00+08:00"))
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, "synthetic-in-2", None,
        )
        self.assertTrue(reserved)
        evidence = records.VerifiedOutbound(
            message_key="synthetic-sent-out", conversation_key=key,
            platform="boss", direction="outbound", message_type="text",
            content="合成回复", observed_at="2026-12-17T09:21:00+08:00",
            classification="new_outbound_verified",
        )
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "sent", evidence=evidence,
        ))
        with self.assertRaises(records.RecordError) as not_unknown:
            records.confirm_hr_followup_reply_not_sent(
                ctx, decision_id, conversation_key=key,
                verification=self._not_sent_verification(), confirmed_not_sent=True,
            )
        self.assertEqual(not_unknown.exception.reason, "hr_followup_reply_not_unknown")
        self.assertEqual(connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?", (decision_id,),
        ).fetchone()["action_result"], "performed")


class UnknownActionReconcileAndOperationFinalizeTests(unittest.TestCase):
    """覆盖顶部入口 unknown 只读收敛、admission 解除与暂停/失败终态审计。"""

    conversation_key = "boss:contact:synthetic-unknown-action"
    message_key = "boss:unread:synthetic-unknown-action"
    observation_key = "boss:observation:synthetic-unknown-action"

    def _seed(self, connection) -> tuple[int, int, int]:
        """建立旧 unread_hr operation 及 unknown discovery/graph_action/followup。"""

        now = "2026-12-20T09:00:00+08:00"
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-unknown-old", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at=now,
            ))
        discovery_payload = {
            "version": 1, "state": "unknown", "platform": "boss",
            "conversation_key": self.conversation_key,
            "observation": {"ref": {
                "company": "合成公司", "contact": "合成联系人",
                "job": "合成职位", "identity_ambiguous": False,
            }},
            "capture_complete": False,
        }
        graph_payload = {
            "version": 1, "state": "unknown", "action_type": "unread_wechat_entry",
            "transitions": [], "reconcile_attempts": 0,
        }
        followup_payload = {
            "version": 1, "state": "pending", "conversation_key": self.conversation_key,
            "message_key": self.message_key, "reason_codes": ["unknown_action"],
            "unknown_action_type": "unread_wechat_entry",
        }
        with transaction(connection):
            discovery_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="unread_discovery", subject_type="capture",
                subject_key=self.observation_key,
                decision_value=json.dumps(discovery_payload, ensure_ascii=False),
                authorized=True, authorization_source="none", action_taken=1,
                action_result="unknown", created_at=now, updated_at=now,
            ))
            graph_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="graph_action", subject_type="conversation",
                subject_key=self.conversation_key,
                decision_value=json.dumps(graph_payload, ensure_ascii=False),
                authorized=False, authorization_source="none", action_taken=1,
                action_result="unknown", created_at=now, updated_at=now,
            ))
            followup_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="hr_followup", subject_type="message",
                subject_key=self.message_key,
                decision_value=json.dumps(followup_payload, ensure_ascii=False),
                authorized=False, authorization_source="none", action_taken=0,
                action_result="pending", created_at=now, updated_at=now,
            ))
        return int(discovery_id), int(graph_id), int(followup_id)

    def _runtime(self, connection):
        """构造只含 admission/finalize 所需字段的合成运行时。"""

        ctx = RunContext(connection=connection, operation_id="op-new-verify", max_seconds=60)
        return SimpleNamespace(
            ctx=ctx, counts=dict(unread_graph._base_counts()),
            authorize_actions={"resume": True, "wechat": True, "phone": True},
            checkpoint=SimpleNamespace(update=lambda *a, **k: None, resolve=lambda reason: None),
            recovery={}, connection=connection,
        )

    def test_wechat_unknown_reconcile_updates_three_records_and_unblocks_admission(self):
        """perform 证明后 graph_action/followup/discovery 原子收敛，admission 不再暂停。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        discovery_id, graph_id, followup_id = self._seed(connection)
        runtime = self._runtime(connection)
        blocked = unread_nodes_entry._UnreadEntryNodes(runtime).admission({})
        self.assertEqual(blocked["status"], "paused")
        self.assertEqual(blocked["reason"], "unresolved_discovery_requires_reconciliation")

        records.reconcile_unknown_unread_action(
            runtime.ctx, discovery_id=discovery_id, graph_action_id=graph_id,
            followup_id=followup_id, subject_key=self.conversation_key,
            action_type="unread_wechat_entry", result="performed",
            evidence={"source": "inbox_reconcile", "entry_state": "performed"},
            note="reconciled_unread_wechat_entry_performed",
        )
        graph = connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (graph_id,),
        ).fetchone()
        self.assertEqual(graph["action_result"], "performed")
        graph_value = json.loads(graph["decision_value"])
        self.assertEqual(graph_value["state"], "performed")
        self.assertEqual(graph_value["transitions"][-1]["from"], "unknown")
        followup = connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (followup_id,),
        ).fetchone()
        self.assertEqual(followup["action_result"], "answered")
        self.assertEqual(json.loads(followup["decision_value"])["resolution"], "performed")
        discovery = connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (discovery_id,),
        ).fetchone()
        self.assertEqual(discovery["action_result"], "performed")
        self.assertEqual(
            json.loads(discovery["decision_value"])["reconciled_from"], "unknown")
        self.assertEqual(records.unresolved_unread_discoveries(connection), [])

        admitted = unread_nodes_entry._UnreadEntryNodes(runtime).admission({})
        self.assertEqual(admitted["stage"], "admitted")
        self.assertIsNone(admitted["pause_reason"])

    def test_paused_and_completed_finalize_write_operation_audit(self):
        """暂停/完成路径均写入 ended_at/final_status/final_reason 与真实计数。"""

        paused_connection = open_db(":memory:")
        self.addCleanup(paused_connection.close)
        self._seed(paused_connection)
        paused_runtime = self._runtime(paused_connection)
        paused_runtime.ctx.operation_id = "op-unknown-old"
        paused = unread_nodes_exit._UnreadExitNodes(paused_runtime).finalize(
            {"status": "paused", "reason": "unknown_page", "page_kind": "unknown"})
        self.assertEqual(paused["status"], "paused")
        row = paused_connection.execute(
            "SELECT ended_at, final_status, final_reason, action_count,"
            " decisions_count FROM operation_records WHERE operation_id = ?",
            ("op-unknown-old",),
        ).fetchone()
        self.assertIsNotNone(row["ended_at"])
        self.assertEqual(row["final_status"], "paused")
        self.assertEqual(row["final_reason"], "unknown_page")
        self.assertEqual(row["decisions_count"], 3)
        self.assertEqual(row["action_count"], 2)

        completed_connection = open_db(":memory:")
        self.addCleanup(completed_connection.close)
        with transaction(completed_connection):
            insert_model(completed_connection, OperationRecord(
                operation_id="op-completed", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T09:00:00+08:00",
            ))
        completed_runtime = self._runtime(completed_connection)
        completed_runtime.ctx.operation_id = "op-completed"
        completed = unread_nodes_exit._UnreadExitNodes(completed_runtime).finalize(
            {"status": "completed", "reason": None, "page_kind": "messages"})
        self.assertEqual(completed["status"], "completed")
        row = completed_connection.execute(
            "SELECT ended_at, final_status, final_reason FROM operation_records"
            " WHERE operation_id = ?", ("op-completed",),
        ).fetchone()
        self.assertIsNotNone(row["ended_at"])
        self.assertEqual(row["final_status"], "completed")
        self.assertIsNone(row["final_reason"])

    def test_failed_finalize_and_paused_operation_reuse(self):
        """失败路径写 failed 终态；暂停 operation 仍可被下一次根运行复用。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        runtime = self._runtime(connection)
        runtime.ctx.operation_id = "op-unknown-old"
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-unknown-old", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T09:00:00+08:00",
            ))
        unread_nodes_exit._UnreadExitNodes(runtime).finalize(
            {"status": "failed", "reason": "synthetic_failure"})
        row = connection.execute(
            "SELECT ended_at, final_status, final_reason FROM operation_records"
            " WHERE operation_id = ?", ("op-unknown-old",),
        ).fetchone()
        self.assertIsNotNone(row["ended_at"])
        self.assertEqual(row["final_status"], "failed")
        self.assertEqual(row["final_reason"], "synthetic_failure")

        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-paused", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T10:00:00+08:00",
                ended_at="2026-12-20T10:01:00+08:00",
                final_status="paused", final_reason="unknown_page",
            ))
        root, created = records.ensure_root_operation(
            connection, workflow_id=records.HR_WORKFLOW_ID, platform="boss",
            operation_id="op-candidate",
        )
        self.assertFalse(created)
        self.assertEqual(root, "op-paused")

    def test_partial_coverage_unproven_finalize_and_reused_paused_operation_audit(self):
        """覆盖未证明 partial 写准确终态并暴露脱敏字段；复用暂停 operation 后终态被更新。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-coverage", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T09:00:00+08:00",
            ))
            insert_model(connection, OperationRecord(
                operation_id="op-paused-reuse", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T09:00:00+08:00",
                ended_at="2026-12-20T09:01:00+08:00",
                final_status="paused", final_reason="unknown_page",
            ))

        runtime = self._runtime(connection)
        runtime.ctx.operation_id = "op-coverage"
        runtime.counts["_status"] = "partial"
        runtime.counts["_reason_text"] = "list_coverage_unproven"
        result = unread_nodes_exit._UnreadExitNodes(runtime).finalize({
            "status": "completed", "reason": None, "page_kind": "messages",
            "coverage_unproven": True, "seen_viewports": ["viewport-1", "viewport-2"],
        })
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reason"], "list_coverage_unproven")
        row = connection.execute(
            "SELECT ended_at, final_status, final_reason FROM operation_records"
            " WHERE operation_id = 'op-coverage'"
        ).fetchone()
        self.assertIsNotNone(row["ended_at"])
        self.assertEqual(row["final_status"], "partial")
        self.assertEqual(row["final_reason"], "list_coverage_unproven")

        runtime.checkpoint = SimpleNamespace(
            update=lambda *a, **k: None, resolve=lambda reason: None,
            summary=lambda: {},
        )
        runtime.ui_recovery = SimpleNamespace(attempts=0)
        runtime.pending_fact_keys = set()
        runtime.phase_timing_payload = lambda: {}
        runtime.max_conversations = None
        payload = unread_graph._result_payload(
            runtime, {
                "status": "partial", "reason": "list_coverage_unproven",
                "stage": "finalized", "coverage_unproven": True,
                "seen_viewports": ["viewport-1", "viewport-2"],
            },
            resumed=False, created=True,
            checkpoint_file=Path("synthetic.sqlite3"),
        )
        self.assertEqual(payload["scan_scope"], "observed_viewports")
        self.assertTrue(payload["coverage_unproven"])
        self.assertEqual(payload["observed_viewports"], 2)

        root, created = records.ensure_root_operation(
            connection, workflow_id=records.HR_WORKFLOW_ID, platform="boss",
            operation_id="op-new-candidate",
        )
        self.assertFalse(created)
        self.assertEqual(root, "op-paused-reuse")
        reused_runtime = self._runtime(connection)
        reused_runtime.ctx.operation_id = root
        reused_runtime.counts["_status"] = "partial"
        reused_runtime.counts["_reason_text"] = "list_coverage_unproven"
        reused = unread_nodes_exit._UnreadExitNodes(reused_runtime).finalize({
            "status": "completed", "reason": None, "page_kind": "messages",
        })
        self.assertEqual(reused["status"], "partial")
        self.assertEqual(reused["reason"], "list_coverage_unproven")
        reused_row = connection.execute(
            "SELECT ended_at, final_status, final_reason FROM operation_records"
            " WHERE operation_id = 'op-paused-reuse'"
        ).fetchone()
        self.assertIsNotNone(reused_row["ended_at"])
        self.assertNotEqual(reused_row["ended_at"], "2026-12-20T09:01:00+08:00")
        self.assertEqual(reused_row["final_status"], "partial")
        self.assertEqual(reused_row["final_reason"], "list_coverage_unproven")


class UnknownSendReconcileRecordTests(unittest.TestCase):
    """覆盖 unknown_send（unread_reply_send）的只读证据原子收敛与幂等。"""

    CONVERSATION = "boss:contact:synthetic-unknown-send"
    MESSAGE = "boss:unread:synthetic-unknown-send"
    OBSERVATION = "boss:observation:synthetic-unknown-send"
    REPLY_TEXT = "合成回复原文"
    OUTBOUND_KEY = "boss:unread:outbound:synthetic-verified"

    def _seed(self, connection):
        """建立 unknown_send 对应的 discovery/graph_action/hr_reply/followup 记录。"""

        now = "2026-12-25T09:00:00+08:00"
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-unknown-send-old", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at=now,
            ))
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION, platform="boss",
                contact_name="合成联系人", company="合成公司", position="合成职位",
            ))
            insert_model(connection, HRMessage(
                message_key=self.MESSAGE, conversation_key=self.CONVERSATION,
                platform="boss", direction="inbound", message_type="text",
                content="合成入站问题", classification="unread_hr_evidence_v1",
                observed_at=now,
            ))
        with transaction(connection):
            discovery_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-send-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="unread_discovery", subject_type="capture",
                subject_key=self.OBSERVATION,
                decision_value=json.dumps({
                    "version": 1, "state": "unknown", "platform": "boss",
                    "conversation_key": self.CONVERSATION,
                    "observation": {"ref": {
                        "company": "合成公司", "contact": "合成联系人",
                        "job": "合成职位", "identity_ambiguous": False,
                    }},
                }, ensure_ascii=False),
                authorized=True, authorization_source="none", action_taken=1,
                action_result="unknown", created_at=now, updated_at=now,
            ))
            reply_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-send-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="hr_reply", subject_type="message", subject_key=self.MESSAGE,
                decision_value=json.dumps({
                    "version": 1, "state": "unknown",
                    "reply_text": self.REPLY_TEXT,
                }, ensure_ascii=False),
                authorized=True, authorization_source="policy_default", action_taken=1,
                action_result="unknown", created_at=now, updated_at=now,
            ))
            input_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-send-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="graph_action", subject_type="message", subject_key=self.MESSAGE,
                decision_value=json.dumps({
                    "version": 1, "state": "reserved", "action_type": "unread_reply_input",
                    "subject_type": "message", "subject_key": self.MESSAGE,
                    "transitions": [], "reconcile_attempts": 0,
                }, ensure_ascii=False),
                authorized=False, authorization_source="none", action_taken=0,
                action_result="pending", created_at=now, updated_at=now,
            ))
            send_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-send-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="graph_action", subject_type="message", subject_key=self.MESSAGE,
                decision_value=json.dumps({
                    "version": 1, "state": "unknown", "action_type": "unread_reply_send",
                    "subject_type": "message", "subject_key": self.MESSAGE,
                    "transitions": [{"from": "reserved", "to": "unknown",
                                     "at": now, "observed": False}],
                    "reconcile_attempts": 0,
                }, ensure_ascii=False),
                authorized=False, authorization_source="none", action_taken=1,
                action_result="unknown", created_at=now, updated_at=now,
            ))
            followup_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-send-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="hr_followup", subject_type="message", subject_key=self.MESSAGE,
                decision_value=json.dumps({
                    "version": 1, "state": "pending",
                    "conversation_key": self.CONVERSATION,
                    "message_key": self.MESSAGE,
                    "reason_codes": ["unknown_send"],
                    "unknown_action_type": "unread_reply_send",
                }, ensure_ascii=False),
                authorized=False, authorization_source="none", action_taken=0,
                action_result="pending", created_at=now, updated_at=now,
            ))
        return int(discovery_id), int(reply_id), int(input_id), int(send_id), int(followup_id)

    def _ctx(self, connection, operation_id="op-unknown-send-verify"):
        """登记新的只读核对 operation 并返回运行时上下文。"""

        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-25T09:05:00+08:00",
            ))
        return RunContext(connection, operation_id, 90)

    def _verification(self, result, *, keys=()):
        """构造通过只读核对的结构化脱敏证据。"""

        return {
            "source": "inbox_verify",
            "status": "verified",
            "reason_code": (
                "outbound_unique_match" if result == "performed"
                else "outbound_matches_zero"
            ),
            "observed_at": "2026-12-25T09:05:00+08:00",
            "evidence_ref": "synthetic-evidence-ref",
            "scan_complete": True,
            "budget_exhausted": False,
            "target_inbound_visible": True,
            "unmatched_outbound_message_keys": list(keys),
        }

    def _rows(self, connection, ids):
        """读取关键决策行的 action_result、action_taken 与 payload。"""

        discovery_id, reply_id, input_id, send_id, followup_id = ids
        rows = {}
        for name, decision_id in (
            ("discovery", discovery_id), ("reply", reply_id), ("input", input_id),
            ("send", send_id), ("followup", followup_id),
        ):
            row = connection.execute(
                "SELECT action_result, action_taken, decision_value"
                " FROM workflow_decisions WHERE id = ?", (decision_id,),
            ).fetchone()
            rows[name] = (row["action_result"], row["action_taken"],
                          json.loads(row["decision_value"]))
        return rows

    def test_zero_match_converges_not_performed_and_unblocks_admission(self):
        """尾部与目标范围完整且零匹配时，未发出收敛关闭全部关联记录并解除准入。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ids = self._seed(connection)
        ctx = self._ctx(connection)
        runtime = SimpleNamespace(
            ctx=ctx, counts=dict(unread_graph._base_counts()),
            authorize_actions={"resume": True, "wechat": True, "phone": True},
            checkpoint=SimpleNamespace(update=lambda *a, **k: None, resolve=lambda reason: None),
            recovery={}, connection=connection,
        )
        blocked = unread_nodes_entry._UnreadEntryNodes(runtime).admission({})
        self.assertEqual(blocked["reason"], "unresolved_discovery_requires_reconciliation")

        self.assertTrue(records.reconcile_unknown_unread_reply_send(
            ctx, conversation_key=self.CONVERSATION, message_key=self.MESSAGE,
            followup_id=ids[4], result="not_performed",
            verification=self._verification("not_performed"),
            note="unknown_send_verified_not_sent",
        ))
        rows = self._rows(connection, ids)
        self.assertEqual(rows["reply"][0], "not_performed")
        self.assertEqual(rows["reply"][1], 0)
        self.assertEqual(rows["reply"][2]["state"], "not_performed")
        self.assertEqual(rows["reply"][2]["reconcile_evidence"]["reason_code"],
                         "outbound_matches_zero")
        self.assertEqual(rows["send"][0], "not_performed")
        self.assertEqual(rows["send"][2]["state"], "not_performed")
        self.assertEqual(rows["input"][0], "not_performed")
        self.assertEqual(rows["input"][2]["state"], "not_performed")
        self.assertEqual(rows["followup"][0], "dismissed")
        self.assertEqual(rows["followup"][2]["resolution"], "not_performed")
        self.assertEqual(rows["discovery"][0], "not_performed")
        self.assertEqual(rows["discovery"][2]["reconciled_from"], "unknown")
        self.assertEqual(records.unresolved_unread_discoveries(connection), [])
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'"
        ).fetchone()[0], 0)
        self.assertEqual(rows["reply"][2]["transitions"][-1]["to"], "not_performed")

        admitted = unread_nodes_entry._UnreadEntryNodes(runtime).admission({})
        self.assertEqual(admitted["stage"], "admitted")
        self.assertIsNone(admitted["pause_reason"])
        before = {name: json.dumps(row[2], sort_keys=True, ensure_ascii=False)
                  for name, row in rows.items()}
        # 重复收敛幂等：不变更状态/transition，不新增消息。
        self.assertTrue(records.reconcile_unknown_unread_reply_send(
            ctx, conversation_key=self.CONVERSATION, message_key=self.MESSAGE,
            followup_id=ids[4], result="not_performed",
            verification=self._verification("not_performed"),
            note="unknown_send_verified_not_sent",
        ))
        after = self._rows(connection, ids)
        for name in before:
            self.assertEqual(json.dumps(after[name][2], sort_keys=True, ensure_ascii=False),
                             before[name])

    def test_unique_match_converges_performed_answered_and_is_idempotent(self):
        """恰有一条匹配回复原文的未记录出站时收敛为已发送并保存唯一出站。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ids = self._seed(connection)
        ctx = self._ctx(connection)
        self.assertTrue(records.reconcile_unknown_unread_reply_send(
            ctx, conversation_key=self.CONVERSATION, message_key=self.MESSAGE,
            followup_id=ids[4], result="performed",
            verification=self._verification("performed", keys=(self.OUTBOUND_KEY,)),
            outbound_message_key=self.OUTBOUND_KEY, outbound_text=self.REPLY_TEXT,
            note="unknown_send_verified_sent",
        ))
        rows = self._rows(connection, ids)
        self.assertEqual(rows["reply"][0], "performed")
        self.assertEqual(rows["reply"][2]["state"], "sent")
        self.assertEqual(rows["reply"][2]["outbound_message_key"], self.OUTBOUND_KEY)
        self.assertEqual(rows["send"][0], "performed")
        self.assertEqual(rows["input"][0], "performed")
        self.assertEqual(rows["followup"][0], "answered")
        self.assertEqual(rows["followup"][2]["resolution"], "performed")
        self.assertEqual(rows["discovery"][0], "performed")
        self.assertEqual(records.unresolved_unread_discoveries(connection), [])
        outbound = connection.execute(
            "SELECT direction, content, classification, reason_code"
            " FROM hr_messages WHERE message_key = ?", (self.OUTBOUND_KEY,),
        ).fetchone()
        self.assertEqual(
            (outbound["direction"], outbound["content"], outbound["classification"],
             outbound["reason_code"]),
            ("outbound", self.REPLY_TEXT, "new_outbound_verified",
             "unread_hr_reply_verified"),
        )
        transitions_before = len(rows["reply"][2]["transitions"])
        self.assertTrue(records.reconcile_unknown_unread_reply_send(
            ctx, conversation_key=self.CONVERSATION, message_key=self.MESSAGE,
            followup_id=ids[4], result="performed",
            verification=self._verification("performed", keys=(self.OUTBOUND_KEY,)),
            outbound_message_key=self.OUTBOUND_KEY, outbound_text=self.REPLY_TEXT,
            note="unknown_send_verified_sent",
        ))
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE message_key = ?", (self.OUTBOUND_KEY,),
        ).fetchone()[0], 1)
        self.assertEqual(len(self._rows(connection, ids)["reply"][2]["transitions"]),
                         transitions_before)

    def test_invalid_or_mismatched_evidence_keeps_all_records_unknown(self):
        """文案不一致、发现出站或身份不符时拒绝收敛且不留下部分更新。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ids = self._seed(connection)
        ctx = self._ctx(connection)
        cases = (
            ("not_performed_with_outbound",
             dict(result="not_performed",
                  verification=self._verification("not_performed", keys=(self.OUTBOUND_KEY,)))),
            ("performed_text_mismatch",
             dict(result="performed",
                  verification=self._verification("performed", keys=(self.OUTBOUND_KEY,)),
                  outbound_message_key=self.OUTBOUND_KEY, outbound_text="不同文案")),
            ("performed_missing_key",
             dict(result="performed",
                  verification=self._verification("performed", keys=()),
                  outbound_message_key=None, outbound_text=self.REPLY_TEXT)),
        )
        for name, kwargs in cases:
            with self.subTest(case=name):
                with self.assertRaises(records.RecordError) as rejected:
                    records.reconcile_unknown_unread_reply_send(
                        ctx, conversation_key=self.CONVERSATION, message_key=self.MESSAGE,
                        followup_id=ids[4],
                        note="unknown_send_verified",
                        **kwargs,
                    )
                self.assertEqual(rejected.exception.reason,
                                 "unread_reply_send_evidence_invalid")
                rows = self._rows(connection, ids)
                self.assertEqual(rows["reply"][0], "unknown")
                self.assertEqual(rows["send"][0], "unknown")
                self.assertEqual(rows["input"][0], "pending")
                self.assertEqual(rows["followup"][0], "pending")
                self.assertEqual(rows["discovery"][0], "unknown")
                self.assertEqual(len(records.unresolved_unread_discoveries(connection)), 1)
        with self.assertRaises(records.RecordError) as mismatch:
            records.reconcile_unknown_unread_reply_send(
                ctx, conversation_key="boss:contact:other", message_key=self.MESSAGE,
                followup_id=ids[4], result="not_performed",
                verification=self._verification("not_performed"),
                note="unknown_send_verified_not_sent",
            )
        self.assertEqual(mismatch.exception.reason, "hr_evidence_conversation_mismatch")


class UnreadReviewRecordTests(unittest.TestCase):
    """持久未读审核项的幂等创建、脱敏与人工关闭合同。"""

    def test_save_is_idempotent_and_resolve_closes_once(self) -> None:
        """相同 kind/reason/scope 复用同一 pending 项；关闭后不反转、不含明文身份。"""

        from workflows.unread_review import (
            count_pending_unread_reviews,
            list_pending_unread_reviews,
            resolve_unread_review,
            save_unread_review,
        )

        connection = open_db(":memory:")
        ctx = RunContext(connection=connection, operation_id="op-review", max_seconds=60)
        try:
            with transaction(connection):
                insert_model(connection, OperationRecord(
                    operation_id="op-review", platform="boss", workflow_id="unread_hr",
                    started_at="2026-12-22T10:00:00+08:00",
                ))
            first, created = save_unread_review(
                ctx, kind="capture_needs_review", reason="no_inbound_evidence",
                category="B", conversation_key="synthetic-contact-key",
            )
            second, created_again = save_unread_review(
                ctx, kind="capture_needs_review", reason="no_inbound_evidence",
                category="B", conversation_key="synthetic-contact-key",
            )
            other, created_other = save_unread_review(
                ctx, kind="capture_needs_review", reason="no_inbound_evidence",
                category="B", conversation_key="synthetic-other-key",
            )
            self.assertEqual((first, created), (second, True))
            self.assertFalse(created_again)
            self.assertTrue(created_other)
            self.assertNotEqual(first, other)
            self.assertEqual(count_pending_unread_reviews(connection), 2)
            pending = list_pending_unread_reviews(connection)
            self.assertEqual(len(pending), 2)
            row = connection.execute(
                "SELECT subject_key, decision_value FROM workflow_decisions WHERE id = ?",
                (first,),
            ).fetchone()
            self.assertNotIn("synthetic-contact-key", row["subject_key"])
            self.assertNotIn("synthetic-contact-key", row["decision_value"])
            self.assertTrue(resolve_unread_review(
                ctx, first, resolution="dismissed", note="用户已确认",
            ))
            self.assertFalse(resolve_unread_review(
                ctx, first, resolution="dismissed", note="重复关闭",
            ))
            self.assertEqual(count_pending_unread_reviews(connection), 1)
        finally:
            connection.close()

    def test_record_run_review_writes_local_iso_operation_timestamps(self) -> None:
        """旧默认值库上多轮记录运行审核仍写本地 ISO，重复审核幂等且 schema 校验通过。"""

        from workflows.unread_review import record_run_review

        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        legacy_created_at = (
            "    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n"
            ");\n"
            "CREATE INDEX IF NOT EXISTS idx_operation_records_started_at"
        )
        current_created_at = (
            "    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))\n"
            ");\n"
            "CREATE INDEX IF NOT EXISTS idx_operation_records_started_at"
        )
        legacy_schema = schema.replace(current_created_at, legacy_created_at)
        self.assertNotEqual(legacy_schema, schema)
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "legacy-review.sqlite3"
            existing = "2026-12-24T10:00:00+08:00"
            seed = sqlite3.connect(db_path)
            try:
                seed.executescript(legacy_schema)
                seed.execute(
                    "INSERT INTO operation_records(operation_id, platform, workflow_id,"
                    " started_at, ended_at, final_status, final_reason, created_at)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    ("op-existing", "boss", "unread_hr", existing, existing,
                     "completed", "existing", existing),
                )
                seed.commit()
            finally:
                seed.close()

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
            self.assertTrue(first["created"])
            self.assertFalse(repeated["created"])
            self.assertEqual(repeated["decision_id"], first["decision_id"])
            self.assertTrue(second["created"])
            self.assertNotEqual(second["decision_id"], first["decision_id"])

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            try:
                operations = conn.execute(
                    "SELECT operation_id, workflow_id, started_at, ended_at, final_status,"
                    " final_reason, created_at FROM operation_records ORDER BY rowid"
                ).fetchall()
                decisions = conn.execute(
                    "SELECT operation_id, decision_value, created_at, updated_at"
                    " FROM workflow_decisions WHERE decision_type = 'unread_review'"
                    " ORDER BY id"
                ).fetchall()
            finally:
                conn.close()
            report = validate_schema_report(db_path)

        self.assertEqual(len(operations), 3)
        self.assertEqual(operations[0]["operation_id"], "op-existing")
        self.assertEqual(operations[0]["created_at"], existing)
        timestamp = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$"
        for row in operations[1:]:
            self.assertEqual(row["workflow_id"], "auto_supervisor")
            self.assertEqual(row["final_status"], "completed")
            self.assertEqual(row["final_reason"], "review_recorded")
            self.assertEqual(row["started_at"], row["ended_at"])
            self.assertEqual(row["started_at"], row["created_at"])
            for key in ("started_at", "ended_at", "created_at"):
                self.assertRegex(row[key], timestamp)
        self.assertEqual(len(decisions), 2)
        self.assertEqual(len({row["operation_id"] for row in decisions}), 2)
        for row in decisions:
            self.assertRegex(row["created_at"], timestamp)
            self.assertRegex(row["updated_at"], timestamp)
            self.assertEqual(
                json.loads(row["decision_value"])["created_at"], row["created_at"]
            )
        self.assertTrue(report["valid"], report["reason_codes"])
        self.assertNotIn("timestamp_format_mixed", report["reason_codes"])
        for column in ("started_at", "ended_at", "created_at"):
            formats = report["timestamp_formats"][f"operation_records.{column}"]
            self.assertEqual(formats["legacy_space_count"], 0)
            self.assertEqual(formats["local_iso_0800_count"], 3)


class UnreadFilterCoverageTests(unittest.TestCase):
    """验证未读筛选生效、红点未知行候选、跨屏滚动与收尾覆盖证明。"""

    @staticmethod
    def _row(
        contact: str, unread: bool | None, *, company: str = "合成公司",
        row_evidence: tuple[str, ...] = (),
    ) -> ConversationSummary:
        """构造带稳定公司+联系人身份的合成列表行。"""

        return ConversationSummary(
            ref=ConversationRef(contact=contact, company=company, message_id=sha256(contact.encode()).hexdigest()),
            kind=ConversationKind.HR,
            unread=unread,
            row_evidence=row_evidence or ("visible_bounds",),
        )

    def test_unread_filter_accepts_red_badge_unknown_hr_row_as_candidate(self) -> None:
        """未读筛选已生效时，红点未被 XML/截图证实为 unknown 的 HR 行仍须处理。"""

        row = self._row("李女士", None, company="渣打环球服务中心")
        listing = ListPage(
            items=(row,), filter_active=True, filter_mode="unread",
            page=PageState(PageKind.MESSAGES), bottom_reached=False,
            viewport_id="v-unread", ui_xml="<synthetic/>",
        )
        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        with patch.object(unread_nodes_entry, "_read_message_list", return_value=listing), \
                patch.object(node, "_already_answered", return_value=False):
            scanned = node.scan_list({})

        self.assertEqual(scanned["stage"], "list_scanned")
        self.assertEqual(scanned["candidate"]["ref"]["contact"], "李女士")
        self.assertEqual(scanned["candidate"]["ref"]["company"], "渣打环球服务中心")
        self.assertIsNone(scanned["candidate"]["unread"])
        self.assertIsNotNone(scanned["candidate_listing_handle"])

        clipped = replace(
            listing,
            items=(self._row("合成裁剪行", None, row_evidence=("row_incomplete_or_clipped",)),),
            bottom_reached=True,
        )
        runtime2 = _visual_runtime()
        node2 = unread_graph._UnreadGraphNodes(runtime2)
        with patch.object(unread_nodes_entry, "_read_message_list", return_value=clipped), \
                patch.object(node2, "_already_answered", return_value=False):
            no_candidate = node2.scan_list({})
        self.assertIsNone(no_candidate["candidate"])
        self.assertEqual(no_candidate["stage"], "list_coverage_unproven")
        self.assertTrue(no_candidate["coverage_unproven"])

    def test_unread_filter_stale_or_contradictory_list_is_coverage_unproven(self) -> None:
        """仍显示明确已读 HR 行或动作层标记旧列表时不得报 completed。"""

        cases = (
            ("read_row", (self._row("合成已读", False),)),
            ("content_flag", (self._row("合成未读", True),)),
        )
        for name, items in cases:
            with self.subTest(case=name):
                kwargs = (
                    {"status_evidence": ("filter_content_unconfirmed",)}
                    if name == "content_flag" else {}
                )
                listing = ListPage(
                    items=items, filter_active=True, filter_mode="unread",
                    page=PageState(PageKind.MESSAGES), bottom_reached=True,
                    viewport_id=f"v-{name}", ui_xml="<synthetic/>", **kwargs,
                )
                runtime = _visual_runtime()
                node = unread_graph._UnreadGraphNodes(runtime)
                with patch.object(unread_nodes_entry, "_read_message_list", return_value=listing), \
                        patch.object(node, "_already_answered", return_value=False):
                    result = node.scan_list({})
                self.assertEqual(result["stage"], "list_coverage_unproven")
                self.assertTrue(result["coverage_unproven"])
                self.assertIsNone(result["candidate"])
                self.assertEqual(runtime.counts["_status"], "partial")
                self.assertEqual(runtime.counts["_reason_text"], "list_coverage_unproven")

    def test_apply_filter_unconfirmed_content_routes_to_coverage_unproven(self) -> None:
        """动作层标记筛选内容未确认时，紧随的扫描不得继续完成而应未证明收尾。"""

        stale = ListPage(
            items=(), filter_active=True, filter_mode="unread",
            page=PageState(PageKind.MESSAGES), bottom_reached=True,
            viewport_id="v-stale", ui_xml="<synthetic/>",
            status_evidence=("filter_content_unconfirmed",),
        )
        actions = SimpleNamespace(set_conversation_filter=MagicMock(return_value=stale))
        runtime = _visual_runtime(mode="fallback", actions=actions)
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {"original_filter_active": False, "entry_mode": "fresh"}
        applied = node.apply_filter(state)
        self.assertEqual(applied["stage"], "filter_applied")
        state.update(applied)

        scanned = node.scan_list(state)

        self.assertEqual(scanned["stage"], "list_coverage_unproven")
        self.assertTrue(scanned["coverage_unproven"])
        self.assertEqual(runtime.counts["_status"], "partial")
        self.assertEqual(runtime.counts["_reason_text"], "list_coverage_unproven")

    def test_unread_scan_scrolls_beyond_first_screen_to_red_badge_conversation(self) -> None:
        """首屏之外的红点会话经滚动进入下一视口后仍被发现并选中。"""

        handled_row = self._row("已处理联系人", True)
        first = ListPage(
            items=(handled_row,), filter_active=True, filter_mode="unread",
            page=PageState(PageKind.MESSAGES), bottom_reached=False,
            viewport_id="viewport-1", ui_xml="<synthetic/>",
        )
        second = ListPage(
            items=(self._row("李女士", True, company="渣打环球服务中心"),),
            filter_active=True, filter_mode="unread",
            page=PageState(PageKind.MESSAGES), bottom_reached=True,
            viewport_id="viewport-2", ui_xml="<synthetic/>",
        )
        handled_key = unread_graph._identity_key(handled_row.ref)
        actions = SimpleNamespace(
            boss_package="com.hpbr.bosszhipin",
            scroll_conversations=MagicMock(return_value=replace(second, changed=True)),
        )
        runtime = _visual_runtime(actions=actions)
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {"handled": [handled_key], "scan_direction": "down"}
        with patch.object(unread_nodes_entry, "_read_message_list", return_value=first), \
                patch.object(node, "_already_answered", return_value=False):
            scanned = node.scan_list(state)
        self.assertEqual(scanned["stage"], "list_scanned")
        self.assertIsNone(scanned["candidate"])
        self.assertEqual(scanned["seen_viewports"], ["viewport-1"])
        state.update(scanned)

        scrolled = node.scroll_list(state)
        self.assertEqual(scrolled["stage"], "list_scrolled")
        actions.scroll_conversations.assert_called_once_with(
            "down", timeout_s=unread_nodes_entry._timeout(runtime.ctx),
        )
        state.update(scrolled)

        with patch.object(unread_nodes_entry, "_read_message_list", return_value=second), \
                patch.object(node, "_already_answered", return_value=False):
            found = node.scan_list(state)
        self.assertEqual(found["stage"], "list_scanned")
        self.assertEqual(found["candidate"]["ref"]["contact"], "李女士")
        self.assertEqual(found["candidate"]["ref"]["company"], "渣打环球服务中心")

    def test_restore_filter_flags_leftover_unread_and_handled_rows_stay_clean(self) -> None:
        """恢复“全部”后发现未处理未读行报覆盖未证明；已处理行重复恢复保持幂等。"""

        leftover = self._row("李女士", True, company="渣打环球服务中心")
        handled = self._row("已处理联系人", True)
        restored = ListPage(
            items=(self._row("已读联系人", False), leftover),
            filter_active=False, filter_mode="all",
            page=PageState(PageKind.MESSAGES), ui_xml="<synthetic/>",
        )
        actions = SimpleNamespace(
            restore_conversation_filter=MagicMock(return_value=restored),
        )
        runtime = _visual_runtime(actions=actions)
        node = unread_graph._UnreadGraphNodes(runtime)
        with patch.object(node, "_already_answered", return_value=False):
            result = node.restore_filter({
                "filter_touched": True, "original_filter_active": False,
                "handled": [],
            })
        self.assertEqual(result["stage"], "filter_restored")
        self.assertTrue(result.get("coverage_unproven"))
        self.assertEqual(runtime.counts["_status"], "partial")
        self.assertEqual(runtime.counts["_reason_text"], "list_coverage_unproven")
        self.assertEqual(runtime.counts["filter_restored"], 1)

        handled_listing = replace(restored, items=(handled,))
        actions2 = SimpleNamespace(
            restore_conversation_filter=MagicMock(return_value=handled_listing),
        )
        runtime2 = _visual_runtime(actions=actions2)
        node2 = unread_graph._UnreadGraphNodes(runtime2)
        handled_key = unread_graph._identity_key(handled.ref)
        with patch.object(node2, "_already_answered", return_value=False):
            clean = node2.restore_filter({
                "filter_touched": True, "original_filter_active": False,
                "handled": [handled_key],
            })
        self.assertEqual(clean["stage"], "filter_restored")
        self.assertNotIn("coverage_unproven", clean)
        self.assertNotIn("_status", runtime2.counts)
        self.assertEqual(runtime2.counts["filter_restored"], 1)

    def test_mixed_unread_filter_list_scans_badge_hr_and_skips_system_card(self) -> None:
        """未读筛选下系统卡片跳过、红点 HR 行成为候选并进入打开流程，未处理时恢复不报完成。"""

        from actions.boss import messages
        from tests.test_boss_messages import _unread_filter_mixed_list_xml

        listing = messages.parse_conversation_list(
            PageState(PageKind.MESSAGES), _unread_filter_mixed_list_xml(),
            filter_source="unread",
        )
        runtime = _visual_runtime()
        node = unread_graph._UnreadGraphNodes(runtime)
        with patch.object(unread_nodes_entry, "_read_message_list", return_value=listing), \
                patch.object(node, "_already_answered", return_value=False):
            scanned = node.scan_list({})

        self.assertEqual(scanned["stage"], "list_scanned")
        self.assertEqual(scanned["candidate"]["ref"]["contact"], "合成联系人")
        self.assertEqual(scanned["candidate"]["ref"]["company"], "合成环球服务中心")
        self.assertEqual(runtime.counts["system_skipped"], 1)
        self.assertEqual(runtime.counts["unknown_skipped"], 0)
        self.assertEqual(unread_graph._route_after_scan(scanned), "open_capture")

        restored = replace(listing, filter_active=False, filter_mode="all")
        actions = SimpleNamespace(restore_conversation_filter=MagicMock(return_value=restored))
        runtime2 = _visual_runtime(actions=actions)
        node2 = unread_graph._UnreadGraphNodes(runtime2)
        with patch.object(node2, "_already_answered", return_value=False):
            result = node2.restore_filter({
                "filter_touched": True, "original_filter_active": False, "handled": [],
            })
        self.assertEqual(result["stage"], "filter_restored")
        self.assertTrue(result.get("coverage_unproven"))
        self.assertEqual(runtime2.counts["_status"], "partial")
        self.assertEqual(runtime2.counts["_reason_text"], "list_coverage_unproven")


if __name__ == "__main__":
    unittest.main()
