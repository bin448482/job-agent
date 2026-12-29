"""验证未读顶部动作入口、跳过授权、已完成短路与动作锁释放。"""

import json
import sqlite3
import tempfile
import threading
import unittest
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from pathlib import Path
from actions.boss import (
    BossActionError, ConversationRef, PageKind, PageState, RecoveryEvidence,
)
from database.models import (
    HRConversation, HRMessage, OperationRecord,
    WorkflowDecision as WorkflowDecisionRecord,
)
from database.queries import insert_model, open_db, transaction
from workflows import records
from workflows.boss import unread_graph
from workflows.decision import WorkflowDecision as HRWorkflowDecision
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
from tests.support.database import initialized_db


_SYNTHETIC_TARGET = {
    "contact": "合成联系人", "company": "合成公司",
}


def _inline_attachment_xml(
    *, sent: bool = False, duplicate_consent: bool = False,
    include_title: bool = True, resume_label: str = "发简历",
) -> str:
    """构造含顶部三入口与消息流内嵌附件请求卡的合成聊天 XML。"""

    label = (
        'resource-id="com.hpbr.bosszhipin:id/mTextView" '
        'enabled="true" visible-to-user="true"'
    )
    top = (
        f'<node {label} text="换电话" bounds="[0,100][100,200]"/>'
        f'<node {label} text="换微信" bounds="[100,100][200,200]"/>'
        f'<node {label} text="{resume_label}" bounds="[200,100][300,200]"/>'
    )
    title = (
        '<node resource-id="com.hpbr.bosszhipin:id/tv_text" '
        'text="我想要一份您的附件简历，您是否同意" bounds="[100,900][900,980]"/>'
        if include_title else ""
    )
    consent = (
        '<node resource-id="com.hpbr.bosszhipin:id/tv_dialog_btn_right" '
        'text="同意" clickable="true" bounds="[560,1000][960,1100]"/>'
    )
    if duplicate_consent:
        consent += (
            '<node resource-id="com.hpbr.bosszhipin:id/tv_dialog_btn_right" '
            'text="同意" clickable="true" bounds="[560,1120][960,1220]"/>'
        )
    card = (
        '<node class="android.widget.LinearLayout">'
        '<node resource-id="com.hpbr.bosszhipin:id/ll_card_view">'
        + title
        + '<node resource-id="com.hpbr.bosszhipin:id/ll_more_button_view">'
        '<node resource-id="com.hpbr.bosszhipin:id/ll_two_button_view">'
        '<node resource-id="com.hpbr.bosszhipin:id/tv_dialog_btn_left" '
        'text="拒绝" clickable="true" bounds="[100,1000][500,1100]"/>'
        + consent
        + "</node></node></node></node>"
    )
    sent_row = (
        '<node class="android.widget.TextView" '
        'text="对方已同意，您的附件简历已发送给对方" bounds="[100,1250][900,1320]"/>'
        if sent else ""
    )
    return (
        "<hierarchy>"
        '<node resource-id="com.hpbr.bosszhipin:id/chat_header_contact" text="合成联系人"/>'
        '<node resource-id="com.hpbr.bosszhipin:id/chat_header_company" text="合成公司"/>'
        + top
        + '<node resource-id="com.hpbr.bosszhipin:id/mRecycleView">'
        + (card if include_title or not sent else "")
        + sent_row
        + "</node>"
        + '<node class="android.widget.EditText" '
        'resource-id="com.hpbr.bosszhipin:id/editText_with_scrollbar" '
        'bounds="[0,1600][900,1700]"/>'
        "</hierarchy>"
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


class InlineAttachmentResumeTests(unittest.TestCase):
    """验证 resume 顶部动作优先点击内嵌请求唯一同意并按实际发送结果审计。"""

    CONVERSATION_KEY = "boss:contact:synthetic-inline"
    PAGE = PageState(
        PageKind.CHAT, "com.hpbr.bosszhipin",
        "com.hpbr.bosszhipin.chat.single.activity.ChatRoomActivity",
    )
    PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x04\x38\x00\x00\x09\x60"

    def _evidence(self, xml: str) -> RecoveryEvidence:
        """构造同页配对证据，供内嵌卡识别与点击前复用。"""

        return RecoveryEvidence(
            page=self.PAGE, ui_xml=xml, screenshot=self.PNG, candidates=(),
        )

    def _runtime_and_node(self):
        """装配默认 resume 已授权的节点与可追踪动作替身。"""

        runtime = _visual_runtime()
        runtime.actions = MagicMock()
        runtime.ui_recovery = SimpleNamespace(last_evidence_ref="frame-synthetic")
        node = unread_graph._UnreadGraphNodes(runtime)
        return runtime, node

    def _lease(self, *, state="reserved"):
        """构造指定状态的动作预留替身。"""

        return SimpleNamespace(
            decision_id=7, state=state, hold=object(), inflight=False,
            action_type="unread_resume",
        )

    def test_execute_resume_clicks_inline_consent_and_records_clear_audit(self):
        """唯一内嵌请求存在时只调用内嵌同意点击，发送系统行确认后才记 performed。"""

        runtime, node = self._runtime_and_node()
        runtime.actions.tap_inline_attachment_consent.return_value = SimpleNamespace(
            clicks=1, status="click_unconfirmed", surface="inline_attachment_request",
            before=None, after=None,
        )
        before = self._evidence(_inline_attachment_xml())
        runtime.top_action_before = (self.CONVERSATION_KEY, "resume", before)
        after_frame = SimpleNamespace(
            page=self.PAGE, ui_xml=_inline_attachment_xml(sent=True),
        )
        state = {
            "target": _SYNTHETIC_TARGET, "conversation_key": self.CONVERSATION_KEY,
            "intent": "needs_human", "role_fit": "matched",
            "response_mode": "human_review", "skip_top_actions": False,
            "action_confirmation_pending": True, "top_authorized": True,
        }
        with patch.object(node, "_capture", return_value=after_frame), \
                patch.object(unread_graph.records, "mark_graph_action_inflight"), \
                patch.object(unread_graph.records, "record_graph_action_result") as record:
            result = node._execute_resume(state, self._lease(), self.CONVERSATION_KEY)

        self.assertEqual(result["resume_state"], "performed")
        self.assertEqual(runtime.actions.tap_inline_attachment_consent.call_count, 1)
        runtime.actions.tap_chat_shortcut.assert_not_called()
        runtime.actions.confirm_chat_shortcut.assert_not_called()
        self.assertEqual(record.call_count, 1)
        self.assertEqual(record.call_args.args[2], "performed")
        self.assertEqual(
            record.call_args.kwargs["evidence"]["surface"],
            "inline_attachment_request",
        )

    def test_execute_resume_inline_absent_falls_back_to_top_entry(self):
        """不存在内嵌请求卡时走原顶部发简历入口，保持既有证据与审计合同。"""

        runtime, node = self._runtime_and_node()
        runtime.actions.tap_chat_shortcut.return_value = SimpleNamespace(
            clicks=1, before=None, after=None,
        )
        before = self._evidence(_inline_attachment_xml(include_title=False))
        runtime.top_action_before = (self.CONVERSATION_KEY, "resume", before)
        after_frame = SimpleNamespace(
            page=self.PAGE, ui_xml=_inline_attachment_xml(
                include_title=False, sent=True),
        )
        with patch.object(node, "_capture", return_value=after_frame), \
                patch.object(unread_graph.records, "mark_graph_action_inflight"), \
                patch.object(unread_graph.records, "record_graph_action_result") as record:
            result = node._execute_resume({}, self._lease(), self.CONVERSATION_KEY)

        self.assertEqual(result["resume_state"], "performed")
        runtime.actions.tap_inline_attachment_consent.assert_not_called()
        runtime.actions.tap_chat_shortcut.assert_called_once()
        self.assertNotIn("surface", record.call_args.kwargs["evidence"])

    def test_execute_resume_inline_ambiguous_records_unknown_without_clicking_other_controls(self):
        """标题存在但同意按钮不唯一时零点，记录 unknown 并跳过后续动作与确认句。"""

        runtime, node = self._runtime_and_node()
        runtime.actions.tap_inline_attachment_consent.return_value = SimpleNamespace(
            clicks=0, status="inline_ambiguous", reason="consent_not_unique",
            surface="inline_attachment_request",
        )
        runtime.top_action_before = (
            self.CONVERSATION_KEY, "resume",
            self._evidence(_inline_attachment_xml(duplicate_consent=True)),
        )
        state = {
            "target": _SYNTHETIC_TARGET, "conversation_key": self.CONVERSATION_KEY,
            "target_message_key": "synthetic-message",
            "intent": "needs_human", "role_fit": "matched",
            "response_mode": "human_review", "skip_top_actions": False,
            "action_confirmation_pending": True, "top_authorized": True,
        }
        with patch.object(unread_graph.records, "mark_graph_action_inflight"), \
                patch.object(unread_graph.records, "record_graph_action_result") as record:
            result = node._execute_resume(state, self._lease(), self.CONVERSATION_KEY)

        self.assertEqual(result["resume_state"], "unknown")
        self.assertTrue(result["skip_conversation"])
        runtime.actions.tap_inline_attachment_consent.assert_called_once()
        runtime.actions.tap_chat_shortcut.assert_not_called()
        self.assertEqual(record.call_args.args[2], "unknown")
        self.assertEqual(
            record.call_args.kwargs["evidence"]["reason"], "consent_not_unique")
        self.assertEqual(
            unread_graph._route_after_action(
                {**state, **result}, "resume"), "finish_conversation")

    def test_execute_resume_existing_unknown_does_not_replay_inline_click(self):
        """既有 unknown 预留只读沿用了未知结论，不再次调用内嵌同意或顶部点击。"""

        runtime, node = self._runtime_and_node()
        state = {
            "target": _SYNTHETIC_TARGET, "conversation_key": self.CONVERSATION_KEY,
            "target_message_key": "synthetic-message",
        }
        with patch.object(node, "_reserve", return_value=self._lease(state="unknown")):
            result = node._start_resume(state, object(), self.CONVERSATION_KEY)

        self.assertEqual(result["resume_state"], "unknown")
        runtime.actions.tap_inline_attachment_consent.assert_not_called()
        runtime.actions.tap_chat_shortcut.assert_not_called()

    def test_inline_resume_requires_authorization_and_matched_gate_before_reading(self):
        """未授权或岗位不匹配/不确定时即使页面有内嵌请求也零读屏零点击。"""

        runtime, node = self._runtime_and_node()
        runtime.authorize_actions["resume"] = False
        state = {
            "target": _SYNTHETIC_TARGET, "conversation_key": self.CONVERSATION_KEY,
            "intent": "interested", "role_fit": "matched",
            "skip_top_actions": False, "action_confirmation_pending": True,
            "top_authorized": True,
        }
        unauthorized = node._top_action(state, "resume")
        self.assertEqual(unauthorized["resume_state"], "not_authorized")
        runtime.authorize_actions["resume"] = True
        for role_fit, intent, confirmation in (
            ("uncertain", "interested", True),
            ("matched", "needs_human", False),
        ):
            with self.subTest(role_fit=role_fit, intent=intent,
                              confirmation=confirmation):
                guarded = node._top_action({
                    **state, "role_fit": role_fit, "intent": intent,
                    "action_confirmation_pending": confirmation,
                }, "resume")
                self.assertEqual(guarded["resume_state"], "skipped_role_fit")
        runtime.actions.read_conversation.assert_not_called()
        runtime.actions.tap_inline_attachment_consent.assert_not_called()
        runtime.actions.tap_chat_shortcut.assert_not_called()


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
        # 旧决定缺 role_fit 时仅 interested 放行；人工原因仍需显式 matched 才不跳过。
        self.assertFalse(unread_graph._skip_top_actions({"intent": "interested"}))
        self.assertTrue(unread_graph._skip_top_actions({
            "intent": "needs_human", "response_mode": "human_review",
            "human_reason_codes": ["attachment_action_requires_todo"],
        }))
        self.assertTrue(unread_graph._skip_top_actions({
            "intent": "declined", "role_fit": "matched",
            "human_reason_codes": ["other_review_required"],
        }))
        self.assertTrue(unread_graph._skip_top_actions({
            "intent": "rejected", "role_fit": "matched",
            "human_reason_codes": [],
        }))
        base_review = {
            "intent": "needs_human", "role_fit": "matched",
            "response_mode": "human_review", "skip_top_actions": False,
        }
        for mode in ("human_review", "none"):
            for reason_codes in (
                ["attachment_action_requires_todo"],
                ["contact_exchange_requires_todo"],
                ["attachment_action_requires_todo", "contact_exchange_requires_todo"],
            ):
                with self.subTest(response_mode=mode, reason_codes=reason_codes):
                    self.assertFalse(unread_graph._skip_top_actions({
                        **base_review, "response_mode": mode,
                        "human_reason_codes": reason_codes,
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
              "response_mode": "none", "skip_top_actions": False,
              "action_confirmation_pending": True}, True),
            ({"intent": "needs_human", "role_fit": "matched",
              "response_mode": "human_review", "skip_top_actions": False,
              "action_confirmation_pending": False}, False),
            ({"intent": "needs_human", "role_fit": "matched",
              "response_mode": "draft", "skip_top_actions": False,
              "action_confirmation_pending": True}, False),
            ({"intent": "needs_human", "role_fit": "uncertain",
              "response_mode": "human_review", "skip_top_actions": False,
              "action_confirmation_pending": True}, False),
            ({"intent": "interested", "role_fit": "uncertain",
              "skip_top_actions": False}, False),
            ({"intent": "interested", "role_fit": "mismatch",
              "skip_top_actions": False}, False),
            ({"intent": "interested", "role_fit": None,
              "skip_top_actions": False}, True),
            ({"intent": "declined", "role_fit": "matched",
              "skip_top_actions": False}, False),
            ({"intent": "rejected", "role_fit": "matched",
              "skip_top_actions": False}, False),
            ({"intent": "interested", "role_fit": "matched",
              "skip_top_actions": True}, False),
        )
        for state_fields, expected in cases:
            with self.subTest(state=state_fields):
                self.assertIs(_top_actions_allowed(state_fields), expected)
                route_state = {"decision_saved": True, **state_fields}
                if state_fields.get("intent") == "rejected":
                    self.assertEqual(
                        unread_graph._route_after_decide(route_state),
                        "rejected_delete",
                    )
                else:
                    self.assertEqual(
                        unread_graph._route_after_decide(route_state),
                        "review_top_entries" if expected else "reply",
                    )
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

    def test_human_review_reply_rejects_truncated_leadin_and_preserves_safe_holding(self):
        """human_review/等待话术发送前拒绝残句与违规文本，完整安全文案和披露去重保持。"""

        holding_parameters = {
            "intent": "needs_human", "response_mode": "human_review",
            "human_reason_codes": ["other_review_required"],
        }
        disclosed_reply = "合成披露身份。我会先核实相关信息，暂不作承诺。"
        disclosed_fallback = "我会先核实相关信息，暂不作承诺"
        scenarios = (
            ("truncated_disclosed", "我先说明一下：", "disclosed", disclosed_fallback),
            ("truncated_not_disclosed", "我先说明一下：", "not_disclosed", disclosed_reply),
            ("truncated_unknown_with_disclosure", "我先说明一下：合成披露身份", "unknown", disclosed_reply),
            ("complete_holding_disclosed", "感谢您的消息。合成披露身份", "disclosed", "感谢您的消息"),
            ("complete_holding_not_disclosed", "感谢您的消息。合成披露身份", "not_disclosed", "感谢您的消息。合成披露身份"),
            ("commitment_disclosed", "我马上回复您。合成披露身份", "disclosed", disclosed_fallback),
            ("overlong_disclosed", f"{'好的' * 70}合成披露身份", "disclosed", disclosed_fallback),
        )
        for name, previous_text, disclosure_status, expected in scenarios:
            with self.subTest(case=name):
                runtime, result, sent, _ = self._reply(
                    authorize_replies=True,
                    disclosure_status=disclosure_status,
                    previous_reply_text=previous_text,
                    previous_parameters=holding_parameters,
                )
                self.assertEqual(result["reply_state"], "sent")
                self.assertEqual(sent, [expected])
                if name.startswith("truncated") or name in {
                    "commitment_disclosed", "overlong_disclosed",
                }:
                    self.assertNotEqual(sent, [previous_text])
                self.assertEqual(result["response_mode"], "human_review")
                self.assertNotIn("我先说明一下", expected)
                self.assertNotIn("马上", expected)
                self.assertNotIn("回复您", expected)
                self.assertFalse(expected.endswith((
                    ":", "：", ",", "，", "...", "…", "——", "-",
                )))
                if "暂不作承诺" in expected:
                    self.assertIn("我会先核实相关信息", expected)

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

    def test_contact_only_confirmation_does_not_claim_resume_sent(self):
        """纯联系方式原因码只发联系确认句，不声称简历已发送。"""

        runtime, result, sent, _ = self._reply(
            authorize_replies=True,
            action_confirmation_pending=True,
            action_states={"wechat_state": "performed"}, top_authorized=True,
            previous_reply_text=None,
            previous_parameters={
                "intent": "needs_human", "response_mode": "human_review",
                "human_reason_codes": ["contact_exchange_requires_todo"],
                "missing_fact_keys": [], "used_fact_keys": [],
            },
        )

        self.assertEqual(sent, [unread_graph.CONTACT_EXCHANGE_CONFIRMATION])
        self.assertEqual(result["reply_state"], "sent")
        self.assertNotIn("简历", sent[0])
        self.assertNotIn("已发送", sent[0])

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


class HoldingAttachmentRecoveryTests(unittest.TestCase):
    """验证已发送 holding 的 matched 纯附件分支恢复、审计保留与幂等边界。"""

    CONVERSATION_KEY = "boss:contact:synthetic-holding-recovery"
    MESSAGE_KEY = "synthetic-holding-in"
    HOLDING_TEXT = "合成通用 holding 文本"
    CONFIRMATION = unread_graph.ATTACHMENT_CONTACT_CONFIRMATION
    INBOUND_TEXT = "我想要一份您的附件简历，您是否同意"

    def _database(
        self, *, path=None, role_fit="matched",
        reason_codes=("attachment_action_requires_todo",),
        response_mode="human_review", intent="needs_human", followup=True,
        followup_reason_codes=None,
    ):
        """建立旧 holding 现场与待办；返回连接、上下文与旧记录主键。"""

        connection = (
            initialized_db(Path(path)) if path is not None else open_db(":memory:")
        )
        self.addCleanup(connection.close)
        now = "2026-12-27T10:00:00+08:00"
        current_op = "op-holding-recovery"
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name="合成联系人", company="合成公司", position="合成职位",
            ))
            for operation_id in ("op-holding-old", current_op):
                insert_model(connection, OperationRecord(
                    operation_id=operation_id, platform="boss",
                    workflow_id=records.HR_WORKFLOW_ID, started_at=now,
                ))
            insert_model(connection, HRMessage(
                message_key=self.MESSAGE_KEY,
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                direction="inbound", message_type="text", content=self.INBOUND_TEXT,
                classification="unread_hr_evidence_v1",
                reason_code="unread_inbound_message_evidence", observed_at=now,
            ))
            insert_model(connection, HRMessage(
                message_key="synthetic-out-holding",
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                direction="outbound", message_type="text", content=self.HOLDING_TEXT,
                classification="new_outbound_verified",
                reason_code="unread_hr_reply_verified",
                observed_at="2026-12-27T10:01:00+08:00",
            ))
            parameters = {
                "message_key": self.MESSAGE_KEY,
                "intent": intent,
                "response_mode": response_mode,
                "role_fit": role_fit,
                "human_reason_codes": list(reason_codes),
                "sub_intents": ["attachment"],
                "evidence_message_keys": [self.MESSAGE_KEY],
                "used_fact_keys": [], "missing_fact_keys": [],
                "skip_top_actions": True,
                "todo_required": True,
                "context_digest": "stale-digest",
            }
            old_decision_id = int(insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-holding-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="hr_decision", subject_type="message",
                subject_key=self.MESSAGE_KEY,
                decision_value=json.dumps({
                    "version": 1, "state": "recorded", "decision_id": "old",
                    "intent": intent, "authorized": True,
                    "parameters": parameters,
                    "reason": "hr_intent_and_reply_strategy",
                    "reply_text": self.HOLDING_TEXT,
                }, ensure_ascii=False, separators=(",", ":")),
                authorized=True, authorization_source="policy_default",
                authorization_note="synthetic", action_taken=1,
                action_result="performed", created_at=now, updated_at=now,
            )))
            reply_id = int(insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-holding-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="hr_reply", subject_type="message",
                subject_key=self.MESSAGE_KEY,
                decision_value=json.dumps({
                    "version": 1, "state": "sent",
                    "hr_decision_id": old_decision_id,
                    "snippet_sha256": sha256(
                        self.INBOUND_TEXT.encode("utf-8")).hexdigest(),
                    "reply_text": self.HOLDING_TEXT,
                    "outbound_message_key": "synthetic-out-holding",
                }, ensure_ascii=False, separators=(",", ":")),
                authorized=True, authorization_source="policy_default",
                authorization_note="synthetic", action_taken=1,
                action_result="performed", created_at=now, updated_at=now,
            )))
            followup_id = None
            if followup:
                followup_id = int(insert_model(connection, WorkflowDecisionRecord(
                    operation_id="op-holding-old", workflow_id=records.HR_WORKFLOW_ID,
                    decision_type="hr_followup", subject_type="message",
                    subject_key=self.MESSAGE_KEY,
                    decision_value=json.dumps({
                        "version": 1, "state": "pending",
                        "message_key": self.MESSAGE_KEY,
                        "original_question": self.INBOUND_TEXT,
                        "evidence": [{"message_key": self.MESSAGE_KEY}],
                        "intent": intent, "sub_intents": ["attachment"],
                        "reason_codes": list(
                            followup_reason_codes or reason_codes),
                        "missing_fact_keys": [], "suggested_reply": None,
                    }, ensure_ascii=False, separators=(",", ":")),
                    authorized=False, authorization_source="none",
                    authorization_note="human_task_requires_review",
                    action_taken=False, action_result="pending",
                    created_at=now, updated_at=now,
                )))
        ctx = RunContext(connection, current_op, 120)
        return connection, ctx, old_decision_id, reply_id, followup_id

    def _insert_graph_action_row(
        self, connection, ctx, action_type, state, *, scope=None,
    ):
        """直接写入合成回复图动作行，模拟旧租约或新作用域租约。"""

        payload = {
            "version": 1, "state": state, "action_type": action_type,
            "subject_type": "message", "subject_key": self.MESSAGE_KEY,
            "payload": {}, "transitions": [],
        }
        if scope is not None:
            payload["scope"] = scope
        with transaction(connection):
            return int(insert_model(connection, WorkflowDecisionRecord(
                operation_id=ctx.operation_id, workflow_id=records.HR_WORKFLOW_ID,
                decision_type="graph_action", subject_type="message",
                subject_key=self.MESSAGE_KEY,
                decision_value=json.dumps(
                    payload, ensure_ascii=False, separators=(",", ":")),
                authorized=False, authorization_source="none",
                authorization_note="graph_action_reserved",
                action_taken=int(state == "performed"),
                action_result=(
                    state if state in {"performed", "unknown", "not_performed"}
                    else "pending"
                ),
                created_at="2026-12-27T10:00:30+08:00",
                updated_at="2026-12-27T10:00:30+08:00",
            )))

    def _confirmation_parameters(self, connection, base_decision_id, base_reply_id, followup_id, **extra):
        """基于旧 holding 决定构造新的恢复/确认决定参数。"""

        row = connection.execute(
            "SELECT decision_value FROM workflow_decisions WHERE id = ?",
            (base_decision_id,),
        ).fetchone()
        parameters = dict(json.loads(row["decision_value"])["parameters"])
        parameters.update({
            "skip_top_actions": False,
            "action_confirmation_pending": True,
            "holding_recovery": True,
            "holding_recovery_decision_id": base_decision_id,
            "holding_recovery_reply_decision_id": base_reply_id,
            "holding_recovery_followup_ids": [followup_id],
            "intent": "interested",
            "response_mode": "draft",
            "human_reason_codes": [],
            "missing_fact_keys": [],
            "used_fact_keys": [],
            "todo_required": False,
        })
        parameters.update(extra)
        return parameters

    def _save_confirmation_decision(
        self, connection, ctx, base_decision_id, base_reply_id, followup_id,
        *, reply_text=True, **extra,
    ):
        """保存一条合成恢复/固定确认句决定并返回主键。"""

        parameters = self._confirmation_parameters(
            connection, base_decision_id, base_reply_id, followup_id, **extra)
        return records.save_hr_decision(
            ctx, self.MESSAGE_KEY,
            HRWorkflowDecision(
                action="send_text" if reply_text else "record_decision",
                authorized=True,
                parameters={"message_key": self.MESSAGE_KEY, **parameters},
                reason="hr_intent_and_reply_strategy",
            ),
            self.CONFIRMATION if reply_text else None,
        )

    def _write_fake_confirmation(
        self, connection, ctx, base_decision_id, base_reply_id, followup_id,
        *, outbound_key="boss:unread:outbound:synthetic-fake-confirmation",
    ):
        """按旧复用租约路径写入假已发送确认记录与已结案待办。"""

        decision_id = self._save_confirmation_decision(
            connection, ctx, base_decision_id, base_reply_id, followup_id)
        reply_id, reserved = records.reserve_hr_reply(
            ctx, self.MESSAGE_KEY, decision_id, allow_holding_recovery=True)
        self.assertTrue(reserved)
        outbound = HRMessage(
            message_key=outbound_key,
            conversation_key=self.CONVERSATION_KEY, platform="boss",
            direction="outbound", message_type="text", content=self.CONFIRMATION,
            classification="new_outbound_verified",
            reason_code="unread_hr_reply_verified",
            observed_at="2026-12-27T10:02:00+08:00",
        )
        records.record_hr_reply_result(
            ctx, reply_id, "sent", outbound_message=outbound)
        records.reconcile_pending_followups_after_outbound(
            ctx, conversation_key=self.CONVERSATION_KEY,
            outbound_message_key=outbound_key,
            outbound_observed_at=outbound.observed_at,
        )
        return decision_id, reply_id

    def _insert_capture_row(self, connection, ctx, capture_key):
        """写入回复节点所需的最小合成采集快照。"""

        with transaction(connection):
            insert_model(connection, WorkflowDecisionRecord(
                operation_id=ctx.operation_id, workflow_id=records.HR_WORKFLOW_ID,
                decision_type="hr_capture", subject_type="capture",
                subject_key=capture_key,
                decision_value=json.dumps({
                    "version": 1, "state": "captured", "complete": True,
                    "conversation_key": self.CONVERSATION_KEY,
                    "target_message_key": self.MESSAGE_KEY,
                    "messages": [], "history_messages": [],
                }, ensure_ascii=False, separators=(",", ":")),
                authorized=False, authorization_source="none",
                authorization_note="synthetic_capture", action_taken=False,
                action_result="complete", created_at="2026-12-27T10:03:00+08:00",
                updated_at="2026-12-27T10:03:00+08:00",
            ))

    def _disclosed_confirmation_runtime(self, ctx, *, send_text):
        """装配回复节点运行时，使旧 holding 历史视为已披露固定确认句。"""

        connection = ctx.connection
        with transaction(connection):
            connection.execute(
                """UPDATE hr_messages SET content = ?
                   WHERE message_key = 'synthetic-out-holding'""",
                (self.HOLDING_TEXT + " 合成披露身份",),
            )
        runtime = _visual_runtime()
        runtime.ctx = ctx
        runtime.authorize_replies = True
        runtime.profile = SimpleNamespace(
            identity=SimpleNamespace(disclosure="合成披露身份"),
        )
        runtime.actions = SimpleNamespace(
            read_conversation=lambda **_kwargs: (_ for _ in ()).throw(
                AssertionError("reply recovery must not reread conversation")),
            send_text=send_text,
        )
        return runtime

    def test_pending_recovery_requires_matched_pure_attachment_branch_and_pending_followup(self):
        """只有 matched 纯附件/联系方式旧 holding + 同键纯原因 pending 待办可恢复。"""

        connection, _ctx, old_id, reply_id, followup_id = self._database()
        recovery = records.pending_attachment_holding_recovery(
            connection, self.MESSAGE_KEY)
        self.assertIsNotNone(recovery)
        self.assertEqual(recovery["previous_decision_id"], old_id)
        self.assertEqual(recovery["reply_decision_id"], reply_id)
        self.assertEqual(recovery["followup_ids"], (followup_id,))
        self.assertEqual(recovery["parameters"]["role_fit"], "matched")

        for kwargs in (
            {"role_fit": "uncertain"},
            {"reason_codes": (
                "attachment_action_requires_todo", "salary_requires_human")},
            {"response_mode": "draft"},
            {"intent": "interested"},
            {"followup": False},
            {"followup_reason_codes": ("unknown_action",)},
        ):
            with self.subTest(case=kwargs):
                connection, *_ = self._database(**kwargs)
                self.assertIsNone(records.pending_attachment_holding_recovery(
                    connection, self.MESSAGE_KEY))

    def test_decision_result_recovers_only_for_explicit_target(self):
        """显式目标把旧 matched holding 转成可执行顶部动作/固定句的恢复决定。"""

        connection, ctx, old_id, reply_id, followup_id = self._database()
        runtime = _visual_runtime()
        runtime.ctx = ctx
        node = unread_graph._UnreadGraphNodes(runtime)
        capture = {
            "result": "performed",
            "inbound_keys": [self.MESSAGE_KEY],
            "conversation_key": self.CONVERSATION_KEY,
            "target_message_key": self.MESSAGE_KEY,
            "messages": [], "history_messages": [],
            "scope": "current_viewport", "latest_tail_visible": True,
            "missing_or_truncated": [],
        }

        result = node._decision_result(
            ctx, capture, ConversationRef(contact="合成联系人", company="合成公司"),
            explicit_target=True,
        )
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result.get("already_answered"))
        scratch = runtime.get_scratch(result["result_handle"])
        parameters = scratch["parameters"]
        self.assertTrue(parameters["holding_recovery"])
        self.assertTrue(parameters["action_confirmation_pending"])
        self.assertFalse(parameters["skip_top_actions"])
        self.assertEqual(parameters["role_fit"], "matched")
        self.assertEqual(parameters["response_mode"], "human_review")
        self.assertEqual(parameters["holding_recovery_decision_id"], old_id)
        self.assertEqual(parameters["holding_recovery_reply_decision_id"], reply_id)
        self.assertEqual(
            parameters["holding_recovery_followup_ids"], [followup_id])
        self.assertIsNone(scratch["reply_text"])

        for explicit, capture_or_none in ((False, capture), (True, None)):
            with self.subTest(explicit=explicit, capture=capture_or_none is None):
                target_ctx = ctx
                if capture_or_none is None:
                    connection_bad, target_ctx, *_ = self._database(
                        reason_codes=(
                            "attachment_action_requires_todo",
                            "interview_requires_human",
                        ))
                answer = node._decision_result(
                    target_ctx, capture_or_none or capture,
                    ConversationRef(contact="合成联系人", company="合成公司"),
                    explicit_target=explicit,
                )
                self.assertTrue(answer.get("already_answered"), answer)

    def test_persist_holding_recovery_routes_to_top_actions_without_duplicate_followup(self):
        """恢复决定保持顶部动作门控为真且不再创建重复人工待办。"""

        connection, ctx, *_ = self._database()
        runtime = _FakeUnreadRuntime()
        runtime.ctx = ctx
        parameters = {
            "response_mode": "human_review", "intent": "needs_human",
            "role_fit": "matched", "skip_top_actions": False,
            "action_confirmation_pending": True, "holding_recovery": True,
            "human_reason_codes": ["attachment_action_requires_todo"],
            "missing_fact_keys": [], "used_fact_keys": [],
        }
        runtime.scratch["handle-recovery"] = {
            "message_key": self.MESSAGE_KEY, "parameters": parameters,
            "reply_text": None, "decision_text": None, "mode": "human_review",
        }
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {
            "hr_decision_result": {"result_handle": "handle-recovery"},
            "target": {"contact": "合成联系人", "company": "合成公司"},
            "conversation_key": self.CONVERSATION_KEY,
            "top_authorized": True,
        }
        with patch.object(unread_graph.records, "save_hr_decision", return_value=None), \
                patch.object(unread_graph.records, "save_hr_followup") as save_followup:
            result = node._persist_decision(state, ctx, {"result": "performed"})
        self.assertTrue(result["decision_saved"])
        self.assertTrue(result["holding_recovery"])
        self.assertTrue(result["action_confirmation_pending"])
        self.assertFalse(result["skip_top_actions"])
        save_followup.assert_not_called()
        from workflows.boss.unread.helpers import _top_actions_allowed
        self.assertTrue(_top_actions_allowed({**state, **result}))
        self.assertEqual(
            unread_graph._route_after_decide({**state, **result}),
            "review_top_entries",
        )

    def test_reply_sends_fixed_confirmation_once_after_holding_recovery(self):
        """恢复路径发送固定确认句并透传允许追加确认预留标记。"""

        runtime, result, sent, _ = run_reply_node(
            authorize_replies=True,
            action_confirmation_pending=True,
            holding_recovery=True,
            action_states={"resume_state": "performed"},
            top_authorized=True,
            disclosure_status="disclosed",
            previous_reply_text=None,
            previous_parameters={
                "intent": "needs_human", "response_mode": "human_review",
                "human_reason_codes": ["attachment_action_requires_todo"],
                "holding_recovery": True,
            },
        )
        self.assertEqual(sent, [self.CONFIRMATION])
        self.assertEqual(result["reply_state"], "sent")
        self.assertTrue(
            runtime.reserve_reply.call_args.kwargs["allow_holding_recovery"])
        runtime.reconcile_followups.assert_called_once()

    def test_reserve_confirmation_allows_one_holding_recovery_and_keeps_history(self):
        """允许在唯一旧 holding 后追加一次确认回复；保留两段出站审计并拒绝再次预留。"""

        connection, ctx, old_decision_id, old_reply_id, followup_id = self._database()
        recovery = records.pending_attachment_holding_recovery(
            connection, self.MESSAGE_KEY)
        parameters = {
            **recovery["parameters"],
            "skip_top_actions": False,
            "action_confirmation_pending": True,
            "holding_recovery": True,
            "intent": "interested", "response_mode": "draft",
            "human_reason_codes": [], "missing_fact_keys": [], "used_fact_keys": [],
        }
        decision_id = records.save_hr_decision(
            ctx, self.MESSAGE_KEY,
            HRWorkflowDecision(
                action="send_text", authorized=True,
                parameters={"message_key": self.MESSAGE_KEY, **parameters},
                reason="hr_intent_and_reply_strategy",
            ),
            self.CONFIRMATION,
        )
        with self.assertRaises(records.RecordError) as blocked:
            records.reserve_hr_reply(ctx, self.MESSAGE_KEY, decision_id)
        self.assertEqual(blocked.exception.reason, "hr_reply_snippet_unresolved")
        reply_id, reserved = records.reserve_hr_reply(
            ctx, self.MESSAGE_KEY, decision_id, allow_holding_recovery=True)
        self.assertTrue(reserved)
        outbound = HRMessage(
            message_key="synthetic-out-confirmation",
            conversation_key=self.CONVERSATION_KEY, platform="boss",
            direction="outbound", message_type="text", content=self.CONFIRMATION,
            classification="new_outbound_verified",
            reason_code="unread_hr_reply_verified",
            observed_at="2026-12-27T10:02:00+08:00",
        )
        records.record_hr_reply_result(
            ctx, reply_id, "sent", outbound_message=outbound)
        with transaction(connection):
            insert_model(connection, WorkflowDecisionRecord(
                operation_id=ctx.operation_id, workflow_id=records.HR_WORKFLOW_ID,
                decision_type="graph_action", subject_type="message",
                subject_key=self.MESSAGE_KEY,
                decision_value=json.dumps({
                    "version": 1, "state": "performed",
                    "action_type": "unread_reply_send", "subject_type": "message",
                    "subject_key": self.MESSAGE_KEY, "payload": {},
                    "scope": records.holding_recovery_reply_scope(reply_id),
                    "transitions": [],
                }, ensure_ascii=False, separators=(",", ":")),
                authorized=False, authorization_source="none",
                authorization_note="graph_action_reserved", action_taken=1,
                action_result="performed", created_at="2026-12-27T10:02:00+08:00",
                updated_at="2026-12-27T10:02:00+08:00",
            ))
        closed = records.reconcile_pending_followups_after_outbound(
            ctx,
            conversation_key=self.CONVERSATION_KEY,
            outbound_message_key=outbound.message_key,
            outbound_observed_at=outbound.observed_at,
        )
        self.assertEqual(closed, 1)
        reply_rows = connection.execute(
            """SELECT id, action_result, decision_value FROM workflow_decisions
               WHERE decision_type = 'hr_reply' AND subject_key = ?
               ORDER BY id""",
            (self.MESSAGE_KEY,),
        ).fetchall()
        self.assertEqual([row["action_result"] for row in reply_rows],
                         ["performed", "performed"])
        self.assertEqual(int(reply_rows[0]["id"]), old_reply_id)
        reply_texts = [json.loads(row["decision_value"])["reply_text"]
                       for row in reply_rows]
        self.assertEqual(reply_texts, [self.HOLDING_TEXT, self.CONFIRMATION])
        outbound_rows = connection.execute(
            """SELECT message_key, content FROM hr_messages
               WHERE direction = 'outbound' ORDER BY id""",
        ).fetchall()
        self.assertEqual(
            [row["content"] for row in outbound_rows],
            [self.HOLDING_TEXT, self.CONFIRMATION],
        )
        followup = connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?",
            (followup_id,),
        ).fetchone()
        self.assertEqual(followup["action_result"], "answered")
        self.assertIsNone(records.pending_attachment_holding_recovery(
            connection, self.MESSAGE_KEY))

        # 下一次再构造恢复确认决定时，帮助函数与预留均拒绝重复追加。
        second_decision = records.save_hr_decision(
            ctx, self.MESSAGE_KEY,
            HRWorkflowDecision(
                action="send_text", authorized=True,
                parameters={"message_key": self.MESSAGE_KEY, **parameters},
                reason="hr_intent_and_reply_strategy",
            ),
            self.CONFIRMATION,
        )
        with self.assertRaises(records.RecordError) as duplicate:
            records.reserve_hr_reply(
                ctx, self.MESSAGE_KEY, second_decision,
                allow_holding_recovery=True,
            )
        self.assertEqual(duplicate.exception.reason, "hr_reply_snippet_unresolved")


    def test_unverified_confirmation_is_repaired_idempotently_and_blocks_duplicate_resend(self):
        """假确认回复被失效并删除假出站，重开待办后只允许再预留一次真实确认。"""

        connection, ctx, old_decision_id, old_reply_id, followup_id = self._database()
        self._insert_graph_action_row(connection, ctx, "unread_reply_input", "performed")
        self._insert_graph_action_row(connection, ctx, "unread_reply_send", "performed")
        fake_key = "boss:unread:outbound:synthetic-fake-confirmation"
        _fake_decision_id, fake_reply_id = self._write_fake_confirmation(
            connection, ctx, old_decision_id, old_reply_id, followup_id,
            outbound_key=fake_key,
        )

        recovery = records.pending_attachment_holding_recovery(
            connection, self.MESSAGE_KEY)
        self.assertIsNotNone(recovery)
        self.assertEqual(recovery["state"], "unverified_confirmation")
        self.assertEqual(recovery["reply_decision_id"], old_reply_id)
        self.assertEqual(recovery["previous_decision_id"], old_decision_id)
        self.assertEqual(recovery["invalid_confirmation_reply_id"], fake_reply_id)
        self.assertEqual(recovery["invalid_outbound_message_key"], fake_key)
        self.assertEqual(recovery["reopen_followup_ids"], (followup_id,))
        self.assertEqual(recovery["followup_ids"], (followup_id,))

        # 准备修复前，即使带 allow_holding_recovery 也因假记录仍为 performed 而拒绝。
        blocked_decision = self._save_confirmation_decision(
            connection, ctx, old_decision_id, old_reply_id, followup_id,
            context_digest="synthetic-recovery-before-repair",
        )
        with self.assertRaises(records.RecordError) as blocked:
            records.reserve_hr_reply(
                ctx, self.MESSAGE_KEY, blocked_decision,
                allow_holding_recovery=True,
            )
        self.assertEqual(blocked.exception.reason, "hr_reply_snippet_unresolved")

        prepared = records.prepare_attachment_holding_recovery(ctx, self.MESSAGE_KEY)
        self.assertIsNotNone(prepared)
        self.assertEqual(prepared["state"], "pending_followup")
        self.assertIsNone(prepared["invalid_confirmation_reply_id"])
        self.assertEqual(prepared["followup_ids"], (followup_id,))
        self.assertEqual(prepared["reopen_followup_ids"], ())
        fake_row = connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (fake_reply_id,),
        ).fetchone()
        self.assertEqual(fake_row["action_result"], "not_performed")
        fake_payload = json.loads(fake_row["decision_value"])
        self.assertEqual(fake_payload["state"], "not_performed")
        self.assertEqual(fake_payload["resolution"], "unverified_send_invalidated")
        self.assertNotIn("outbound_message_key", fake_payload)
        self.assertEqual(
            fake_payload["invalidated_outbound"]["message_key"], fake_key)
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE message_key = ?", (fake_key,),
        ).fetchone()[0], 0)
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE message_key = 'synthetic-out-holding'",
        ).fetchone()[0], 1)
        followup = connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (followup_id,),
        ).fetchone()
        self.assertEqual(followup["action_result"], "pending")
        followup_payload = json.loads(followup["decision_value"])
        self.assertEqual(followup_payload["state"], "pending")
        self.assertEqual(
            followup_payload["transitions"][-1]["reason"],
            "holding_recovery_invalidated_confirmation",
        )

        transitions_before = len(followup_payload["transitions"])
        prepared_again = records.prepare_attachment_holding_recovery(
            ctx, self.MESSAGE_KEY)
        self.assertEqual(prepared_again["state"], "pending_followup")
        followup_again = json.loads(connection.execute(
            "SELECT decision_value FROM workflow_decisions WHERE id = ?",
            (followup_id,),
        ).fetchone()[0])
        self.assertEqual(len(followup_again["transitions"]), transitions_before)

        new_decision = self._save_confirmation_decision(
            connection, ctx, old_decision_id, old_reply_id, followup_id,
            context_digest="synthetic-recovery-after-repair",
        )
        new_reply_id, reserved = records.reserve_hr_reply(
            ctx, self.MESSAGE_KEY, new_decision, allow_holding_recovery=True)
        self.assertTrue(reserved)
        self.assertNotEqual(new_reply_id, fake_reply_id)
        new_outbound_key = "boss:unread:outbound:synthetic-real-confirmation"
        self._insert_graph_action_row(
            connection, ctx, "unread_reply_send", "performed",
            scope=records.holding_recovery_reply_scope(new_reply_id),
        )
        records.record_hr_reply_result(
            ctx, new_reply_id, "sent", outbound_message=HRMessage(
                message_key=new_outbound_key,
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                direction="outbound", message_type="text",
                content=self.CONFIRMATION, classification="new_outbound_verified",
                reason_code="unread_hr_reply_verified",
                observed_at="2026-12-27T10:04:00+08:00",
            ),
        )
        records.reconcile_pending_followups_after_outbound(
            ctx, conversation_key=self.CONVERSATION_KEY,
            outbound_message_key=new_outbound_key,
            outbound_observed_at="2026-12-27T10:04:00+08:00",
        )
        self.assertIsNone(records.pending_attachment_holding_recovery(
            connection, self.MESSAGE_KEY))
        with self.assertRaises(records.RecordError) as duplicate:
            records.reserve_hr_reply(
                ctx, self.MESSAGE_KEY,
                self._save_confirmation_decision(
                    connection, ctx, old_decision_id, old_reply_id, followup_id,
                    context_digest="synthetic-recovery-duplicate",
                ),
                allow_holding_recovery=True,
            )
        self.assertEqual(duplicate.exception.reason, "hr_reply_snippet_unresolved")

    def test_misclosed_answered_followup_recovers_only_when_closed_by_holding_reconcile(self):
        """已答对账误结案的待办可重开；真实回复/人工结案仍拒绝恢复。"""

        connection, ctx, old_decision_id, old_reply_id, followup_id = self._database()
        records.reconcile_pending_followups_after_outbound(
            ctx, conversation_key=self.CONVERSATION_KEY,
            outbound_message_key="synthetic-out-holding",
            outbound_observed_at="2026-12-27T10:01:00+08:00",
        )
        recovery = records.pending_attachment_holding_recovery(
            connection, self.MESSAGE_KEY)
        self.assertIsNotNone(recovery)
        self.assertEqual(recovery["state"], "misclosed_followup")
        self.assertEqual(recovery["reply_decision_id"], old_reply_id)
        self.assertEqual(recovery["previous_decision_id"], old_decision_id)
        self.assertEqual(recovery["reopen_followup_ids"], (followup_id,))
        self.assertEqual(recovery["followup_ids"], (followup_id,))
        prepared = records.prepare_attachment_holding_recovery(ctx, self.MESSAGE_KEY)
        self.assertEqual(prepared["state"], "pending_followup")
        self.assertEqual(prepared["reopen_followup_ids"], ())
        followup = connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (followup_id,),
        ).fetchone()
        self.assertEqual(followup["action_result"], "pending")
        self.assertEqual(
            json.loads(followup["decision_value"])["transitions"][-1]["reason"],
            "holding_recovery_reopened_misclosed_followup",
        )

        connection2, ctx2, _, _, followup_id2 = self._database()
        with transaction(connection2):
            row = connection2.execute(
                "SELECT decision_value FROM workflow_decisions WHERE id = ?",
                (followup_id2,),
            ).fetchone()
            payload = json.loads(row["decision_value"])
            payload["state"] = "answered"
            payload["transitions"] = [{
                "from": "pending", "to": "answered",
                "at": "2026-12-27T10:05:00+08:00",
                "reply_decision_id": 999,
                "outbound_message_key": "synthetic-real-reply",
            }]
            connection2.execute(
                """UPDATE workflow_decisions SET action_result = 'answered',
                     decision_value = ? WHERE id = ?""",
                (json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                 followup_id2),
            )
        self.assertIsNone(records.pending_attachment_holding_recovery(
            connection2, self.MESSAGE_KEY))
        self.assertIsNone(records.prepare_attachment_holding_recovery(
            ctx2, self.MESSAGE_KEY))
        self.assertEqual(connection2.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?",
            (followup_id2,),
        ).fetchone()[0], "answered")

    def test_reply_node_uses_new_scoped_lease_when_old_holding_send_was_performed(self):
        """旧 holding 发送租约 performed 时，新确认仍真实输入发送并写入新出站与租约。"""

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        connection, ctx, old_decision_id, old_reply_id, followup_id = self._database(
            path=Path(temp.name) / "business.sqlite")
        old_input_id = self._insert_graph_action_row(
            connection, ctx, "unread_reply_input", "performed")
        old_send_id = self._insert_graph_action_row(
            connection, ctx, "unread_reply_send", "performed")
        self._save_confirmation_decision(
            connection, ctx, old_decision_id, old_reply_id, followup_id)
        capture_key = "synthetic-holding-recovery-capture"
        self._insert_capture_row(connection, ctx, capture_key)
        sent = []

        def send_text(ref, text, **kwargs):
            """合成真实发送：触达输入核验回调并返回唯一新增出站。"""

            sent.append(text)
            verify = kwargs.get("on_input_verified")
            if verify is not None and not verify():
                raise AssertionError("synthetic input verification rejected")
            return SimpleNamespace(
                status="performed", new_outbound_messages=1, reason=None,
                input_method_restore="restored",
                page=PageState(PageKind.CHAT), ui_xml="<hierarchy/>",
            )

        runtime = self._disclosed_confirmation_runtime(ctx, send_text=send_text)
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {
            "target": dict(_SYNTHETIC_TARGET),
            "target_message_key": self.MESSAGE_KEY,
            "conversation_key": self.CONVERSATION_KEY,
            "capture_key": capture_key,
            "action_confirmation_pending": True,
            "holding_recovery": True,
            "top_authorized": True,
            "intent": "needs_human",
            "response_mode": "human_review",
        }
        result = node.reply(state)
        self.assertEqual(result.get("reply_state"), "sent", result)
        self.assertEqual(sent, [self.CONFIRMATION])
        latest_reply = records.latest_hr_reply(connection, self.MESSAGE_KEY)
        self.assertEqual(latest_reply["action_result"], "performed")
        new_reply_id = int(latest_reply["id"])
        self.assertGreater(new_reply_id, old_send_id)
        new_scope = records.holding_recovery_reply_scope(new_reply_id)
        scoped = {}
        for row in connection.execute(
            """SELECT id, decision_value, action_result FROM workflow_decisions
               WHERE decision_type = 'graph_action' AND subject_type = 'message'
                 AND subject_key = ? ORDER BY id""",
            (self.MESSAGE_KEY,),
        ).fetchall():
            payload = json.loads(row["decision_value"])
            if payload.get("scope") == new_scope:
                scoped[(int(row["id"]), payload.get("action_type"))] = (
                    payload.get("state"), row["action_result"])
        self.assertEqual(
            [(action_type, values) for (_, action_type), values in sorted(scoped.items())],
            [
                ("unread_reply_input", ("performed", "performed")),
                ("unread_reply_send", ("performed", "performed")),
            ],
        )
        self.assertTrue(all(action_id > new_reply_id for action_id, _ in scoped))
        for old_id in (old_input_id, old_send_id):
            row = connection.execute(
                "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                (old_id,),
            ).fetchone()
            self.assertEqual(row["action_result"], "performed")
            self.assertNotIn("scope", json.loads(row["decision_value"]))
        outbound_rows = connection.execute(
            """SELECT message_key, content FROM hr_messages
               WHERE direction = 'outbound' ORDER BY id""",
        ).fetchall()
        self.assertEqual(
            [row["content"] for row in outbound_rows],
            [self.HOLDING_TEXT + " 合成披露身份", self.CONFIRMATION],
        )
        self.assertNotEqual(
            outbound_rows[0]["message_key"], outbound_rows[1]["message_key"])
        self.assertEqual(
            outbound_rows[1]["message_key"],
            latest_reply["payload"]["outbound_message_key"],
        )
        self.assertEqual(connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?",
            (followup_id,),
        ).fetchone()[0], "answered")
        self.assertIsNone(records.pending_attachment_holding_recovery(
            connection, self.MESSAGE_KEY))

    def test_reply_node_unknown_scoped_send_reconciles_without_replay(self):
        """新作用域发送 unknown 时只读恢复，不重放发送也不写入假出站。"""

        connection, ctx, old_decision_id, old_reply_id, followup_id = self._database()
        self._insert_graph_action_row(connection, ctx, "unread_reply_send", "performed")
        confirmation_decision = self._save_confirmation_decision(
            connection, ctx, old_decision_id, old_reply_id, followup_id)
        reply_id, reserved = records.reserve_hr_reply(
            ctx, self.MESSAGE_KEY, confirmation_decision,
            allow_holding_recovery=True,
        )
        self.assertTrue(reserved)
        records.record_hr_reply_result(ctx, reply_id, "unknown")
        self._insert_graph_action_row(
            connection, ctx, "unread_reply_send", "unknown",
            scope=records.holding_recovery_reply_scope(reply_id),
        )
        replay_calls = []
        read_calls = []

        def read_conversation(**kwargs):
            """只读返回无可见消息，使发送恢复保持 unknown 而非放行。"""

            read_calls.append(kwargs)
            return SimpleNamespace(
                ref=ConversationRef(contact="合成联系人", company="合成公司"),
                messages=(),
            )

        def send_text(*_args, **_kwargs):
            replay_calls.append(1)
            raise AssertionError("unknown holding recovery send must not replay")

        runtime = _visual_runtime()
        runtime.ctx = ctx
        runtime.authorize_replies = True
        runtime.profile = SimpleNamespace(
            identity=SimpleNamespace(disclosure="合成披露身份"),
        )
        runtime.actions = SimpleNamespace(
            read_conversation=read_conversation, send_text=send_text,
        )
        node = unread_graph._UnreadGraphNodes(runtime)
        state = {
            "target": dict(_SYNTHETIC_TARGET),
            "target_message_key": self.MESSAGE_KEY,
            "conversation_key": self.CONVERSATION_KEY,
            "action_confirmation_pending": True,
            "holding_recovery": True,
            "top_authorized": True,
        }
        result = node.reply(state)
        self.assertEqual(result["reply_state"], "unknown")
        self.assertEqual(len(read_calls), 1)
        self.assertEqual(replay_calls, [])
        self.assertEqual(connection.execute(
            """SELECT COUNT(*) FROM workflow_decisions
               WHERE decision_type = 'hr_reply' AND subject_key = ?""",
            (self.MESSAGE_KEY,),
        ).fetchone()[0], 2)
        self.assertEqual(connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?",
            (reply_id,),
        ).fetchone()[0], "unknown")
        self.assertEqual(connection.execute(
            """SELECT COUNT(*) FROM hr_messages
               WHERE content = ? AND direction = 'outbound'""",
            (self.CONFIRMATION,),
        ).fetchone()[0], 0)

    def test_decision_result_fake_and_misclosed_recovery_remains_explicit_target_only(self):
        """假确认/误结案恢复只在显式目标生效，非显式扫描仍按已答跳过。"""

        connection, ctx, old_decision_id, old_reply_id, followup_id = self._database()
        _fake_decision_id, fake_reply_id = self._write_fake_confirmation(
            connection, ctx, old_decision_id, old_reply_id, followup_id)
        runtime = _visual_runtime()
        runtime.ctx = ctx
        node = unread_graph._UnreadGraphNodes(runtime)
        capture = {
            "result": "performed",
            "inbound_keys": [self.MESSAGE_KEY],
            "conversation_key": self.CONVERSATION_KEY,
            "target_message_key": self.MESSAGE_KEY,
            "messages": [], "history_messages": [],
            "scope": "current_viewport", "latest_tail_visible": True,
            "missing_or_truncated": [],
        }
        blocked = node._decision_result(
            ctx, capture, ConversationRef(contact="合成联系人", company="合成公司"),
            explicit_target=False,
        )
        self.assertTrue(blocked.get("already_answered"))
        recovered = node._decision_result(
            ctx, capture, ConversationRef(contact="合成联系人", company="合成公司"),
            explicit_target=True,
        )
        self.assertEqual(recovered["status"], "ok")
        self.assertFalse(recovered.get("already_answered"))
        parameters = runtime.get_scratch(recovered["result_handle"])["parameters"]
        self.assertTrue(parameters["holding_recovery"])
        self.assertEqual(
            parameters["holding_recovery_invalidated_reply_id"], fake_reply_id)
        self.assertEqual(
            parameters["holding_recovery_invalidated_outbound_message_key"],
            "boss:unread:outbound:synthetic-fake-confirmation",
        )
        self.assertEqual(
            parameters["holding_recovery_reopened_followup_ids"], [followup_id])
        self.assertEqual(
            parameters["holding_recovery_followup_ids"], [followup_id])
        persisted = node._persist_decision({
            "hr_decision_result": recovered,
            "target": dict(_SYNTHETIC_TARGET),
            "conversation_key": self.CONVERSATION_KEY,
            "top_authorized": True,
        }, ctx, capture)
        self.assertTrue(persisted["decision_saved"])
        self.assertTrue(persisted["holding_recovery"])
        self.assertEqual(connection.execute(
            """SELECT action_result FROM workflow_decisions WHERE id = ?""",
            (fake_reply_id,),
        ).fetchone()[0], "not_performed")
        self.assertEqual(connection.execute(
            """SELECT action_result FROM workflow_decisions WHERE id = ?""",
            (followup_id,),
        ).fetchone()[0], "pending")

    def test_scoped_graph_action_reservation_isolated_from_legacy_and_async_duplicate(self):
        """同消息键旧租约与新作用域租约并存；同作用域并发预留只返回观察状态。"""

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        connection = initialized_db(Path(temp.name) / "business.sqlite")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-scope-reserve", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-27T10:00:00+08:00",
            ))
        ctx = RunContext(connection, "op-scope-reserve", 120)
        legacy = records.reserve_graph_action(
            ctx, workflow_id=records.HR_WORKFLOW_ID,
            action_type="unread_reply_send", subject_type="message",
            subject_key=self.MESSAGE_KEY,
        )
        self.assertTrue(legacy.authority)
        records.record_graph_action_result(
            ctx, legacy.decision_id, "performed",
            workflow_id=records.HR_WORKFLOW_ID, subject_key=self.MESSAGE_KEY,
            evidence={"action": "reply", "step": "send"},
        )
        legacy.hold.release()

        scope = records.holding_recovery_reply_scope(12345)
        first = records.reserve_graph_action(
            ctx, workflow_id=records.HR_WORKFLOW_ID,
            action_type="unread_reply_send", subject_type="message",
            subject_key=self.MESSAGE_KEY, scope=scope,
        )
        self.assertTrue(first.authority)
        self.assertNotEqual(first.decision_id, legacy.decision_id)
        duplicate = records.reserve_graph_action(
            ctx, workflow_id=records.HR_WORKFLOW_ID,
            action_type="unread_reply_send", subject_type="message",
            subject_key=self.MESSAGE_KEY, scope=scope,
        )
        self.assertFalse(duplicate.authority)
        self.assertTrue(duplicate.holder_active)
        self.assertEqual(duplicate.decision_id, first.decision_id)
        self.assertEqual(duplicate.state, "reserved")
        records.record_graph_action_result(
            ctx, first.decision_id, "performed",
            workflow_id=records.HR_WORKFLOW_ID, subject_key=self.MESSAGE_KEY,
            evidence={"action": "reply", "step": "send"},
        )
        first.hold.release()
        after = records.reserve_graph_action(
            ctx, workflow_id=records.HR_WORKFLOW_ID,
            action_type="unread_reply_send", subject_type="message",
            subject_key=self.MESSAGE_KEY, scope=scope,
        )
        self.assertFalse(after.authority)
        self.assertEqual(after.state, "performed")
        self.assertEqual(after.decision_id, first.decision_id)
        latest_scoped = records.latest_root_graph_action(
            connection, workflow_id=records.HR_WORKFLOW_ID,
            operation_id=ctx.operation_id,
            action_type="unread_reply_send", subject_key=self.MESSAGE_KEY,
            scope=scope,
        )
        latest_legacy = records.latest_root_graph_action(
            connection, workflow_id=records.HR_WORKFLOW_ID,
            operation_id=ctx.operation_id,
            action_type="unread_reply_send", subject_key=self.MESSAGE_KEY,
        )
        latest_any = records.latest_root_graph_action(
            connection, workflow_id=records.HR_WORKFLOW_ID,
            operation_id=ctx.operation_id,
            action_type="unread_reply_send", subject_key=self.MESSAGE_KEY,
            any_scope=True,
        )
        self.assertEqual(latest_scoped.decision_id, first.decision_id)
        self.assertEqual(latest_legacy.decision_id, legacy.decision_id)
        self.assertEqual(latest_any.decision_id, first.decision_id)

    def test_concurrent_prepare_repairs_fake_confirmation_exactly_once(self):
        """两连接并发准备同一假确认会话时串行修复，结果一致且只保留一次重开审计。"""

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "business.sqlite"
        connection, ctx, old_decision_id, old_reply_id, followup_id = self._database(
            path=path)
        self._insert_graph_action_row(connection, ctx, "unread_reply_send", "performed")
        fake_key = "boss:unread:outbound:synthetic-concurrent-fake"
        _decision_id, fake_reply_id = self._write_fake_confirmation(
            connection, ctx, old_decision_id, old_reply_id, followup_id,
            outbound_key=fake_key,
        )
        barrier = threading.Barrier(2)
        results = [None, None]
        errors = []

        def worker(index):
            """线程内打开独立连接，并发调用同一恢复准备函数并收集结果。"""

            worker_connection = open_db(
                path, initialize=False, create=False, timeout=5.0)
            try:
                worker_ctx = RunContext(
                    worker_connection, "op-holding-recovery", 60)
                barrier.wait(timeout=5)
                results[index] = records.prepare_attachment_holding_recovery(
                    worker_ctx, self.MESSAGE_KEY)
            except Exception as error:  # noqa: BLE001 - 测试汇总线程异常后断言
                errors.append(error)
            finally:
                worker_connection.close()

        threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        for result in results:
            self.assertIsNotNone(result)
            self.assertEqual(result["state"], "pending_followup")
            self.assertEqual(result["followup_ids"], (followup_id,))
        connection.close()
        inspection = open_db(path, initialize=False, create=False)
        self.addCleanup(inspection.close)
        fake_row = inspection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (fake_reply_id,),
        ).fetchone()
        self.assertEqual(fake_row["action_result"], "not_performed")
        self.assertEqual(
            json.loads(fake_row["decision_value"])["resolution"],
            "unverified_send_invalidated",
        )
        self.assertEqual(inspection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE message_key = ?", (fake_key,),
        ).fetchone()[0], 0)
        followup = json.loads(inspection.execute(
            "SELECT decision_value FROM workflow_decisions WHERE id = ?",
            (followup_id,),
        ).fetchone()[0])
        self.assertEqual(followup["state"], "pending")
        self.assertEqual(
            [item.get("reason") for item in followup["transitions"]
             if item.get("to") == "pending"],
            ["holding_recovery_invalidated_confirmation"],
        )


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
