"""验证工作流入口、授权边界和审计错误处理。"""

import unittest

from actions.boss import BossActionError
from actions.boss.messages import (
    ConversationRef,
    ConversationView,
    Message,
    MessageDirection,
    MessageType,
)
from database.models import OperationRecord
from database.queries import insert_model, open_db, transaction
from workflows import (
    WorkflowDecision,
    handle_unread_hr,
    handle_unread_hr_async,
    process_new_jobs,
    records,
)
from workflows.boss.unread_capture import collect_conversation_history
from workflows.context import RunContext
from workflows.decision import run_workflow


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
    ):
        """用脚本视口运行补读，返回结果供各用例断言。"""

        actions = _FakeHistoryActions(
            up_views=up_views,
            down_views=down_views,
            fresh=fresh,
            ctx=ctx,
            exhaust_after_down=exhaust_after_down,
        )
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
            collect_conversation_history(
                _FakeHistoryContext(),
                _FakeHistoryActions(
                    up_views=[_view([a1, b1], top=True)],
                    down_views=[_view([a1, b1], tail=True)],
                    fresh=_view([b1]),
                ),
                None,
                _view([a1, b1]),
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
            ctx, ConversationRef(contact="张 三", company="示例 公司", job="后端"),
        )

        self.assertTrue(first.startswith("boss:contact:"))
        self.assertEqual(first, second)
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_missing_company_observations_get_distinct_observed_keys(self):
        """缺公司时不靠姓名跨观察猜身份，两次观察各生成一次性键。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="李四", company=None)
        first = records.register_boss_hr(ctx, ref)
        second = records.register_boss_hr(ctx, ref)

        self.assertTrue(first.startswith("boss:observed:"))
        self.assertTrue(second.startswith("boss:observed:"))
        self.assertNotEqual(first, second)
        self.assertEqual(self._conversation_count(ctx), 2)

    def test_saved_key_with_missing_company_is_reused_without_new_row(self):
        """缺公司但传入已保存键时复用该会话，不新增会话行。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="王五", company=None)
        saved = records.register_boss_hr(ctx, ref)
        reused = records.register_boss_hr(ctx, ref, conversation_key=saved)

        self.assertEqual(reused, saved)
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_unknown_saved_key_with_missing_company_mints_observed_key(self):
        """缺公司且传入的键不存在时维持现状生成一次性观察键。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="赵六", company=None)
        key = records.register_boss_hr(
            ctx, ref, conversation_key="boss:observed:missing",
        )

        self.assertNotEqual(key, "boss:observed:missing")
        self.assertTrue(key.startswith("boss:observed:"))
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_saved_key_recapture_reuses_inbound_evidence(self):
        """二次采集沿用已保存键时，同一入站消息重复写入被幂等复用。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="孙七", company=None)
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


if __name__ == "__main__":
    unittest.main()