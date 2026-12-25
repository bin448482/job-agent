"""验证视觉审核兜底模式、并行扇出与配置校验。"""

import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from typing import TypedDict
from unittest.mock import MagicMock, patch
from pathlib import Path
from actions.boss import (
    BossActionError,
    ListPage,
    PageKind,
    PageState,
    RecoveryEvidence,
)
from actions.boss.messages import ConversationKind, ConversationRef, ConversationSummary
from config import ConfigError, load_settings
from workflows import records
from workflows.boss import unread_graph
from workflows.boss.unread import (
    nodes_actions as unread_nodes_actions,
    nodes_capture as unread_nodes_capture,
    nodes_entry as unread_nodes_entry,
    nodes_exit as unread_nodes_exit,
)
from tests.test_workflows.workflow_test_helpers import (
    _visual_result,
    _fake_frame,
    _reusable_saved_frame,
    _no_device_actions,
    _visual_runtime,
    run_reply_node,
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

    def test_open_messages_recovers_transient_startup_unknown_without_pausing(self):
        """启动瞬态 unknown 快照在动作层重读为 jobs 后进入消息页，不产生暂停或审核。"""

        from actions.boss import navigation
        from actions.device.trace import TraceContext
        from tests.test_boss_messages import _FakeDevice, _actions, _messages_xml

        class _SequencedDevice(_FakeDevice):
            """每次 dump 后推进合成快照，模拟启动阶段连续未知页后稳定到职位页。"""

            def dump_ui(self, *, timeout_s, parent_operation_id=None):
                """记录读屏并返回当前帧 XML，随后推进到下一帧。"""
                self._record(
                    "dump_ui", timeout_s=timeout_s, parent_operation_id=parent_operation_id,
                )
                self.dump_count += 1
                xml = self._xml()
                self._advance()
                return xml

        unknown_xml = '<hierarchy><node text="加载中"/></hierarchy>'
        jobs_xml = (
            '<hierarchy><node text="推荐"/><node text="后端工程师"/>'
            '<node text="20-30K"/>'
            '<node text="职位" clickable="true" bounds="[0,2200][300,2400]"/>'
            '<node text="消息" clickable="true" bounds="[300,2200][600,2400]"/>'
            '</hierarchy>'
        )
        with tempfile.TemporaryDirectory() as log_dir, \
                patch.object(navigation, "_PAGE_POLL_INTERVAL_S", 0.001):
            device = _SequencedDevice(
                TraceContext.create("entry-transient", log_dir=log_dir),
                [unknown_xml, unknown_xml, jobs_xml, _messages_xml()],
            )
            actions = _actions(device)
            runtime = _visual_runtime(actions=actions)
            node = unread_graph._UnreadGraphNodes(runtime)
            stale = (
                PageState(PageKind.UNKNOWN, actions.boss_package, ".MainActivity"),
                unknown_xml,
            )
            state = {"page_snapshot_handle": runtime.put_scratch(stale)}
            opened = node.open_messages(state)

        self.assertEqual(opened["stage"], "messages_ready")
        self.assertIsNone(opened.get("terminal"))
        self.assertIsNone(opened.get("pause_reason"))
        self.assertEqual(opened["page_kind"], "messages")
        self.assertIsNotNone(opened.get("filter_listing_handle"))
        self.assertEqual([call[0] for call in device.calls].count("tap"), 1)
        self.assertGreaterEqual(device.dump_count, 4)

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
        """转发到共享的回复节点执行器。"""

        return run_reply_node(**kwargs)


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
