"""验证未读筛选下的列表覆盖与边界判定。"""

import unittest
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from actions.boss import ListPage, PageKind, PageState
from actions.boss.messages import ConversationKind, ConversationRef, ConversationSummary
from workflows.boss import unread_graph
from workflows.boss.unread import nodes_entry as unread_nodes_entry
from tests.test_workflows.workflow_test_helpers import (
    _visual_runtime,
)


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
