"""验证未读顶部动作入口、跳过授权、已完成短路与动作锁释放。"""

import json
import sqlite3
import tempfile
import unittest
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from pathlib import Path
from actions.boss import BossActionError, PageKind, PageState, RecoveryEvidence
from database.models import OperationRecord, WorkflowDecision as WorkflowDecisionRecord
from database.queries import insert_model, open_db, transaction
from workflows import records
from workflows.boss import unread_graph
from workflows.boss.unread import (
    helpers as unread_helpers,
    nodes_actions as unread_nodes_actions,
)
from workflows.context import RunContext
from tests.test_workflows.workflow_test_helpers import (
    _FakeUnreadRuntime,
    _fake_frame,
    _no_device_actions,
    _visual_runtime,
    run_reply_node,
)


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
        self.assertTrue(unread_graph._skip_top_actions(
            {"human_reason_codes": ["role_mismatch"]}))
        self.assertFalse(unread_graph._skip_top_actions(
            {"human_reason_codes": ["salary_insisted"]}))
        self.assertTrue(unread_graph._skip_top_actions(
            {"intent": "needs_human", "role_fit": "matched",
             "human_reason_codes": []}))
        self.assertTrue(unread_graph._skip_top_actions(
            {"intent": "interested", "role_fit": "uncertain"}))
        self.assertFalse(unread_graph._skip_top_actions(
            {"intent": "interested", "role_fit": "matched",
             "skip_top_actions": False}))
        base_review = {
            "intent": "needs_human", "role_fit": "matched",
            "response_mode": "human_review", "skip_top_actions": False,
        }
        for reason_codes in (
            ["attachment_action_requires_todo"],
            ["contact_exchange_requires_todo"],
            ["attachment_action_requires_todo", "contact_exchange_requires_todo"],
        ):
            with self.subTest(reason_codes=reason_codes):
                self.assertFalse(unread_graph._skip_top_actions({
                    **base_review, "human_reason_codes": reason_codes,
                }))
        for guarded in (
            {**base_review, "human_reason_codes": []},
            {**base_review, "human_reason_codes": [
                "attachment_action_requires_todo", "interview_requires_human",
            ]},
            {**base_review, "human_reason_codes": [
                "attachment_action_requires_todo", "salary_requires_human",
            ]},
            {**base_review, "response_mode": "draft",
             "human_reason_codes": ["attachment_action_requires_todo"]},
            {**base_review, "role_fit": "uncertain",
             "human_reason_codes": ["attachment_action_requires_todo"]},
            {**base_review, "role_fit": "mismatch",
             "human_reason_codes": ["attachment_action_requires_todo"]},
            {**base_review, "intent": "rejected",
             "human_reason_codes": ["attachment_action_requires_todo"]},
        ):
            with self.subTest(guarded=guarded):
                self.assertTrue(unread_graph._skip_top_actions(guarded))

    def test_top_action_secondary_gate_skips_unauthorized_states_before_reading(self):
        """动作节点二次门控：非 interested/matched 或 needs_human 决定零读屏零点击。"""

        from workflows.boss.unread.helpers import _top_actions_allowed

        base = {
            "target": {"contact": "合成联系人", "company": "合成公司"},
            "conversation_key": "boss:contact:synthetic-gate",
        }
        cases = (
            ({"intent": "interested", "role_fit": "matched",
              "skip_top_actions": False}, True),
            ({"intent": "needs_human", "role_fit": "matched",
              "skip_top_actions": False}, False),
            ({"intent": "needs_human", "role_fit": "matched",
              "response_mode": "human_review", "skip_top_actions": False,
              "action_confirmation_pending": True}, True),
            ({"intent": "needs_human", "role_fit": "matched",
              "response_mode": "human_review", "skip_top_actions": False,
              "action_confirmation_pending": False}, False),
            ({"intent": "needs_human", "role_fit": "uncertain",
              "response_mode": "human_review", "skip_top_actions": False,
              "action_confirmation_pending": True}, False),
            ({"intent": "interested", "role_fit": "uncertain",
              "skip_top_actions": False}, False),
            ({"intent": "interested", "role_fit": "mismatch",
              "skip_top_actions": False}, False),
            ({"intent": "rejected", "role_fit": "matched",
              "skip_top_actions": False}, False),
            ({"intent": "interested", "role_fit": "matched",
              "skip_top_actions": True}, False),
        )
        for state_fields, expected in cases:
            with self.subTest(state=state_fields):
                self.assertIs(_top_actions_allowed(state_fields), expected)
        for state_fields, _expected in cases:
            if _expected:
                continue
            with self.subTest(kind_state=state_fields):
                runtime = _visual_runtime()
                runtime.actions = MagicMock()
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {**base, **state_fields}
                for kind in ("resume", "wechat", "phone"):
                    result = node._top_action(state, kind)
                    self.assertEqual(result[f"{kind}_state"], "skipped_role_fit")
                    self.assertTrue(result["skip_top_actions"])
                runtime.actions.read_conversation.assert_not_called()
                runtime.actions.tap_chat_shortcut.assert_not_called()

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

    def test_persist_role_mismatch_skips_top_without_below_floor_counting(self):
        """职业方向不匹配同样跳过顶部动作，但不冒充低于薪资底线计数。"""

        runtime, result = self._persist_decision({
            "response_mode": "draft", "intent": "declined",
            "human_reason_codes": ["role_mismatch"], "skip_top_actions": True,
        })

        self.assertTrue(result["skip_top_actions"])
        self.assertTrue(result["decision_saved"])
        self.assertEqual(runtime.counts["skipped_below_floor"], 0)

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

    def test_persist_matched_attachment_branch_routes_actions_and_sends_confirmation(self):
        """matched 纯附件/联系方式人工分支保留顶部动作、无人工待办并发送固定确认句。"""

        runtime = _FakeUnreadRuntime()
        parameters = {
            "response_mode": "human_review", "intent": "needs_human",
            "role_fit": "matched", "skip_top_actions": False,
            "action_confirmation_pending": True,
            "human_reason_codes": ["attachment_action_requires_todo"],
            "missing_fact_keys": [], "used_fact_keys": [],
        }
        with patch.object(unread_graph.records, "save_hr_followup") as save_followup:
            _runtime, result = self._persist_decision(parameters, runtime=runtime)
        self.assertTrue(result["decision_saved"])
        self.assertFalse(result["skip_top_actions"])
        self.assertTrue(result["action_confirmation_pending"])
        self.assertEqual(result["intent"], "needs_human")
        self.assertEqual(result["role_fit"], "matched")
        self.assertEqual(result["response_mode"], "human_review")
        save_followup.assert_not_called()
        from workflows.boss.unread.helpers import _top_actions_allowed

        self.assertTrue(_top_actions_allowed(result))
        self.assertEqual(
            unread_graph._route_after_decide({"decision_saved": True, **result}),
            "review_top_entries",
        )

        expected = {
            "unknown": unread_graph.ATTACHMENT_CONTACT_CONFIRMATION + "合成披露身份",
            "disclosed": unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
        }
        for disclosure_status, reply in expected.items():
            with self.subTest(disclosure_status=disclosure_status):
                _runtime, reply_result, sent, _ = self._reply(
                    authorize_replies=True,
                    action_confirmation_pending=True,
                    action_states={"resume_state": "performed"},
                    top_authorized=True,
                    disclosure_status=disclosure_status,
                    previous_reply_text=None,
                    previous_parameters=parameters,
                )
                self.assertEqual(sent, [reply])
                self.assertEqual(reply_result["reply_state"], "sent")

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

    def _reply(self, **kwargs):
        """在假运行时与假设备动作上执行一次回复节点，并返回实际发起的审核阶段。"""

        return run_reply_node(**kwargs)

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
