"""未读/已读筛选现状合同测试：筛选解析、内容矛盾、路由、动作与应用/恢复边界。"""

import time
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from actions.boss import BossActionError, ListPage, PageKind, PageState
from actions.boss.messages import (
    ConversationFilterMode,
    ConversationKind,
    ConversationRef,
    ConversationSummary,
    _filter_active,
    _filter_content_contradicts,
    _list_page,
    set_conversation_filter,
)
from tests.test_workflows.workflow_test_helpers import (
    _no_device_actions,
    _visual_runtime,
)
from workflows.boss import unread_graph
from workflows.boss.unread import nodes_entry as unread_nodes_entry


_NO_FILTER = object()


def _filter_xml(
    label=_NO_FILTER, *, visible: str | None = None, duplicate: bool = False,
    recycler: bool = True, ll_filter: bool = False,
) -> str:
    """构造可达的筛选控件与列表容器合成 XML。"""

    controls = ""
    if label is not _NO_FILTER:
        attrs = f' text="{label}"'
        if visible is not None:
            attrs += f' visible-to-user="{visible}"'
        count = 2 if duplicate else 1
        controls = "".join(f'<node resource-id="tv_filter"{attrs} />' for _ in range(count))
    if ll_filter:
        controls += '<node resource-id="ll_filter_container" />'
    body = controls
    if recycler:
        body += (
            '<node class="androidx.recyclerview.widget.RecyclerView" '
            'resource-id="recyclerView" bounds="[0,0][1080,2000]"></node>'
        )
    return f'<hierarchy bounds="[0,0][1080,2000]">{body}</hierarchy>'


def _short_list_xml(
    rows: tuple[tuple[str, bool], ...] = (("毛女士", True), ("陈刚", False)),
    *, include_footer: bool = True, include_top: bool = False,
    search_box: bool = False, search_visible: bool = True,
) -> str:
    """构造无筛选控件/容器、可按需带顶部/底部边界标记的短消息列表合成 XML。"""

    rendered = []
    for index, (contact, unread) in enumerate(rows):
        top = 489 + index * 211
        unread_attr = f' unread="{"true" if unread else "false"}"'
        rendered.append(
            '<node class="android.view.ViewGroup" resource-id="conversation_row" '
            f'clickable="true" kind="hr"{unread_attr} bounds="[0,{top}][1080,{top + 211}]" '
            f'conversation-id="short-{index}">'
            f'<node resource-id="tv_name" text="{contact}" '
            f'bounds="[228,{top + 20}][600,{top + 70}]"/>'
            f'<node resource-id="tv_msg" text="合成预览{index}" '
            f'bounds="[228,{top + 110}][888,{top + 170}]"/>'
            f'<node resource-id="tv_time_v2" text="19:55" '
            f'bounds="[888,{top + 20}][1025,{top + 60}]"/>'
            '</node>'
        )
    footer = (
        '<node resource-id="tv_foot" text="以上是30天内的联系人" '
        'bounds="[0,2000][1080,2080]"/>'
        if include_footer else ""
    )
    top = (
        '<node resource-id="tv_top" text="顶部" '
        'bounds="[0,489][1080,540]"/>'
        if include_top else ""
    )
    search = (
        '<node class="android.widget.EditText" resource-id="com.hpbr.bosszhipin:id/et_input" '
        'text="搜索联系人、公司、聊天记录" bounds="[132,265][1025,351]"'
        + ('' if search_visible else ' visible-to-user="false"') + '/>'
        if search_box else ""
    )
    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        + search +
        '<node resource-id="tab_container"><node resource-id="tab_全部" text="全部"/></node>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,489][1080,2218]">'
        + "".join(rendered) + '</node>' + top + footer + '</hierarchy>'
    )


def _summary(
    contact: str, unread: bool | None, *, company: str = "合成公司",
    kind: ConversationKind = ConversationKind.HR, row_evidence: tuple[str, ...] = (),
) -> ConversationSummary:
    """构造带稳定身份的合成列表行。"""

    return ConversationSummary(
        ref=ConversationRef(
            contact=contact, company=company,
            message_id=f"preview-{contact}",
        ),
        kind=kind,
        unread=unread,
        row_evidence=row_evidence or ("visible_bounds",),
    )


def _listing(items=(), *, filter_active: bool | None = False,
             filter_mode: str | None = None, bottom_reached: bool | None = False,
             top_reached: bool | None = True, viewport_id: str | None = "viewport-1",
             status_evidence: tuple[str, ...] = ()) -> ListPage:
    """构造最小合成列表视口。"""

    return ListPage(
        items=tuple(items),
        filter_active=filter_active,
        filter_mode=filter_mode,
        bottom_reached=bottom_reached,
        top_reached=top_reached,
        viewport_id=viewport_id,
        status_evidence=status_evidence,
        page=PageState(PageKind.MESSAGES),
        ui_xml="<synthetic/>",
    )


