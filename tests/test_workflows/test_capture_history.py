"""验证会话历史向上补读、滚动预算与已存帧复用。"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from actions.boss import BossActionError
from actions.boss.messages import ConversationRef, Message, MessageDirection
from workflows import records
from workflows.boss import unread_capture
from workflows.boss.unread_capture import collect_conversation_history
from tests.test_workflows.workflow_test_helpers import (
    _message,
    _system_notice,
    _view,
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


def _business_fillers(count: int, prefix: str = "f") -> list[Message]:
    """生成指定数量的出站业务填充消息，用于把视口撑过短会话阈值。"""

    return [
        _message(f"{prefix}{index}", MessageDirection.OUTBOUND, f"填充{index}")
        for index in range(count)
    ]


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

    def test_downward_restore_scroll_cap_pauses_under_unlimited_budget(self):
        """总预算无限且向下视口持续变化时，回位达到滚动上限仍暂停不无限等待。"""

        a1 = _message("a1", MessageDirection.INBOUND, "问题")
        down_views = [
            _view([a1, _message(f"y{index}", MessageDirection.INBOUND, f"变化{index}")])
            for index in range(20)
        ]

        with self.assertRaises(records.RecordError) as caught:
            self._run(
                up_views=[_view([a1], top=True)],
                down_views=down_views,
                fresh=_view([a1]),
                baseline=_view([a1]),
                ctx=_FakeHistoryContext(remaining=float("inf")),
            )

        self.assertEqual(caught.exception.reason, "history_restore_unconfirmed")
        self.assertEqual(
            self.last_actions.down_calls,
            1 + unread_capture.HISTORY_RESTORE_SCROLL_SLACK,
        )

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


class PendingScanBoundTests(unittest.TestCase):
    """待办恢复列表定位在无限预算与持续变化视口下必须有界退出。"""

    def test_pending_scan_stops_after_direction_scroll_limit(self):
        """两侧扫描各自达到上限仍无目标时按既有 target_unavailable 暂停不无限滚动。"""

        from actions.boss import ListPage, PageKind, PageState

        ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
        ctx = _FakeHistoryContext(remaining=float("inf"))

        class _Actions:
            """返回持续变化视口、永不匹配目标且无边界标记的合成动作。"""

            def __init__(self) -> None:
                """记录滚动次数，超过预期上限即失败避免测试卡住。"""

                self.scroll_calls = 0

            def read_conversation_list(self, *, timeout_s):
                """返回初始空列表视口。"""

                return self._page("v0")

            def scroll_conversations(self, direction, *, timeout_s):
                """每次返回新的视口标识，模拟内容持续变化且无顶部/底部证据。"""

                self.scroll_calls += 1
                if self.scroll_calls > unread_capture.PENDING_SCAN_SCROLL_LIMIT * 2 + 5:
                    raise AssertionError("unexpected unbounded scroll")
                return self._page(f"v{self.scroll_calls}")

            def _page(self, viewport_id):
                """构造消息列表页，不带候选行与边界标记。"""

                return ListPage(
                    items=(), viewport_id=viewport_id,
                    top_reached=None, bottom_reached=None, changed=True,
                    filter_active=False, filter_source="unfiltered",
                    page=PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin"),
                    ui_xml="<hierarchy/>",
                )

        actions = _Actions()
        with self.assertRaises(records.RecordError) as caught:
            unread_capture._open_pending_conversation(ctx, actions, ref)
        self.assertEqual(caught.exception.reason, "target_unavailable")
        self.assertEqual(
            actions.scroll_calls,
            unread_capture.PENDING_SCAN_SCROLL_LIMIT * 2,
        )
