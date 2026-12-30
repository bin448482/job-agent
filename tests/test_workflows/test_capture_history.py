"""验证未读采集底部向上本地锚点后缀同步与待办定位边界。"""

import unittest
from unittest.mock import patch

from actions.boss import BossActionError, ListPage, PageKind, PageState
from actions.boss.messages import (
    ConversationRef,
    Message,
    MessageDirection,
    MessageType,
)
from workflows import records
from workflows.boss import unread_capture
from workflows.boss.unread_capture import sync_conversation_history
from workflows.context import RunContext
from tests.test_workflows.workflow_test_helpers import (
    _message,
    _system_notice,
    _view,
    make_unread_identity_context,
)


class _SyncContext:
    """提供可脚本化的剩余预算和可选业务库连接，驱动同步与回底。"""

    def __init__(self, *, connection=None, remaining: float = 1000.0) -> None:
        """记录连接、剩余预算和单次设备动作超时。"""

        self.connection = connection
        self.remaining = remaining
        self.timeout_s = 30.0

    def remaining_seconds(self) -> float:
        """返回当前剩余预算；测试可设置零表示预算耗尽。"""

        return self.remaining


class _SyncActions:
    """按脚本返回向上/向下滚动视口和回底后的最新视口，并记录滚动调用。"""

    def __init__(self, *, up_views=(), down_views=(), fresh=None) -> None:
        """保存脚本视口；脚本项为异常时直接抛出，耗尽继续报错避免静默。"""

        self.up_views = list(up_views)
        self.down_views = list(down_views)
        self.fresh = fresh
        self.up_call_kwargs: list[dict] = []
        self.down_call_kwargs: list[dict] = []
        self.read_calls = 0

    def scroll_conversation(self, direction, **kwargs):
        """返回下一条脚本视口并记录实际传入参数。"""

        queue = self.up_views if direction == "up" else self.down_views
        calls = self.up_call_kwargs if direction == "up" else self.down_call_kwargs
        calls.append(dict(kwargs))
        if not queue:
            raise AssertionError(f"unexpected {direction} scroll")
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def read_conversation(self, **kwargs):
        """返回回底后的最新视口；脚本为异常时抛错。"""

        self.read_calls += 1
        if isinstance(self.fresh, Exception):
            raise self.fresh
        if self.fresh is None:
            raise AssertionError("unexpected read_conversation")
        return self.fresh


def _card(content: str, *, message_id: str | None = None) -> Message:
    """构造无方向的大卡片上下文消息，验证其不参与锚点但可作后缀上下文。"""

    return Message(
        message_id=message_id,
        direction=MessageDirection.UNKNOWN,
        type=MessageType.CARD,
        content=content,
    )


def _seed_local(ctx: RunContext, conversation_key: str, rows) -> list[int]:
    """把虚构旧消息写入本地 hr_messages 并返回行主键列表。"""

    ids = []
    for index, (direction, content, observed_at) in enumerate(rows):
        ids.append(records._save_hr_message(
            ctx,
            conversation_key,
            f"synthetic-old-{index}",
            content,
            direction=direction,
            message_type="text",
            observed_at=observed_at,
        ))
    return ids