class FilterBoundaryContractTests(unittest.TestCase):
    """表驱动断言筛选解析、内容矛盾、路由与动作边界的当前实现。"""

    def test_filter_control_and_list_filter_state_table(self) -> None:
        """筛选控件文本唯一决定 active；缺控件按未筛选，控件选中态不明仍保守 unknown。"""

        active_cases = (
            ("unfiltered_label", _filter_xml("筛选"), False),
            ("filtered_label", _filter_xml("取消筛选"), True),
            ("unknown_label", _filter_xml("其它"), None),
            ("empty_label", _filter_xml(""), None),
            ("missing_control", _filter_xml(), None),
            ("hidden_control", _filter_xml("筛选", visible="false"), None),
            ("duplicate_visible_control", _filter_xml("筛选", duplicate=True), None),
        )
        for name, xml, expected in active_cases:
            with self.subTest(case=name):
                self.assertEqual(_filter_active(ET.fromstring(xml)), expected)

        page = PageState(PageKind.MESSAGES)
        list_cases = (
            ("unfiltered", _filter_xml("筛选"), None,
             "unfiltered", "all", False, False),
            ("existing_filter", _filter_xml("取消筛选"), None,
             "existing_filter", None, True, False),
            ("filter_state_unknown", _filter_xml("其它"), None,
             "filter_state_unknown", None, None, False),
            ("hidden_control_absent", _filter_xml("筛选", visible="false"), None,
             "unfiltered", "all", False, True),
            ("no_control_absent", _filter_xml(), None,
             "unfiltered", "all", False, True),
            ("absent_overrides_stale_source", _filter_xml(), "unread",
             "unfiltered", "all", False, True),
            ("no_recycler_not_absent", _filter_xml(recycler=False), None,
             "filter_state_unknown", None, None, False),
            ("ll_filter_container_not_absent", _filter_xml(ll_filter=True), None,
             "filter_state_unknown", None, None, False),
            ("explicit_unread", _filter_xml("筛选"), "unread",
             "unread", "unread", False, False),
            ("explicit_read", _filter_xml("取消筛选"), "read",
             "read", "read", True, False),
            ("explicit_all_beats_active", _filter_xml("取消筛选"), "all",
             "all", "all", True, False),
            ("unknown_explicit_source_with_unfiltered", _filter_xml("筛选"), "custom",
             "custom", "all", False, False),
        )
        for name, xml, source, exp_source, exp_mode, exp_active, absent in list_cases:
            with self.subTest(case=name):
                listing = _list_page(page, xml, filter_source=source)
                self.assertEqual(listing.filter_source, exp_source)
                self.assertEqual(listing.filter_mode, exp_mode)
                self.assertEqual(listing.filter_active, exp_active)
                self.assertEqual(
                    "filter_control_absent" in listing.status_evidence, absent,
                )

        non_messages = _list_page(PageState(PageKind.CHAT), _filter_xml())
        self.assertIsNone(non_messages.filter_active)
        self.assertEqual(non_messages.filter_source, "filter_state_unknown")
        self.assertNotIn("filter_control_absent", non_messages.status_evidence)

    def test_filter_content_contradiction_table(self) -> None:
        """未读/已读筛选下明确反向行和旧未筛选视口同身份行判矛盾；其它模式/过滤前态不判。"""

        read_row = _summary("合成已读", False)
        unread_row = _summary("合成未读", True, company="另一公司")
        unknown_row = _summary("合成未知", None)
        same_unread_for_read = _summary("合成未知", True)
        system_row = _summary("合成系统", False, kind=ConversationKind.SYSTEM)
        same_unread = _summary("合成已读", True)
        other_unread = _summary("另一已读", True)

        cases = (
            ("unread_mode_read_row", ConversationFilterMode.UNREAD,
             _listing((read_row,)), None, True),
            ("unread_mode_unread_row", ConversationFilterMode.UNREAD,
             _listing((unread_row,)), None, False),
            ("unread_mode_unknown_row", ConversationFilterMode.UNREAD,
             _listing((unknown_row,)), None, False),
            ("unread_mode_system_row", ConversationFilterMode.UNREAD,
             _listing((system_row,)), None, False),
            ("unread_before_unfiltered_same_identity", ConversationFilterMode.UNREAD,
             _listing((same_unread,)), _listing((read_row,), filter_active=False), True),
            ("unread_before_unfiltered_other_identity", ConversationFilterMode.UNREAD,
             _listing((other_unread,)), _listing((read_row,), filter_active=False), False),
            ("unread_before_filtered_skips_fallback", ConversationFilterMode.UNREAD,
             _listing((same_unread,)), _listing((read_row,), filter_active=True), False),
            ("read_mode_unread_row", ConversationFilterMode.READ,
             _listing((unread_row,)), None, True),
            ("read_mode_read_row", ConversationFilterMode.READ,
             _listing((read_row,)), None, False),
            ("read_mode_unknown_row", ConversationFilterMode.READ,
             _listing((unknown_row,)), None, False),
            ("read_before_unfiltered_same_identity", ConversationFilterMode.READ,
             _listing((unknown_row,)), _listing((same_unread_for_read,), filter_active=False), True),
            ("read_before_filtered_skips_fallback", ConversationFilterMode.READ,
             _listing((unknown_row,)), _listing((same_unread_for_read,), filter_active=True), False),
            ("read_before_unfiltered_other_identity", ConversationFilterMode.READ,
             _listing((unknown_row,)), _listing((unread_row,), filter_active=False), False),
            ("all_mode_ignores_rows", ConversationFilterMode.ALL,
             _listing((read_row, unread_row)), _listing((unread_row,), filter_active=False), False),
        )
        for name, mode, listing, before, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(
                    _filter_content_contradicts(mode, listing, before), expected,
                )

    def test_filter_route_boundaries_and_precedence(self) -> None:
        """扫描/滚动/返回/入口路由在覆盖未证明、候选与重现已筛选之间的优先级。"""

        cases = (
            ("messages_terminal", "_route_after_messages",
             {"terminal": "paused", "entry_mode": "resume"}, "finalize"),
            ("messages_fresh", "_route_after_messages", {}, "apply_filter"),
            ("messages_resume", "_route_after_messages",
             {"entry_mode": "resume"}, "resume_pending"),
            ("messages_resume_touched_filter", "_route_after_messages",
             {"entry_mode": "resume", "original_filter_active": False,
              "filter_touched": True}, "restore_pending_filter"),
            ("messages_resume_existing_filter", "_route_after_messages",
             {"entry_mode": "resume", "original_filter_active": True,
              "filter_touched": True}, "resume_pending"),
            ("filter_resume_pending", "_route_after_filter",
             {"entry_mode": "resume", "pending_decision_id": 7}, "resume_pending"),
            ("filter_resume_no_pending", "_route_after_filter",
             {"entry_mode": "resume", "pending_decision_id": None}, "scan_list"),
            ("scan_terminal", "_route_after_scan", {"terminal": "paused"}, "finalize"),
            ("scan_filter_reappeared_beats_candidate", "_route_after_scan",
             {"stage": "filter_reappeared", "candidate": {"x": 1},
              "coverage_unproven": True}, "apply_filter"),
            ("scan_candidate_beats_coverage", "_route_after_scan",
             {"candidate": {"x": 1}, "coverage_unproven": True}, "open_capture"),
            ("scan_coverage_unproven", "_route_after_scan",
             {"coverage_unproven": True}, "restore_filter"),
            ("scan_list_exhausted", "_route_after_scan",
             {"stage": "list_exhausted"}, "restore_filter"),
            ("scan_conversation_limit", "_route_after_scan",
             {"stage": "conversation_limit"}, "restore_filter"),
            ("scan_stage_coverage_unproven", "_route_after_scan",
             {"stage": "list_coverage_unproven"}, "restore_filter"),
            ("scan_default_scroll", "_route_after_scan", {}, "scroll_list"),
            ("scroll_terminal", "_route_after_scroll", {"terminal": "paused"}, "finalize"),
            ("scroll_coverage_unproven", "_route_after_scroll",
             {"coverage_unproven": True}, "restore_filter"),
            ("scroll_list_exhausted", "_route_after_scroll",
             {"stage": "list_exhausted"}, "restore_filter"),
            ("scroll_default_scan", "_route_after_scroll", {}, "scan_list"),
            ("return_terminal", "_route_after_return", {"terminal": "paused"}, "finalize"),
            ("return_conversation_limit", "_route_after_return",
             {"stage": "conversation_limit", "original_filter_active": True},
             "restore_filter"),
            ("return_filter_cleared_both_false", "_route_after_return",
             {"original_filter_active": False, "current_filter_active": False},
             "apply_filter"),
            ("return_filter_still_active", "_route_after_return",
             {"original_filter_active": False, "current_filter_active": True},
             "scan_list"),
            ("return_default_scan", "_route_after_return",
             {"original_filter_active": True, "current_filter_active": True},
             "scan_list"),
        )
        for name, route_name, state, expected in cases:
            with self.subTest(case=name):
                route = getattr(unread_graph, route_name)
                self.assertEqual(route(state), expected)

    def test_set_conversation_filter_invalid_modes_reject_without_device(self) -> None:
        """非法筛选模式在设备读取前以稳定 filter_unavailable 拒绝且零设备调用。"""

        invalid_modes = (None, "", "bogus", "UNREAD", 1, object())
        for index, mode in enumerate(invalid_modes):
            with self.subTest(case=f"invalid-{index}"):
                actions, calls = _no_device_actions()
                with self.assertRaises(BossActionError) as caught:
                    set_conversation_filter(
                        actions, mode, deadline=time.monotonic() + 90,
                        operation_id="op-contract-filter",
                    )
                self.assertEqual(caught.exception.reason, "filter_unavailable")
                self.assertFalse(caught.exception.effect_may_have_occurred)
                self.assertEqual(sum(calls.values()), 0)

    def test_apply_filter_allow_reject_and_pause_branches(self) -> None:
        """应用筛选按原状态、缺失控件、目标不可用、未确认与已有筛选返回对应阶段/原因。"""

        def unread_listing():
            return _listing((), filter_active=True, filter_mode="unread")

        cases = (
            ("original_unknown_pauses", {}, None, None,
             "apply_filter", "filter_state_unavailable"),
            ("control_absent_skips_device", {
                "original_filter_active": False, "filter_control_absent": True,
            }, MagicMock(), None, "list_ready", None),
            ("apply_unread_success", {"original_filter_active": False},
             MagicMock(return_value=unread_listing()), None,
             "filter_applied", None),
            ("apply_unread_mode_unknown_pauses", {"original_filter_active": False},
             MagicMock(return_value=_listing((), filter_active=True, filter_mode=None)), None,
             "apply_filter", "unread_filter_unconfirmed"),
            ("apply_unread_not_active_pauses", {"original_filter_active": False},
             MagicMock(return_value=_listing((), filter_active=False, filter_mode="unread")), None,
             "apply_filter", "unread_filter_unconfirmed"),
            ("existing_filter_preserved_limited", {"original_filter_active": True},
             MagicMock(), None, "filter_applied", None),
        )
        for name, state, set_mock, read_mock, exp_stage, exp_reason in cases:
            with self.subTest(case=name):
                actions = SimpleNamespace()
                if set_mock is not None:
                    actions.set_conversation_filter = set_mock
                if read_mock is not None:
                    actions.read_conversation_list = read_mock
                runtime = _visual_runtime(mode="fallback", actions=actions)
                node = unread_graph._UnreadGraphNodes(runtime)
                result = node.apply_filter(dict(state))
                self.assertEqual(result["stage"], exp_stage)
                self.assertEqual(result.get("pause_reason"), exp_reason)
                if name == "apply_unread_success":
                    self.assertTrue(result["filter_touched"])
                    self.assertEqual(runtime.counts["filter_applied"], 1)
                if name == "existing_filter_preserved_limited":
                    self.assertEqual(result["current_filter_active"], True)
                    self.assertEqual(runtime.recovery["filter_restore"]["status"], "preserved")
                    self.assertEqual(runtime.counts["_status"], "partial")
                    self.assertEqual(runtime.counts["_reason_text"], "preexisting_filter_scope_limited")
                    set_mock.assert_not_called()
                if name == "control_absent_skips_device":
                    set_mock.assert_not_called()

        with self.subTest(case="target_unavailable_reads_missing_control"):
            actions = SimpleNamespace(
                set_conversation_filter=MagicMock(side_effect=BossActionError(
                    reason="target_unavailable", page=PageState(PageKind.MESSAGES),
                    trace_id="synthetic-trace", operation_id="op-contract-filter",
                )),
                read_conversation_list=MagicMock(return_value=_listing(
                    (), filter_active=False,
                    status_evidence=("filter_control_absent",),
                )),
            )
            runtime = _visual_runtime(mode="fallback", actions=actions)
            node = unread_graph._UnreadGraphNodes(runtime)
            result = node.apply_filter({"original_filter_active": False})
            self.assertEqual(result["stage"], "list_ready")
            self.assertTrue(result["filter_control_absent"])
            self.assertIsNone(result.get("terminal"))

    def test_restore_filter_boundary_and_coverage_branches(self) -> None:
        """恢复筛选保持原筛选、失败暂停、残留未读未证明以及已达会话上限不报未证明。"""

        leftover = _summary("合成未处理", True)
        handled = _summary("合成已处理", True)
        read_row = _summary("合成已读", False)

        def restored_listing(items):
            return ListPage(
                items=tuple(items), filter_active=False, filter_mode="all",
                page=PageState(PageKind.MESSAGES), viewport_id="restored-1",
                ui_xml="<synthetic/>",
            )

        cases = (
            ("original_active_preserved", {
                "filter_touched": False, "original_filter_active": True, "handled": [],
            }, None, "filter_restored", None, None, "preserved", 0),
            ("restore_failure_pauses", {
                "filter_touched": True, "original_filter_active": False, "handled": [],
            }, BossActionError(
                reason="filter_restore_unconfirmed", page=PageState(PageKind.MESSAGES),
                trace_id="synthetic-trace", operation_id="op-contract-filter",
            ), "restore_filter", "filter_restore_unconfirmed", None,
             "failed", 0),
            ("leftover_unread_coverage_unproven", {
                "filter_touched": True, "original_filter_active": False, "handled": [],
            }, restored_listing((read_row, leftover)), "filter_restored", None, "partial",
             "restored", 1),
            ("handled_unread_clean", {
                "filter_touched": True, "original_filter_active": False,
                "handled": [unread_graph._identity_key(handled.ref)],
            }, restored_listing((read_row, handled)), "filter_restored", None, None,
             "restored", 1),
            ("read_rows_only_clean", {
                "filter_touched": True, "original_filter_active": False, "handled": [],
            }, restored_listing((read_row,)), "filter_restored", None, None,
             "restored", 1),
            ("conversation_limit_skips_leftover_coverage", {
                "filter_touched": True, "original_filter_active": False, "handled": [],
                "conversation_attempts": 1,
            }, restored_listing((leftover,)), "filter_restored", None, None,
             "restored", 1),
            ("short_list_without_filter_control_restores", {
                "filter_touched": True, "original_filter_active": False, "handled": [],
            }, replace(
                restored_listing((read_row,)),
                status_evidence=("filter_control_absent",),
            ), "filter_restored", None, None, "restored", 1),
        )
        for name, state, outcome, exp_stage, exp_pause, exp_status, exp_recovery, exp_count in cases:
            with self.subTest(case=name):
                if isinstance(outcome, BossActionError):
                    restore_mock = MagicMock(side_effect=outcome)
                elif outcome is not None:
                    restore_mock = MagicMock(return_value=outcome)
                else:
                    restore_mock = MagicMock()
                runtime = _visual_runtime(
                    mode="fallback", actions=SimpleNamespace(
                        restore_conversation_filter=restore_mock),
                )
                if name == "conversation_limit_skips_leftover_coverage":
                    runtime.max_conversations = 1
                node = unread_graph._UnreadGraphNodes(runtime)
                with patch.object(node, "_already_answered", return_value=False):
                    result = node.restore_filter(dict(state))
                self.assertEqual(result["stage"], exp_stage)
                self.assertEqual(result.get("pause_reason"), exp_pause)
                self.assertEqual(result.get("coverage_unproven") is True,
                                 name == "leftover_unread_coverage_unproven")
                self.assertEqual(runtime.recovery["filter_restore"]["status"], exp_recovery)
                self.assertEqual(runtime.counts["filter_restored"], exp_count)
                if exp_status is not None:
                    self.assertEqual(runtime.counts["_status"], exp_status)
                    if exp_status == "partial":
                        self.assertEqual(runtime.counts["_reason_text"], "list_coverage_unproven")
                if name == "restore_failure_pauses":
                    self.assertEqual(result["terminal"], "paused")
                    self.assertEqual(result["reason"], "filter_restore_unconfirmed")
                    self.assertEqual(
                        runtime.recovery["filter_restore"]["reason"],
                        "filter_restore_unconfirmed",
                    )
                if name == "original_active_preserved":
                    restore_mock.assert_not_called()

    def test_scan_list_unread_filter_and_scroll_boundary_table(self) -> None:
        """未读筛选接受红点未知完整 HR 行；明确已读/裁切/边界未知/重复视口报覆盖未证明。"""

        unread_unknown = _summary("红点未知", None)
        read_row = _summary("明确已读", False)
        clipped = _summary("合成裁切", None, row_evidence=("row_incomplete_or_clipped",))
        unread_row = _summary("明确未读", True)
        system_row = _summary("系统卡片", False, kind=ConversationKind.SYSTEM)

        cases = (
            ("unread_filter_unknown_candidate", dict(
                items=(unread_unknown,), filter_active=True, filter_mode="unread",
            ), {}, "list_scanned", True),
            ("unread_filter_read_row_coverage", dict(
                items=(read_row,), filter_active=True, filter_mode="unread",
            ), {}, "list_coverage_unproven", False),
            ("unread_filter_clipped_coverage", dict(
                items=(clipped,), filter_active=True, filter_mode="unread",
            ), {}, "list_coverage_unproven", False),
            ("unread_filter_content_flag_coverage", dict(
                items=(unread_row,), filter_active=True, filter_mode="unread",
                status_evidence=("filter_content_unconfirmed",),
            ), {}, "list_coverage_unproven", False),
            ("unfiltered_mode_unknown_not_candidate", dict(
                items=(unread_unknown, system_row), filter_active=False, filter_mode="all",
                bottom_reached=True,
            ), {}, "list_exhausted", False),
            ("unfiltered_mode_unread_candidate", dict(
                items=(unread_row,), filter_active=False, filter_mode="all",
            ), {}, "list_scanned", True),
            ("bottom_unknown_coverage", dict(
                items=(), filter_active=True, filter_mode="unread", bottom_reached=None,
            ), {}, "list_coverage_unproven", False),
            ("repeated_viewport_coverage", dict(
                items=(), filter_active=True, filter_mode="unread",
                viewport_id="viewport-1",
            ), {"seen_viewports": ["viewport-1"]}, "list_coverage_unproven", False),
            ("manual_scan_bottom_without_top_toggles_up", dict(
                items=(read_row,), filter_active=False, filter_mode="all",
                bottom_reached=True, top_reached=False,
                status_evidence=("filter_control_absent",),
            ), {"filter_control_absent": True}, "list_scanned", False),
            ("manual_scan_red_badge_candidate", dict(
                items=(read_row, unread_row), filter_active=False, filter_mode="all",
                bottom_reached=True, top_reached=True,
                status_evidence=("filter_control_absent",),
            ), {"filter_control_absent": True}, "list_scanned", True),
            ("manual_scan_unknown_hr_not_candidate", dict(
                items=(read_row, unread_unknown), filter_active=False, filter_mode="all",
                bottom_reached=True, top_reached=True,
                status_evidence=("filter_control_absent",),
            ), {"filter_control_absent": True}, "list_exhausted", False),
        )
        for name, listing_kwargs, state, exp_stage, exp_candidate in cases:
            with self.subTest(case=name):
                listing = _listing(**listing_kwargs)
                runtime = _visual_runtime()
                node = unread_graph._UnreadGraphNodes(runtime)
                with patch.object(unread_nodes_entry, "_read_message_list", return_value=listing), \
                        patch.object(node, "_already_answered", return_value=False):
                    result = node.scan_list(dict(state))
                self.assertEqual(result["stage"], exp_stage)
                self.assertEqual(result.get("candidate") is not None, exp_candidate)
                if exp_stage == "list_coverage_unproven":
                    self.assertTrue(result.get("coverage_unproven"))
                    self.assertEqual(runtime.counts["_status"], "partial")
                    self.assertEqual(runtime.counts["_reason_text"], "list_coverage_unproven")
                if name == "manual_scan_bottom_without_top_toggles_up":
                    self.assertEqual(result["scan_direction"], "up")
                    self.assertEqual(result["seen_viewports"], [])

        for name, direction, listing_kwargs in (
            ("manual_up_top_reached_exhausts", "up", dict(
                items=(read_row,), filter_active=False, filter_mode="all",
                top_reached=True, bottom_reached=False,
                status_evidence=("filter_control_absent",),
            )),
            ("manual_down_bottom_reached_exhausts", "down", dict(
                items=(read_row,), filter_active=False, filter_mode="all",
                top_reached=True, bottom_reached=True,
                status_evidence=("filter_control_absent",),
            )),
        ):
            with self.subTest(case=name):
                listing = _listing(**listing_kwargs)
                runtime = _visual_runtime()
                node = unread_graph._UnreadGraphNodes(runtime)
                with patch.object(unread_nodes_entry, "_read_message_list", return_value=listing), \
                        patch.object(node, "_already_answered", return_value=False):
                    result = node.scan_list({
                        "filter_control_absent": True,
                        "scan_direction": direction,
                    })
                self.assertEqual(result["stage"], "list_exhausted")
                self.assertIs(result["coverage_unproven"], False)
                self.assertEqual(result["scan_direction"], direction)
                self.assertEqual(unread_graph._route_after_scan(result), "restore_filter")
                self.assertNotIn("_status", runtime.counts)

    def test_short_list_manual_scan_completes_without_scroll_progress(self) -> None:
        """短列表无筛选控件时按方向边界完成扫描并恢复正常收尾；长列表无边界仍保守。"""

        page = PageState(PageKind.MESSAGES)
        parse_cases = (
            ("with_unread_and_read", (("毛女士", True), ("陈刚", False))),
            ("read_only", (("毛女士", False), ("陈刚", False))),
            ("empty", ()),
        )
        for name, rows in parse_cases:
            with self.subTest(case=name):
                top_listing = _list_page(page, _short_list_xml(rows, include_top=True, include_footer=False))
                bottom_listing = _list_page(
                    page, _short_list_xml(rows, include_top=False, include_footer=True),
                )
                self.assertIn("filter_control_absent", top_listing.status_evidence)
                self.assertIn("filter_control_absent", bottom_listing.status_evidence)
                self.assertIs(top_listing.filter_active, False)
                self.assertEqual(top_listing.filter_source, "unfiltered")
                self.assertIs(top_listing.top_reached, True)
                self.assertIsNone(top_listing.bottom_reached)
                self.assertIsNone(bottom_listing.top_reached)
                self.assertIs(bottom_listing.bottom_reached, True)
                self.assertTrue(top_listing.viewport_id and bottom_listing.viewport_id)

                restored = _listing(
                    (), filter_active=False, filter_mode="all",
                    top_reached=True, bottom_reached=True, viewport_id="restored-short",
                )
                actions = SimpleNamespace(
                    scroll_conversations=MagicMock(side_effect=[
                        replace(bottom_listing, changed=True),
                        replace(top_listing, changed=True),
                    ]),
                    restore_conversation_filter=MagicMock(return_value=restored),
                )
                runtime = _visual_runtime(actions=actions)
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {
                    "filter_control_absent": True,
                    "original_filter_active": False,
                    "filter_touched": True,
                    "scan_direction": "down",
                }
                with patch.object(unread_nodes_entry, "_read_message_list", return_value=top_listing), \
                        patch.object(node, "_already_answered", return_value=False):
                    first = node.scan_list(dict(state))
                if name == "with_unread_and_read":
                    self.assertEqual(first["stage"], "list_scanned")
                    self.assertIsNotNone(first["candidate"])
                    self.assertEqual(first["candidate"]["ref"]["contact"], "毛女士")
                    state.update(first)
                    state["handled"] = [unread_graph._identity_key(
                        next(row.ref for row in top_listing.items if row.ref.contact == "毛女士")
                    )]
                    with patch.object(unread_nodes_entry, "_read_message_list", return_value=top_listing), \
                            patch.object(node, "_already_answered", return_value=False):
                        first = node.scan_list(state)
                self.assertEqual(first["stage"], "list_scanned")
                self.assertIsNone(first["candidate"])
                self.assertEqual(first["seen_viewports"], [top_listing.viewport_id])
                state.update(first)
                self.assertEqual(unread_graph._route_after_scan(state), "scroll_list")

                scrolled_down = node.scroll_list(state)
                self.assertEqual(scrolled_down["stage"], "list_scrolled")
                state.update(scrolled_down)
                self.assertEqual(unread_graph._route_after_scroll(state), "scan_list")

                with patch.object(unread_nodes_entry, "_read_message_list", return_value=bottom_listing), \
                        patch.object(node, "_already_answered", return_value=False):
                    at_bottom = node.scan_list(state)
                self.assertEqual(at_bottom["stage"], "list_scanned")
                self.assertIsNone(at_bottom["candidate"])
                self.assertEqual(at_bottom["scan_direction"], "up")
                self.assertEqual(at_bottom["seen_viewports"], [])
                state.update(at_bottom)

                scrolled_up = node.scroll_list(state)
                self.assertEqual(scrolled_up["stage"], "list_scrolled")
                state.update(scrolled_up)

                with patch.object(unread_nodes_entry, "_read_message_list", return_value=top_listing), \
                        patch.object(node, "_already_answered", return_value=False):
                    exhausted = node.scan_list(state)
                self.assertEqual(exhausted["stage"], "list_exhausted")
                self.assertIs(exhausted["coverage_unproven"], False)
                self.assertEqual(exhausted["scan_direction"], "up")
                self.assertNotIn("_status", runtime.counts)
                self.assertEqual(unread_graph._route_after_scan(exhausted), "restore_filter")
                self.assertEqual(unread_graph._route_after_scroll(exhausted), "restore_filter")
                state.update(exhausted)

                restored_result = node.restore_filter(state)
                self.assertEqual(restored_result["stage"], "filter_restored")
                self.assertIs(restored_result["filter_touched"], False)
                self.assertIs(restored_result["current_filter_active"], False)
                self.assertEqual(runtime.recovery["filter_restore"]["status"], "restored")
                self.assertEqual(runtime.counts["filter_restored"], 1)
                restore_call = actions.restore_conversation_filter.call_args
                self.assertEqual(restore_call.kwargs["original_active"], False)
                self.assertIsNone(restore_call.kwargs["before"])
                self.assertEqual(
                    [call.args[0] for call in actions.scroll_conversations.call_args_list],
                    ["down", "up"],
                )

        with self.subTest(case="long_list_without_boundary_keeps_no_progress_guard"):
            long_listing = _list_page(page, _short_list_xml(include_footer=False))
            self.assertIsNone(long_listing.bottom_reached)
            self.assertIsNone(long_listing.top_reached)
            actions = SimpleNamespace(
                scroll_conversations=MagicMock(return_value=replace(long_listing, changed=False)),
            )
            runtime = _visual_runtime(actions=actions)
            node = unread_graph._UnreadGraphNodes(runtime)
            state = {
                "filter_control_absent": True,
                "scan_direction": "up",
                "seen_viewports": [long_listing.viewport_id],
            }
            scrolled = node.scroll_list(state)
            self.assertEqual(scrolled["stage"], "list_scroll_no_progress")
            self.assertTrue(scrolled["coverage_unproven"])
            self.assertEqual(scrolled["scan_direction"], "up")
            self.assertEqual(runtime.counts["_status"], "partial")
            self.assertEqual(runtime.counts["_reason_text"], "list_scroll_no_progress")
            self.assertEqual(unread_graph._route_after_scroll(scrolled), "restore_filter")

        with self.subTest(case="search_box_top_up_no_change_exhausts"):
            search_top = _list_page(
                page, _short_list_xml(include_footer=False, search_box=True),
            )
            self.assertEqual(search_top.top_evidence, "top_visible")
            self.assertIs(search_top.top_reached, True)
            hidden_search = _list_page(
                page, _short_list_xml(include_footer=False, search_box=True, search_visible=False),
            )
            self.assertIsNone(hidden_search.top_reached)
            actions = SimpleNamespace(
                scroll_conversations=MagicMock(return_value=replace(search_top, changed=False)),
            )
            runtime = _visual_runtime(actions=actions)
            node = unread_graph._UnreadGraphNodes(runtime)
            state = {
                "filter_control_absent": True,
                "scan_direction": "up",
                "seen_viewports": [search_top.viewport_id],
            }
            result = node.scroll_list(state)
            self.assertEqual(result["stage"], "list_exhausted")
            self.assertIs(result["coverage_unproven"], False)
            self.assertEqual(result["scan_direction"], "up")
            self.assertNotIn("_status", runtime.counts)
            self.assertEqual(unread_graph._route_after_scroll(result), "restore_filter")

    def test_scroll_list_direction_aware_boundary_table(self) -> None:
        """changed=False 只认当前滚动方向对应的边界；反向切换与无证明保护保留。"""

        page = PageState(PageKind.MESSAGES)
        actions_evidence = ("filter_control_absent",)
        cases = (
            ("up_top_reached_exhausts", "up", dict(
                top_reached=True, bottom_reached=False,
                status_evidence=actions_evidence,
            ), {"filter_control_absent": True}, "list_exhausted", False, "up",
             "restore_filter", False),
            ("down_bottom_reached_exhausts", "down", dict(
                top_reached=None, bottom_reached=True,
                status_evidence=actions_evidence,
            ), {"filter_control_absent": True}, "list_exhausted", False, "down",
             "restore_filter", False),
            ("down_not_bottom_switches_up_none", "down", dict(
                top_reached=False, bottom_reached=None,
                status_evidence=actions_evidence,
            ), {"filter_control_absent": True}, "list_scrolled", None, "up",
             "scan_list", False),
            ("down_not_bottom_switches_up_false", "down", dict(
                top_reached=False, bottom_reached=False,
                status_evidence=actions_evidence,
            ), {"filter_control_absent": True}, "list_scrolled", None, "up",
             "scan_list", False),
            ("up_without_top_boundary_keeps_guard_none", "up", dict(
                top_reached=None, bottom_reached=True,
                status_evidence=actions_evidence,
            ), {"filter_control_absent": True}, "list_scroll_no_progress", True, "up",
             "restore_filter", True),
            ("up_without_top_boundary_keeps_guard_false", "up", dict(
                top_reached=False, bottom_reached=True,
                status_evidence=actions_evidence,
            ), {"filter_control_absent": True}, "list_scroll_no_progress", True, "up",
             "restore_filter", True),
            ("up_without_filter_absent_keeps_guard", "up", dict(
                top_reached=True, bottom_reached=False,
            ), {}, "list_scroll_no_progress", True, "up", "restore_filter", True),
            ("down_without_filter_absent_keeps_guard", "down", dict(
                top_reached=False, bottom_reached=True,
            ), {}, "list_scroll_no_progress", True, "down", "restore_filter", True),
            ("changed_true_scrolls", "down", dict(
                top_reached=True, bottom_reached=True,
                status_evidence=actions_evidence,
            ), {"filter_control_absent": True}, "list_scrolled", None, None,
             "scan_list", False),
        )
        for (
            name, direction, listing_kwargs, state_kwargs, exp_stage,
            exp_coverage, exp_direction, exp_route, exp_partial,
        ) in cases:
            with self.subTest(case=name):
                changed = name == "changed_true_scrolls"
                listing = replace(_listing(**listing_kwargs), changed=changed)
                actions = SimpleNamespace(
                    scroll_conversations=MagicMock(return_value=listing),
                )
                runtime = _visual_runtime(actions=actions)
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {"scan_direction": direction, **state_kwargs}
                result = node.scroll_list(state)
                self.assertEqual(result["stage"], exp_stage)
                self.assertEqual(result.get("scan_direction"), exp_direction)
                if exp_coverage is None:
                    self.assertNotIn("coverage_unproven", result)
                else:
                    self.assertIs(result.get("coverage_unproven"), exp_coverage)
                if exp_stage == "list_scrolled" and direction == "down" and not changed:
                    self.assertEqual(result.get("seen_viewports"), [])
                if exp_partial:
                    self.assertEqual(runtime.counts["_status"], "partial")
                    self.assertEqual(runtime.counts["_reason_text"], "list_scroll_no_progress")
                else:
                    self.assertNotIn("_status", runtime.counts)
                self.assertEqual(unread_graph._route_after_scroll(result), exp_route)
                actions.scroll_conversations.assert_called_once_with(
                    direction, timeout_s=unread_nodes_entry._timeout(runtime.ctx),
                )


if __name__ == "__main__":
    unittest.main()
