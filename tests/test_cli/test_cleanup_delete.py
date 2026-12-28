"""消息清理正式删除批次与命令单元测试。"""

import argparse
import json
import tempfile
import unittest
from datetime import datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from actions.boss import PageKind, PageState
from actions.boss.messages import (
    ConversationKind, ConversationRef, ConversationSummary, parse_conversation_list,
)
from cli.commands.workflow import workflow_command
from cli.main import main
from config.settings import Settings
from database.models import OperationRecord, WorkflowDecision
from database.queries import insert_decision, insert_model, insert_operation, open_db, transaction
from workflows.boss.message_cleanup import SHANGHAI, run_message_cleanup_delete
from tests.test_cli._cleanup_helpers import (
    _FakeCleanupActions, _list, _conversation_list_xml, _deleted_result,
    _deleted_result_with_after, _old_summary, _result_with_evidence, _status_result,
)


class TestMessageCleanupDeleteWorkflow(unittest.TestCase):
    """有删除副作用的清理批次：清筛选、归位最旧端、单遍删除、先审计后删除与停止。"""

    NOW = datetime(2026, 12, 8, 12, 0, tzinfo=SHANGHAI)


    def _ctx(self, operation_id="op-cleanup-delete"):
        """建立内存业务库与 operation 记录，返回 RunContext。"""

        from database.models import OperationRecord
        from database.queries import transaction
        from workflows.context import RunContext

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id="message_cleanup", started_at=self.NOW.isoformat(),
            ))
        return RunContext(connection=connection, operation_id=operation_id, max_seconds=120)

    def _cleanup_rows(self, ctx):
        """读取本次运行写入的清理决定行。"""

        return ctx.connection.execute(
            """SELECT subject_key, action_result, action_taken
               FROM workflow_decisions WHERE workflow_id = 'message_cleanup'
               ORDER BY id"""
        ).fetchall()

    def test_deletes_expired_regardless_of_unread_after_seeking_oldest(self):
        """无筛选时零过滤点击：批量上滑归位最旧端，未读超期 HR 照删，单遍向新删除。"""

        old_unread = _old_summary("c-old-unread", unread=True)
        old_read = _old_summary("c-old-read", unread=False)
        mid = _old_summary("c-mid", unread=None)
        recent = _old_summary("c-recent", timestamp="2026/12/08")
        recent2 = _old_summary("c-recent-2", timestamp="2026/12/08")
        oldest_items = [old_unread, old_read, recent]
        actions = _FakeCleanupActions(
            reads=[
                _list([recent], active=False, source="unfiltered", top=False, bottom=False),
                _list(oldest_items, active=False, source="unfiltered", top=False, bottom=True),
                _list([old_read, recent], active=False, source="unfiltered", top=False, bottom=True),
                _list([recent2], active=False, source="unfiltered", top=True, bottom=False),
            ],
            scrolls=[
                _list([recent], active=False, source="unfiltered", top=False, bottom=False),
                _list(oldest_items, active=False, source="unfiltered", top=False, bottom=True),
                _list([mid, recent2], active=False, source="unfiltered", top=True, bottom=False, overlap=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["scan_complete"])
        self.assertEqual(result["scan_reason"], "complete")
        self.assertEqual(result["deleted"], 3)
        self.assertEqual(result["eligible_conversations"], 3)
        self.assertEqual(result["pending_unread"], 0)
        self.assertEqual(result["unread_unknown"], 0)
        self.assertEqual(result["skipped_recent"], 2)
        self.assertFalse(result["filter_applied"])
        self.assertEqual(actions.filter_calls, [])
        self.assertEqual(actions.restore_calls, [])
        self.assertNotIn("set_conversation_filter", actions.call_order)
        self.assertNotIn("restore_conversation_filter", actions.call_order)
        self.assertEqual(actions.scroll_calls, ["down", "down", "up"])
        self.assertEqual(actions.swipe_counts, [4, 4, 1])
        self.assertEqual(actions.swipe_fractions, [None, None, 0.25])
        self.assertEqual(
            [ref.contact for ref in actions.delete_calls],
            ["c-old-unread", "c-old-read", "c-mid"],
        )
        rows = self._cleanup_rows(ctx)
        self.assertEqual([row["action_result"] for row in rows], ["performed"] * 3)
        self.assertEqual([row["action_taken"] for row in rows], [1, 1, 1])
        self.assertFalse(result["filter_restore_failed"])

    def test_deletion_shift_continues_same_viewport(self):
        """删除一条后列表位移：重读当前视口并删除下一条，不重扫全列表。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 2)
        self.assertEqual([ref.contact for ref in actions.delete_calls], ["c-1", "c-2"])
        self.assertEqual(actions.scroll_calls, [])
        self.assertEqual(actions.swipe_counts, [])
        rows = self._cleanup_rows(ctx)
        self.assertEqual([row["action_result"] for row in rows], ["performed", "performed"])

    def test_continues_next_screen_after_scroll(self):
        """本屏没有候选才向较新方向滚一屏，在新屏定位并删除超期会话。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        expired = _old_summary("c-old")
        first_screen = _list(
            [recent], active=False, source="unfiltered", top=False, bottom=True,
        )
        second_screen = _list(
            [expired], active=False, source="unfiltered", top=True, bottom=False,
            overlap=True,
        )
        actions = _FakeCleanupActions(
            reads=[
                first_screen,
                _list([], active=False, source="unfiltered", top=True, bottom=False),
            ],
            scrolls=[second_screen],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(actions.scroll_calls, ["up"])
        self.assertEqual(actions.swipe_counts, [1])
        self.assertEqual(actions.swipe_fractions, [0.25])
        self.assertEqual(actions.delete_calls[0].contact, "c-old")

    def test_no_candidate_reaches_newest_top_and_completes(self):
        """全部视口都没有候选时逐屏滚到显式顶部标记并报告 completed、deleted=0。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        first_screen = _list(
            [recent], active=False, source="unfiltered", top=False, bottom=True,
        )
        last_screen = _list(
            [recent], active=False, source="unfiltered", top=True, bottom=False,
            overlap=True,
        )
        actions = _FakeCleanupActions(
            reads=[first_screen],
            scrolls=[last_screen],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["scan_reason"], "complete")
        self.assertEqual(actions.scroll_calls, ["up"])
        self.assertEqual(actions.swipe_fractions, [0.25])

    def test_up_no_progress_without_top_marker_reports_top_not_verified(self):
        """向较新方向（up）滚不动又无显式顶部标记时报 top_not_verified，已删计数保留。"""

        expired = _old_summary("c-old")
        screen = _list(
            [expired], active=False, source="unfiltered", top=False, bottom=True,
        )
        actions = _FakeCleanupActions(
            reads=[screen, screen],
            scrolls=[
                _list([], active=False, source="unfiltered", top=False, bottom=False, changed=False),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertNotIn("down", actions.scroll_calls)
        self.assertEqual(actions.scroll_calls, ["up"])
        self.assertEqual(actions.swipe_fractions, [0.25])
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reason"], "top_not_verified")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(len(self._cleanup_rows(ctx)), 1)

    def test_active_existing_filter_is_cleared_once_and_read_filter_never_applied(self):
        """运行前已有筛选时只清除一次并核验未筛选，READ 筛选调用次数为 0。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[
                _list([recent], active=True, source="existing_filter", top=False, bottom=False),
                _list([], active=False, source="unfiltered", top=True, bottom=True),
            ],
            scrolls=[
                _list([expired], active=False, source="unfiltered", top=True, bottom=True),
            ],
            restore_page=_list(
                [recent], active=False, source="unfiltered", top=False, bottom=False,
            ),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(actions.restore_calls, [False])
        self.assertEqual(actions.filter_calls, [])
        self.assertFalse(result["filter_applied"])
        self.assertEqual([ref.contact for ref in actions.delete_calls], ["c-old"])
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(actions.scroll_calls, ["down"])
        self.assertEqual(actions.swipe_counts, [4])

    def test_single_screen_with_top_and_bottom_markers_completes_without_seek(self):
        """单屏同时带顶部与底部标记时零归位滚动即可声明完整扫描（当前可见范围）。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        actions = _FakeCleanupActions(
            reads=[_list([recent], active=False, source="unfiltered", top=True, bottom=True)],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(actions.scroll_calls, [])
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["scan_complete"])
        self.assertEqual(result["scan_reason"], "complete")

    def test_filter_reactivated_on_down_scroll_stops_batch(self):
        """向较新滚动后筛选被重新激活时立即停止，不删除也不宣称完整扫描。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        actions = _FakeCleanupActions(
            reads=[
                _list([recent], active=False, source="unfiltered", top=False, bottom=True),
            ],
            scrolls=[
                _list([recent], active=True, source="existing_filter", top=False, bottom=False, overlap=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_active")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(actions.delete_calls, [])

    def test_unverified_oldest_boundary_when_seek_makes_no_progress(self):
        """批量上滑后视口不变又无底部标记时零删除，报 oldest_boundary_unverified。"""

        actions = _FakeCleanupActions(
            reads=[_list([], active=False, source="unfiltered", top=False, bottom=False)],
            scrolls=[
                _list([], active=False, source="unfiltered", top=False, bottom=False, changed=False),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["reason"], "oldest_boundary_unverified")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(actions.scroll_calls, ["down"])
        self.assertEqual(actions.swipe_counts, [4])
        self.assertEqual(self._cleanup_rows(ctx), [])

    def test_short_list_without_filter_control_is_unfiltered_and_deletes(self):
        """短列表缺筛选控件判未筛选：不点筛选/恢复，正常归位并删除超期会话。"""

        xml = _conversation_list_xml("c-short").replace(
            '<node resource-id="tv_filter" text="筛选" clickable="true" '
            'bounds="[859,383][1025,457]"/>',
            "",
            1,
        )
        listing = parse_conversation_list(
            PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin",
                      activity=".MainActivity"),
            xml,
        )
        self.assertIs(listing.filter_active, False)
        self.assertEqual(listing.filter_source, "unfiltered")
        self.assertIn("filter_control_absent", listing.status_evidence)
        actions = _FakeCleanupActions(reads=[listing])
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["scan_complete"])
        self.assertEqual(result["deleted"], 1)
        self.assertFalse(result["filter_applied"])
        self.assertEqual(actions.filter_calls, [])
        self.assertEqual(actions.restore_calls, [])
        self.assertEqual(len(actions.delete_calls), 1)

    def test_unknown_initial_filter_stops_without_any_filter_click(self):
        """运行前筛选状态未知时停止，过滤控件零点击、零预留删除。"""

        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[_list([expired], active=None, source="filter_state_unknown")],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_unknown")
        self.assertFalse(result["filter_applied"])
        self.assertEqual(actions.filter_calls, [])
        self.assertEqual(actions.restore_calls, [])
        self.assertEqual(actions.scroll_calls, [])
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(self._cleanup_rows(ctx), [])

    def test_filter_clear_unconfirmed_stops_without_delete(self):
        """清除筛选后仍无法核验未筛选时停止，零删除。"""

        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[_list([expired], active=True, source="existing_filter")],
            restore_ok=False,
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_clear_failed")
        self.assertTrue(result["filter_restore_failed"])
        self.assertEqual(actions.restore_calls, [False])
        self.assertEqual(actions.filter_calls, [])
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(self._cleanup_rows(ctx), [])

    def test_filter_clear_exception_stops_without_delete(self):
        """清除筛选动作本身失败时停止整批，不删除也不继续滚动。"""

        from actions.boss.types import BossActionError

        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[_list([expired], active=True, source="existing_filter")],
            restore_error=BossActionError(
                reason="filter_restore_unconfirmed", page=None,
                trace_id="synthetic-trace", operation_id="op-synthetic",
            ),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_restore_unconfirmed")
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(actions.scroll_calls, [])
        self.assertEqual(self._cleanup_rows(ctx), [])

    def test_seek_budget_exhaustion_stops_without_deleting(self):
        """归位阶段预算耗尽（B3 timeout）时零删除并报告 budget_exhausted。"""

        from actions.boss.types import BossActionError

        clock = {"t": 0.0}

        def advance_past_deadline(direction):
            """模拟归位滚动耗尽总预算后才返回 timeout。"""

            clock["t"] = 100.0

        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[_list([expired], active=False, source="unfiltered", top=False, bottom=False)],
            scrolls=[_list([expired], active=False, source="unfiltered", top=False, bottom=False)],
            on_scroll=advance_past_deadline,
            scroll_error=BossActionError(
                reason="timeout", page=None,
                trace_id="synthetic-trace", operation_id="op-synthetic",
            ),
        )
        ctx = self._ctx()

        with patch(
            "workflows.boss.message_cleanup.time.monotonic",
            side_effect=lambda: clock["t"],
        ):
            result = run_message_cleanup_delete(
                ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
                timeout_s=60, now=self.NOW,
            )

        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["reason"], "budget_exhausted")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(actions.swipe_counts, [4])
        self.assertEqual(self._cleanup_rows(ctx), [])

    def test_not_performed_stops_batch_after_recording(self):
        """删除返回 not_performed 时记录并停止整批，不删除下一条。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered", top=True, bottom=True)],
            delete_results=[_status_result("not_performed", "target_unavailable")],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["reason"], "target_unavailable")
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["not_performed"], 1)
        self.assertEqual(len(actions.delete_calls), 1)
        rows = self._cleanup_rows(ctx)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_result"], "not_performed")

    def test_unknown_stops_batch_and_does_not_delete_second(self):
        """删除返回 unknown 时记录 unknown 并立即停止，不重试也不删第二条。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered", top=True, bottom=True)],
            delete_results=[_status_result("unknown", "target_still_present")],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["unknown"], 1)
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(len(actions.delete_calls), 1)
        rows = self._cleanup_rows(ctx)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_result"], "unknown")
        self.assertEqual(rows[0]["action_taken"], 1)

    def test_budget_exhaustion_keeps_deleted_count(self):
        """预算在删除后耗尽时停止并保留已删除计数，不继续派发第二条。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        clock = {"t": 0.0}
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered", top=True, bottom=True)],
            clock=clock,
        )
        ctx = self._ctx()

        with patch(
            "workflows.boss.message_cleanup.time.monotonic",
            side_effect=lambda: clock["t"],
        ):
            result = run_message_cleanup_delete(
                ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
                timeout_s=60, now=self.NOW,
            )

        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reason"], "budget_exhausted")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(len(actions.delete_calls), 1)
        self.assertEqual(len(self._cleanup_rows(ctx)), 1)

    def test_filter_unknown_after_delete_stops_and_preserves_deleted(self):
        """删除后重读发现筛选状态未知时停止整批，已删计数保留、不再派发下一条。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
                _list(items, active=None, source="filter_state_unknown", top=True, bottom=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_unknown")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(len(actions.delete_calls), 1)
        self.assertEqual(len(self._cleanup_rows(ctx)), 1)

    def test_viewport_gap_on_down_scroll_stops_without_deleting_next_screen(self):
        """向较新滚动后相邻视口无重叠时停止，不跳屏删除下一屏候选。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[
                _list([recent], active=False, source="unfiltered", top=False, bottom=True),
            ],
            scrolls=[
                _list([expired], active=False, source="unfiltered", top=False, bottom=False, overlap=False),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["reason"], "viewport_gap")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(actions.swipe_fractions, [0.25])

    def test_audit_failure_before_delete_stops_without_authority(self):
        """审计预留失败时不派发删除并停止整批。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered", top=True, bottom=True)],
        )
        ctx = self._ctx()

        with patch(
            "workflows.records.reserve_message_cleanup",
            side_effect=RuntimeError("audit unavailable"),
        ):
            result = run_message_cleanup_delete(
                ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
                timeout_s=60, now=self.NOW,
            )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "audit_failed")
        self.assertEqual(result["audit_failed"], 1)
        self.assertEqual(actions.delete_calls, [])

    def test_ineligible_rows_are_kept_and_only_eligible_unread_expired_deleted(self):
        """近期/未知时间/系统/身份不完整/歧义仍不删；仅超期未读 HR 被删。"""

        expired_unread = _old_summary("c-old-unread", unread=True)
        recent = _old_summary("c-recent", timestamp="2026/12/08")
        unknown_time = _old_summary("c-unknown-time", timestamp="10:20")
        system = _old_summary("c-system", kind=ConversationKind.SYSTEM)
        incomplete = ConversationSummary(
            ref=ConversationRef(contact="Synthetic Contact"),
            timestamp_text="2026/11/01", timestamp="2026/11/01",
            unread=False, kind=ConversationKind.HR,
        )
        duplicate_a = _old_summary("c-dup")
        duplicate_b = _old_summary("c-dup")
        items = [expired_unread, recent, unknown_time, system, incomplete, duplicate_a, duplicate_b]
        screen = _list(items, active=False, source="unfiltered", top=True, bottom=True)
        actions = _FakeCleanupActions(reads=[screen, screen])
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual([ref.contact for ref in actions.delete_calls], ["c-old-unread"])
        self.assertEqual(result["pending_unread"], 0)
        self.assertEqual(result["unread_unknown"], 0)
        self.assertEqual(result["skipped_recent"], 1)
        self.assertEqual(result["skipped_timestamp_unknown"], 1)
        self.assertEqual(result["skipped_unsupported_kind"], 1)
        self.assertEqual(result["skipped_identity_incomplete"], 1)
        self.assertEqual(result["skipped_identity_ambiguous"], 1)
        self.assertEqual(result["eligible_conversations"], 1)

    def test_output_is_sanitized(self):
        """正常工作流结果不含联系人、公司、职位、预览或本机路径。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
                _list([], active=False, source="unfiltered", top=True, bottom=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )
        serialized = json.dumps(result, ensure_ascii=False)
        for forbidden in ("Synthetic Contact", "Synthetic Company", "Synthetic Job",
                          "Synthetic preview", "data/", "data\\"):
            self.assertNotIn(forbidden, serialized)

    def test_evidence_written_to_ignored_dir_with_relative_ref(self):
        """带证据的删除把 before/menu/confirm/after 写入证据目录并给出相对引用。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
                _list([], active=False, source="unfiltered", top=True, bottom=True),
            ],
            delete_results=[_result_with_evidence(expired)],
        )
        ctx = self._ctx()

        with tempfile.TemporaryDirectory() as directory:
            result = run_message_cleanup_delete(
                ctx, actions, cleanup_days=7, operation_id="op-cleanup-abcd1234",
                timeout_s=60, evidence_root=directory, now=self.NOW,
            )
            evidence_ref = result["evidence_ref"]
            self.assertIsNotNone(evidence_ref)
            target_dir = Path(directory) / evidence_ref
            self.assertTrue((target_dir / "before-ui.xml").is_file())
            self.assertTrue((target_dir / "after-screen.png").is_file())
            self.assertTrue((Path(directory) / evidence_ref.split("/")[0]
                             / "manifest.json").is_file())

        self.assertEqual(result["deleted"], 1)
        # 相对引用不含绝对路径前缀。
        self.assertNotIn(directory, json.dumps(result, ensure_ascii=False))


    def test_candidate_deletion_persists_audit(self):
        """超期候选只删除一次并落库审计，保持未筛选且不恢复筛选。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered", top=False, bottom=False),
                _list([], active=False, source="unfiltered", top=True, bottom=True),
            ],
            scrolls=[
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual([ref.contact for ref in actions.delete_calls], ["c-old"])
        self.assertEqual(actions.filter_calls, [])
        self.assertEqual(actions.restore_calls, [])
        rows = self._cleanup_rows(ctx)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_result"], "performed")
        self.assertTrue(rows[0]["action_taken"])


    def test_unknown_stop_persists_delete_audit(self):
        """删除返回 unknown 时停止整批，保留未决审计且不重放。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered", top=True, bottom=True)],
            delete_results=[_status_result("unknown", "target_still_present")],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["unknown"], 1)
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["reason"], "target_still_present")
        self.assertEqual([ref.contact for ref in actions.delete_calls], ["c-old"])
        rows = self._cleanup_rows(ctx)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_result"], "unknown")
        self.assertTrue(rows[0]["action_taken"])


    def test_delete_reuses_after_snapshot_and_continues_without_rereading(self):
        """删除成功后用动作返回的 after 证据重建视口，不再重读列表并继续下一条。"""

        first = _old_summary("c-old-a")
        second = _old_summary("c-old-b")
        actions = _FakeCleanupActions(
            reads=[
                _list(
                    [first, second], active=False, source="unfiltered",
                    top=True, bottom=True,
                ),
            ],
            delete_results=[
                _deleted_result_with_after(first, _conversation_list_xml("c-old-b")),
                _deleted_result_with_after(second, _conversation_list_xml()),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(
            [ref.contact for ref in actions.delete_calls],
            ["c-old-a", "c-old-b"],
        )
        # 两次删除后的视口都来自 after 证据：整页读取只发生在批次开始那一次。
        self.assertEqual(actions.call_order.count("read_conversation_list"), 1)
        self.assertNotIn(
            "read_conversation_list",
            actions.call_order[actions.call_order.index("delete_conversation"):],
        )
        # 每条删除都传入刚消费的当前视口，并带有可复用 XML。
        self.assertEqual(len(actions.delete_before), 2)
        for view in actions.delete_before:
            self.assertIsNotNone(view)
            self.assertTrue(view.ui_xml)

    def test_delete_falls_back_to_read_when_after_evidence_unusable(self):
        """after 缺失或页面不是消息列表时仍回退 read_conversation_list，结果不变。"""

        from actions.boss.types import (
            DeleteConversationResult,
            PageKind,
            PageState,
            RecoveryEvidence,
        )

        expired = _old_summary("c-old")
        chat_page = PageState(
            kind=PageKind.CHAT, package="com.hpbr.bosszhipin", activity=".ChatRoomActivity",
        )
        wrong_page = DeleteConversationResult(
            status="deleted", reason=None, target_key="0123456789abcdef",
            page_before=chat_page, page_after=chat_page, before=None, menu=None,
            confirmation=None,
            after=RecoveryEvidence(
                page=chat_page, ui_xml=_conversation_list_xml(), screenshot=None,
                candidates=(),
            ),
            confirm_clicks=1, effect_may_have_occurred=False,
        )
        cases = (
            ("missing", _deleted_result(expired)),
            ("wrong_page", wrong_page),
        )
        for name, delete_result in cases:
            with self.subTest(name=name):
                actions = _FakeCleanupActions(
                    reads=[
                        _list([expired], active=False, source="unfiltered",
                              top=True, bottom=True),
                        _list([], active=False, source="unfiltered",
                              top=True, bottom=True),
                    ],
                    delete_results=[delete_result],
                )
                ctx = self._ctx()

                result = run_message_cleanup_delete(
                    ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
                    timeout_s=60, now=self.NOW,
                )

                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["deleted"], 1)
                self.assertIn("read_conversation_list", actions.call_order)


class TestMessageCleanupDeleteCommand(unittest.TestCase):
    """正式删除 CLI 的参数互斥、退出码与路由。"""

    def _args(self, **overrides):
        """构造含 --delete 的清理参数命名空间。"""

        values = {
            "workflow_id": "cleanup",
            "serial": "synthetic",
            "action": None,
            "db": None,
            "max_conversations": None,
            "manual": False,
            "authorize_replies": False,
            "authorize_resume": False,
            "authorize_wechat": False,
            "authorize_phone": False,
            "evidence_dir": None,
            "format": "json",
            "expect_conversation": None,
            "max_seconds": 60,
            "dry_run": False,
            "delete": True,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_finalize_records_decision_and_action_counts(self):
        """清理终态写回决定数与已执行动作数，不再保持 0/0。"""

        from cli.commands import cleanup as cleanup_command

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_operation(connection, OperationRecord(
                operation_id="op-clean", platform="boss", workflow_id="message_cleanup",
                started_at="2026-12-11T10:00:00+08:00",
            ))
            for index, taken in enumerate((True, True, False)):
                insert_decision(connection, WorkflowDecision(
                    operation_id="op-clean",
                    workflow_id="message_cleanup",
                    decision_type="message_cleanup",
                    subject_type="conversation",
                    subject_key=f"subject-{index}",
                    action_taken=taken,
                    action_result="performed" if taken else "not_performed",
                ))

        cleanup_command._finalize(connection, "op-clean", {"status": "completed", "reason": None})

        row = connection.execute(
            "SELECT action_count, decisions_count, final_status FROM operation_records"
            " WHERE operation_id = 'op-clean'"
        ).fetchone()
        self.assertEqual((row[0], row[1], row[2]), (2, 3, "completed"))

    def test_dry_run_and_delete_conflict_exits_two(self):
        """同时给出 --dry-run 与 --delete 时在设备前返回参数错误退出码 2。"""

        with patch("cli.commands.cleanup.AndroidAdbDevice") as device_factory:
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                result = workflow_command(self._args(dry_run=True, delete=True))

        self.assertEqual(result, 2)
        self.assertEqual(json.loads(stdout.getvalue())["reason"], "dry_run_delete_conflict")
        device_factory.assert_not_called()

    def test_delete_runs_delete_workflow_and_maps_exit(self):
        """--delete 走进正式删除工作流；completed 映射退出码 0。"""

        payload = {
            "workflow": "message_cleanup", "operation_id": "message-cleanup-x",
            "status": "completed", "reason": None, "dry_run": False,
            "cleanup_days": 7, "deleted": 1, "evidence_ref": None,
        }
        with patch("cli.commands.cleanup._run_delete", return_value=payload) as runner:
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                result = workflow_command(self._args(settings=Settings()))

        self.assertEqual(result, 0)
        runner.assert_called_once()
        self.assertEqual(json.loads(stdout.getvalue())["deleted"], 1)

    def test_delete_stopped_maps_exit_one(self):
        """删除批次非 completed（如 stopped/unknown）映射退出码 1。"""

        payload = {"workflow": "message_cleanup", "status": "stopped",
                   "reason": "target_still_present", "dry_run": False, "deleted": 0}
        with patch("cli.commands.cleanup._run_delete", return_value=payload):
            with patch("sys.stdout", new_callable=StringIO):
                result = workflow_command(self._args(settings=Settings()))

        self.assertEqual(result, 1)

    def test_delete_unsupported_for_other_workflows(self):
        """--delete 只属于 cleanup，其他工作流不得静默接受。"""

        with patch("cli.main.load_settings") as load_settings:
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                result = main([
                    "workflow", "new-jobs", "--serial", "synthetic", "--delete",
                ])

        self.assertEqual(result, 2)
        self.assertEqual(json.loads(stdout.getvalue())["reason"], "delete_unsupported")
        load_settings.assert_not_called()