class HistoryAnchorSyncTests(unittest.TestCase):
    """底部向上逐条比对本地锚点、只返回新增后缀且不依赖固定滚动参数。"""

    def _local_context(self):
        """建立内存业务库与目标会话，返回真实上下文、引用和会话键。"""

        ctx = make_unread_identity_context(self)
        ref = ConversationRef(contact="合成联系人", company="合成公司")
        with patch.object(RunContext, "now_local", return_value="2026-12-30T09:00:00+08:00"):
            conversation_key = records.register_boss_hr(ctx, ref)
        return ctx, ref, conversation_key

    def test_stops_at_first_local_anchor_and_ignores_older_messages(self):
        """当前底部视口中遇到第一条本地已存在消息即停，旧消息不进后缀。"""

        ctx, ref, conversation_key = self._local_context()
        _seed_local(ctx, conversation_key, [
            ("inbound", "更旧问题", "2026-12-29T09:00:00+08:00"),
            ("outbound", "旧回答", "2026-12-29T09:01:00+08:00"),
        ])
        older = _message("old-more", MessageDirection.INBOUND, "更旧问题")
        anchor = _message("old-answer", MessageDirection.OUTBOUND, "旧回答")
        new_in = _message("new-in", MessageDirection.INBOUND, "本次新问题")
        new_out = _message("new-out", MessageDirection.OUTBOUND, "本次新回复")
        view = _view([older, anchor, new_in, new_out], tail=True)
        before_count = ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_messages",
        ).fetchone()[0]
        actions = _SyncActions()

        result = sync_conversation_history(
            ctx, actions, ref, view, conversation_key=conversation_key,
        )

        self.assertTrue(result["anchor_found"])
        self.assertTrue(result["complete"])
        self.assertFalse(result["partial"])
        self.assertEqual(result["messages"], ())
        self.assertEqual(result["initial_new_indices"], [2, 3])
        self.assertEqual(actions.up_call_kwargs, [])
        self.assertEqual(actions.down_call_kwargs, [])
        self.assertEqual(actions.read_calls, 0)
        self.assertEqual(ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_messages",
        ).fetchone()[0], before_count)

    def test_same_text_new_platform_message_is_not_misread_as_old_anchor(self):
        """已有同文旧消息带派生键时，新平台 ID 的同文消息仍作为新消息保留。"""

        ctx, ref, conversation_key = self._local_context()
        old_message = _message("old-id", MessageDirection.INBOUND, "相同文案")
        new_message = _message("new-id", MessageDirection.INBOUND, "相同文案")
        old_key = unread_capture.message_key_for(ref, conversation_key, old_message)
        self.assertTrue(old_key)
        records._save_hr_message(
            ctx, conversation_key, old_key, "相同文案",
            direction="inbound", message_type="text",
            observed_at="2026-12-29T09:00:00+08:00",
        )
        actions = _SyncActions()

        result = sync_conversation_history(
            ctx, actions, ref,
            _view([old_message, new_message], tail=True),
            conversation_key=conversation_key,
        )

        self.assertTrue(result["anchor_found"])
        self.assertEqual(result["initial_new_indices"], [1])
        self.assertEqual(result["messages"], ())

    def test_scrolls_up_until_anchor_and_returns_suffix_in_original_order(self):
        """底部无锚点时向上滚动，遇到锚点停止，后缀按旧到新顺序接回。"""

        ctx, ref, conversation_key = self._local_context()
        _seed_local(ctx, conversation_key, [
            ("inbound", "更早旧问题", "2026-12-29T09:00:00+08:00"),
            ("outbound", "旧锚点", "2026-12-29T09:01:00+08:00"),
        ])
        new1 = _message("new-1", MessageDirection.INBOUND, "新问题一")
        new2 = _message("new-2", MessageDirection.OUTBOUND, "新回复二")
        new3 = _message("new-3", MessageDirection.INBOUND, "新问题三")
        bottom = _view([new3], tail=True)
        upper = _view([
            _message("older-than-anchor", MessageDirection.INBOUND, "更早旧问题"),
            _message("old-anchor", MessageDirection.OUTBOUND, "旧锚点"),
            _card("大卡片上下文"),
            new1,
            new2,
        ])
        restored = _view([new3], tail=True)
        actions = _SyncActions(
            up_views=[upper], down_views=[restored], fresh=restored,
        )

        result = sync_conversation_history(
            ctx, actions, ref, bottom, conversation_key=conversation_key,
        )

        self.assertTrue(result["anchor_found"])
        self.assertFalse(result["reached_top"])
        self.assertTrue(result["complete"])
        self.assertFalse(result["partial"])
        self.assertEqual(
            [message.message_id for message in result["messages"]
             if message.type == MessageType.TEXT],
            ["new-1", "new-2"],
        )
        self.assertEqual(
            [message.content for message in result["messages"]
             if message.type == MessageType.TEXT],
            ["新问题一", "新回复二"],
        )
        # 卡片可作为新增后缀上下文，锚点以上的旧消息不被重新扫描或返回。
        self.assertIn("大卡片上下文", [
            message.content for message in result["messages"]
        ])
        self.assertNotIn("older-than-anchor", [
            message.message_id for message in result["messages"]
        ])
        self.assertEqual(result["initial_new_indices"], [0])
        self.assertEqual(len(actions.up_call_kwargs), 1)
        self.assertEqual(set(actions.up_call_kwargs[0]), {"timeout_s", "expected_ref"})
        self.assertEqual(len(actions.down_call_kwargs), 1)
        self.assertEqual(actions.read_calls, 1)

    def test_many_variable_screens_cards_and_metadata_do_not_break_anchor(self):
        """多屏长消息、大卡片与日期/送达元数据不影响逐条锚点判定。"""

        ctx, ref, conversation_key = self._local_context()
        anchor_text = "本地已保存的旧锚点"
        _seed_local(ctx, conversation_key, [
            ("inbound", anchor_text, "2026-12-29T09:00:00+08:00"),
        ])
        new_messages = [
            _message(
                f"new-{index}",
                MessageDirection.INBOUND if index % 2 == 0 else MessageDirection.OUTBOUND,
                f"消息{index}-" + "长" * (40 + index * 73),
            )
            for index in range(9)
        ]
        initial = _view([
            _card("初始大卡片" * 300),
            _system_notice("12:00"),
            new_messages[7],
            new_messages[8],
            _system_notice("已送达"),
        ], tail=True)
        up_views = []
        for index in range(6, 0, -1):
            up_views.append(_view([
                _card(f"大卡片{index}-" + "内容" * 800),
                _system_notice(f"2026-12-30 12:{index:02d}"),
                new_messages[index],
                new_messages[index + 1],
            ]))
        up_views.append(_view([
            _message("older-old", MessageDirection.INBOUND, "锚点以上旧消息"),
            _message("anchor", MessageDirection.INBOUND, anchor_text),
            _card("顶部卡片"),
            _system_notice("12:30"),
            new_messages[0],
            new_messages[1],
        ], top=True))
        restored = _view(list(initial.messages), tail=True)
        actions = _SyncActions(
            up_views=up_views, down_views=[restored], fresh=restored,
        )

        result = sync_conversation_history(
            ctx, actions, ref, initial, conversation_key=conversation_key,
        )

        self.assertTrue(result["anchor_found"])
        self.assertTrue(result["complete"])
        self.assertFalse(result["partial"])
        self.assertEqual(len(actions.up_call_kwargs), 7)
        for kwargs in actions.up_call_kwargs:
            self.assertEqual(set(kwargs), {"timeout_s", "expected_ref"})
        older_text = [
            message.content for message in result["messages"]
            if message.direction != MessageDirection.SYSTEM
            and message.type == MessageType.TEXT
        ]
        self.assertEqual(older_text, [message.content for message in new_messages[:7]])
        self.assertFalse(any(
            message.direction == MessageDirection.SYSTEM
            for message in result["messages"]
        ))
        self.assertNotIn("older-old", [
            message.message_id for message in result["messages"]
        ])
        # 初始视口内非系统消息属于新增后缀；系统元数据不计入。
        self.assertEqual(result["initial_new_indices"], [0, 2, 3])

    def test_new_conversation_without_anchor_reaches_top_and_collects_all(self):
        """全新会话无本地锚点时继续向上到顶部边界，顶部可见消息作为完整后缀。"""

        ctx, ref, conversation_key = self._local_context()
        new1 = _message("new-1", MessageDirection.INBOUND, "最早的新问题")
        new2 = _message("new-2", MessageDirection.OUTBOUND, "最早的回复")
        new3 = _message("new-3", MessageDirection.INBOUND, "后面的问题")
        new4 = _message("new-4", MessageDirection.OUTBOUND, "后面的回复")
        initial = _view([_card("底部卡片"), new3, new4], tail=True)
        up1 = _view([new1, _system_notice("12:01"), new2, new3])
        up2 = _view([_card("顶部卡片"), _system_notice("12:00"), new1, new2], top=True)
        restored = _view(list(initial.messages), tail=True)
        actions = _SyncActions(
            up_views=[up1, up2], down_views=[restored], fresh=restored,
        )

        result = sync_conversation_history(
            ctx, actions, ref, initial, conversation_key=conversation_key,
        )

        self.assertFalse(result["anchor_found"])
        self.assertTrue(result["reached_top"])
        self.assertTrue(result["complete"])
        self.assertFalse(result["partial"])
        self.assertEqual(
            [message.message_id for message in result["messages"]
             if message.type == MessageType.TEXT],
            ["new-1", "new-2"],
        )
        self.assertEqual(result["initial_new_indices"], [0, 1, 2])
        self.assertEqual(len(actions.up_call_kwargs), 2)

    def test_new_conversation_budget_exhausted_returns_incomplete_without_scroll(self):
        """无锚点且预算耗尽时保守返回未完成，不移动视口也不伪造历史。"""

        ctx, ref, conversation_key = self._local_context()
        initial = _view([
            _message("new-1", MessageDirection.INBOUND, "可见新问题"),
            _message("new-2", MessageDirection.OUTBOUND, "可见新回复"),
        ], tail=True)
        actions = _SyncActions()

        result = sync_conversation_history(
            _SyncContext(connection=ctx.connection, remaining=0.0),
            actions, ref, initial, conversation_key=conversation_key,
        )

        self.assertFalse(result["anchor_found"])
        self.assertFalse(result["reached_top"])
        self.assertFalse(result["complete"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["reason"], "history_budget_exhausted")
        self.assertEqual(result["messages"], ())
        self.assertEqual(result["initial_new_indices"], [0, 1])
        self.assertEqual(actions.up_call_kwargs, [])
        self.assertEqual(actions.down_call_kwargs, [])
        self.assertEqual(actions.read_calls, 0)

    def test_identity_or_page_scroll_error_is_rejected(self):
        """滚动遇到身份或页面异常时保持既有安全边界上抛，不吞作局部完整。"""

        for reason in ("identity_mismatch", "unsupported_page"):
            with self.subTest(reason=reason):
                ctx, ref, conversation_key = self._local_context()
                initial = _view([
                    _message("new-1", MessageDirection.INBOUND, "新问题"),
                ], tail=True)
                error = BossActionError(
                    reason=reason, page=None, trace_id=None, operation_id=None,
                )
                actions = _SyncActions(up_views=[error])

                with self.assertRaises(BossActionError) as caught:
                    sync_conversation_history(
                        ctx, actions, ref, initial, conversation_key=conversation_key,
                    )

                self.assertIs(caught.exception, error)
                self.assertEqual(actions.down_call_kwargs, [])
                self.assertEqual(actions.read_calls, 0)

    def test_restore_tail_change_pauses_with_existing_reason(self):
        """滚动后回底发现最新业务消息或现场变化时仍按 history_restore_unconfirmed 暂停。"""

        ctx, ref, conversation_key = self._local_context()
        _seed_local(ctx, conversation_key, [
            ("inbound", "旧锚点", "2026-12-29T09:00:00+08:00"),
        ])
        initial = _view([
            _message("new-1", MessageDirection.INBOUND, "最新问题"),
        ], tail=True)
        upper = _view([
            _message("anchor", MessageDirection.INBOUND, "旧锚点"),
            _message("new-0", MessageDirection.INBOUND, "上一屏新增"),
        ])
        restored = _view(list(initial.messages), tail=True)
        changed_fresh = _view([
            _message("new-1", MessageDirection.INBOUND, "最新问题"),
            _message("new-2", MessageDirection.INBOUND, "同步期间又来了新消息"),
        ], tail=True)
        actions = _SyncActions(
            up_views=[upper], down_views=[restored], fresh=changed_fresh,
        )

        with self.assertRaises(records.RecordError) as caught:
            sync_conversation_history(
                ctx, actions, ref, initial, conversation_key=conversation_key,
            )

        self.assertEqual(caught.exception.reason, "history_restore_unconfirmed")

    def test_repeated_capture_appends_suffix_once_and_never_rewrites_old_rows(self):
        """首次采集按顺序追加新增后缀，重复采集幂等不重写旧行也不产生重复行。"""

        ctx, ref, conversation_key = self._local_context()
        old_time = "2026-12-29T09:00:00+08:00"
        old_anchor = records._save_hr_message(
            ctx, conversation_key, "synthetic-old-anchor-value", "旧锚点问题",
            direction="inbound", message_type="text", observed_at=old_time,
        )
        old_anchor_row = tuple(ctx.connection.execute(
            "SELECT * FROM hr_messages WHERE id = ?", (old_anchor,),
        ).fetchone())
        new1 = _message("new-1", MessageDirection.INBOUND, "新问题一")
        new2 = _message("new-2", MessageDirection.INBOUND, "新问题二")
        initial = _view([new2], tail=True)
        upper = _view([
            _message("old-anchor", MessageDirection.INBOUND, "旧锚点问题"),
            new1,
        ])
        restored = _view([new2], tail=True)
        actions = _SyncActions(
            up_views=[upper], down_views=[restored], fresh=restored,
        )
        history = sync_conversation_history(
            ctx, actions, ref, initial, conversation_key=conversation_key,
        )
        self.assertEqual(
            [message.message_id for message in history["messages"]], ["new-1"],
        )

        def _opened(tag: str):
            """登记唯一观察并装配 prepare_capture 输入。"""

            decision_id, observation_key, fresh = records.save_unread_observation(
                ctx, {"ref": {}}, observation_key=f"boss:observation:history-{tag}",
            )
            self.assertTrue(fresh)
            return {
                "ctx": ctx,
                "ref": ref,
                "conversation_key": conversation_key,
                "observation_key": observation_key,
                "capture_key": unread_capture._capture_key(observation_key),
                "decision_id": decision_id,
                "view": initial,
                "history": history,
            }

        with patch.object(
            RunContext, "now_local", return_value="2026-12-30T10:00:00+08:00",
        ):
            prepared = unread_capture.prepare_capture(_opened("first"))
            capture, entries = prepared["capture"], prepared["entries"]
            self.assertEqual(
                [entry["direction"] for entry in entries], ["inbound", "inbound"],
            )
            self.assertTrue(entries[0].get("history_suffix"))
            self.assertEqual(capture["history_message_count"], 1)
            self.assertTrue(capture["history_anchor_found"])
            self.assertTrue(capture["history_complete"])
            self.assertTrue(capture["complete"])
            unread_capture.commit_capture(
                ctx, capture["decision_id"], capture, entries,
            )

            rows = [tuple(row) for row in ctx.connection.execute(
                "SELECT * FROM hr_messages ORDER BY observed_at, id",
            ).fetchall()]
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0], old_anchor_row)
            self.assertEqual(
                [row["content"] for row in ctx.connection.execute(
                    "SELECT content FROM hr_messages ORDER BY observed_at, id",
                ).fetchall()],
                ["旧锚点问题", "新问题一", "新问题二"],
            )
            self.assertEqual(capture["evidence_saved_count"], 2)

            second_actions = _SyncActions()
            second_history = sync_conversation_history(
                ctx, second_actions, ref, initial, conversation_key=conversation_key,
            )
            self.assertTrue(second_history["anchor_found"])
            self.assertEqual(second_history["initial_new_indices"], [])
            self.assertEqual(second_history["messages"], ())
            self.assertEqual(second_actions.up_call_kwargs, [])
            opened_second = _opened("second")
            opened_second["history"] = second_history
            with patch.object(
                RunContext, "now_local", return_value="2026-12-30T10:05:00+08:00",
            ):
                second = unread_capture.prepare_capture(opened_second)
                self.assertEqual(second["entries"], [])
                unread_capture.commit_capture(
                    ctx, second["capture"]["decision_id"],
                    second["capture"], second["entries"],
                )
                unread_capture.commit_capture(
                    ctx, second["capture"]["decision_id"],
                    second["capture"], second["entries"],
                )

            replay_rows = [tuple(row) for row in ctx.connection.execute(
                "SELECT * FROM hr_messages ORDER BY observed_at, id",
            ).fetchall()]
            self.assertEqual(replay_rows, rows)

    def test_infinite_budget_upward_ab_bounce_stops_partial_without_duplicates(self):
        """无限预算下向上同步在 A/B 两视口间回弹也会有限停止并保守返回 partial。"""

        ctx, ref, conversation_key = self._local_context()
        initial = _view([
            _message("new-bottom", MessageDirection.INBOUND, "底部新消息"),
        ], tail=True)
        view_a = _view([
            _message("bounce-a", MessageDirection.INBOUND, "回弹视口甲"),
            _card("回弹卡片甲"),
        ])
        view_b = _view([
            _message("bounce-b", MessageDirection.OUTBOUND, "回弹视口乙"),
            _card("回弹卡片乙"),
        ])
        restored = _view(list(initial.messages), tail=True)
        actions = _SyncActions(
            up_views=[view_a, view_b] * 6,
            down_views=[restored],
            fresh=restored,
        )

        result = sync_conversation_history(
            _SyncContext(connection=ctx.connection, remaining=float("inf")),
            actions, ref, initial, conversation_key=conversation_key,
        )

        self.assertFalse(result["anchor_found"])
        self.assertFalse(result["reached_top"])
        self.assertFalse(result["complete"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["reason"], "history_scroll_no_progress")
        self.assertEqual(len(actions.up_call_kwargs), 3)
        self.assertEqual(len(actions.down_call_kwargs), 1)
        self.assertEqual(actions.read_calls, 1)
        returned_ids = [
            message.message_id for message in result["messages"]
            if message.message_id is not None
        ]
        self.assertEqual(len(returned_ids), len(set(returned_ids)))
        decision_id, observation_key, fresh = records.save_unread_observation(
            ctx, {"ref": {}}, observation_key="boss:observation:history-bounce",
        )
        self.assertTrue(fresh)
        with patch.object(
            RunContext, "now_local", return_value="2026-12-30T11:00:00+08:00",
        ):
            prepared = unread_capture.prepare_capture({
                "ctx": ctx,
                "ref": ref,
                "conversation_key": conversation_key,
                "observation_key": observation_key,
                "capture_key": unread_capture._capture_key(observation_key),
                "decision_id": decision_id,
                "view": initial,
                "history": result,
            })
        self.assertFalse(prepared["capture"]["history_complete"])
        self.assertFalse(any(
            entry.get("history_suffix") for entry in prepared["entries"]
        ))

    def test_infinite_budget_restore_ab_bounce_raises_unconfirmed(self):
        """无限预算下回底在 A/B 两视口间回弹会有限停止并抛 history_restore_unconfirmed。"""

        ctx, ref, conversation_key = self._local_context()
        _seed_local(ctx, conversation_key, [
            ("inbound", "旧锚点", "2026-12-29T09:00:00+08:00"),
        ])
        initial = _view([
            _message("new-bottom", MessageDirection.INBOUND, "底部新消息"),
        ], tail=True)
        upper = _view([
            _message("anchor", MessageDirection.INBOUND, "旧锚点"),
            _message("new-above", MessageDirection.INBOUND, "上方新消息"),
        ])
        restore_a = _view([
            _message("restore-a", MessageDirection.INBOUND, "回底视口甲"),
        ])
        restore_b = _view([
            _message("restore-b", MessageDirection.OUTBOUND, "回底视口乙"),
        ])
        actions = _SyncActions(
            up_views=[upper],
            down_views=[restore_a, restore_b] * 6,
        )

        with self.assertRaises(records.RecordError) as caught:
            sync_conversation_history(
                _SyncContext(connection=ctx.connection, remaining=float("inf")),
                actions, ref, initial, conversation_key=conversation_key,
            )

        self.assertEqual(caught.exception.reason, "history_restore_unconfirmed")
        self.assertEqual(len(actions.up_call_kwargs), 1)
        self.assertEqual(len(actions.down_call_kwargs), 3)
        self.assertEqual(actions.read_calls, 0)

    def test_legacy_history_helpers_and_fixed_constants_removed(self):
        """旧固定次数/短视口/回位常量与旧拼接辅助已删除。"""

        self.assertFalse(hasattr(unread_capture, "collect_conversation_history"))
        self.assertFalse(hasattr(unread_capture, "_history_messages"))
        self.assertIn("sync_conversation_history", unread_capture.__all__)
        for name in (
            "HISTORY_RESERVE_SECONDS",
            "HISTORY_SHORT_VIEWPORT_LIMIT",
            "HISTORY_SCROLL_LIMIT",
            "HISTORY_SCROLL_BUDGET_SECONDS",
            "HISTORY_RESTORE_SCROLL_SLACK",
        ):
            self.assertFalse(hasattr(unread_capture, name), name)


class PendingScanBoundTests(unittest.TestCase):
    """待办恢复列表定位在无限预算与持续变化视口下必须有界退出。"""

    def test_pending_scan_stops_after_direction_scroll_limit(self):
        """两侧扫描各自达到上限仍无目标时按既有 target_unavailable 暂停不无限滚动。"""

        ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
        ctx = RunContext(connection=None, operation_id="op-pending-bound", max_seconds=None)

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
