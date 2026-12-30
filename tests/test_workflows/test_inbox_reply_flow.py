"""用临时 SQLite、合成帧和替身设备验证 Inbox 回复入口的发送边界。"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from actions.boss import BossActionError, BossActions, ListPage, PageKind, PageState, messages
from actions.boss.messages import (
    ConversationRef, ConversationSummary, ConversationView, Message,
    MessageDirection, MessageType, _view_from_xml,
)
from config.settings import Settings
from database.models import HRConversation, HRMessage, OperationRecord
from database.queries import has_unresolved_inbox_send, insert_model, open_db, transaction
from llm.schemas import Profile, ProfileIdentity, ProfileSource
from tests.test_boss_messages import _FakeDevice, _messages_xml, _send_chat_xml
from tests.support.clock import ClockTestCase
from tests.support.database import initialized_db
from tests.support.factories import device_context
from tests.support.xml import node
from tests.test_workflows.workflow_test_helpers import DEFAULT_DISCLOSURE_TEXT, _visual_runtime
from workflows import records
from workflows.boss import unread_capture, unread_graph
from workflows.boss.inbox_reply import (
    InboxReconcileReplyInput, InboxReplyInput, _verified_outbound,
    run_inbox_reconcile_reply, run_inbox_reply,
)
from workflows.boss.inbox_verify import (
    InboxVerifyInput, InboxVerifyResult, KnownOutboundMessage,
    _HISTORY_SCAN_SWIPE_DURATION_MS, _HISTORY_SCAN_SWIPE_FRACTION,
    _HISTORY_SCROLL_RETRY_LIMIT, run_inbox_verify,
)
from workflows.boss.unread import nodes_exit as unread_nodes_exit
from workflows.boss.unread_capture import _message_key, outbound_message_key_for_view
from workflows.context import RunContext


class InboxReplyFlowTests(ClockTestCase):
    """检查入口 freshness、一次发送、unknown 保留及本地待办审计。"""

    text = "合成的 Inbox 回复"
    conversation_key = "boss:contact:synthetic-inbox-flow"
    message_key = "synthetic-inbound"

    def _database(self, directory: str, operation_id: str):
        """创建隔离业务库，并登记一条待人工回复的合成入站消息。"""

        connection = initialized_db(Path(directory) / "inbox.sqlite")
        context = RunContext(connection, operation_id, 90)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.conversation_key, platform="boss",
                contact_name="合成联系人", company="合成公司", position="合成职位",
            ))
            insert_model(connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T10:00:00+08:00",
            ))
            insert_model(connection, HRMessage(
                message_key=self.message_key, conversation_key=self.conversation_key,
                platform="boss", direction="inbound", message_type="text",
                content="合成问题", classification="unread_hr_evidence_v1",
                observed_at="2026-12-20T10:00:00+08:00",
            ))
        followup_id, created = records.save_hr_followup(context, self.message_key, {
            "message_key": self.message_key, "original_question": "合成问题",
            "evidence": [{"message_key": self.message_key}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": self.text,
        })
        self.assertTrue(created)
        request = InboxReplyInput(
            item_id=self.conversation_key, conversation_key=self.conversation_key,
            message_key=self.message_key, followup_ids=(followup_id,),
            contact_name="合成联系人", company="合成公司", preview_hash=None,
            serial="synthetic-serial", operation_id=operation_id, text=self.text,
            job="合成职位",
        )
        return connection, context, request, followup_id

    def _add_inbound(self, connection, context, message_key: str, content: str,
                     observed_at: str, *, followup: bool = True):
        """登记同会话连续 HR 入站，并按需返回其 pending 待办主键。"""

        with transaction(connection):
            insert_model(connection, HRMessage(
                message_key=message_key, conversation_key=self.conversation_key,
                platform="boss", direction="inbound", message_type="text",
                content=content, classification="unread_hr_evidence_v1",
                observed_at=observed_at,
            ))
        if not followup:
            return None
        followup_id, created = records.save_hr_followup(context, message_key, {
            "message_key": message_key, "original_question": content,
            "evidence": [{"message_key": message_key}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": None,
        })
        self.assertTrue(created)
        return followup_id

    def _new_operation(self, connection, operation_id: str) -> RunContext:
        """为同一会话的后续手动回复登记独立 operation 上下文。"""

        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T10:10:00+08:00",
            ))
        return RunContext(connection, operation_id, 90)

    def _verified(self, latest: str | None = None, *, outbound=(), status="verified",
                  reason: str | None = None, evidence_ref: str | None = None,
                  draft_sha256: str | None = None):
        """构造 Inbox freshness 只读结果，不接触数据库或设备。"""

        return InboxVerifyResult(
            status=status, reason_code=reason, conversation_key=self.conversation_key,
            target_message_key=self.message_key, latest_inbound_message_key=latest or self.message_key,
            unmatched_outbound_message_keys=list(outbound), unmatched_outbound_texts=[],
            read_scope="current_viewport", scan_complete=True, budget_exhausted=False,
            filter_restore="not_needed", evidence_ref=evidence_ref,
            input_draft_sha256=draft_sha256,
        )

    def _message(self, message_id: str, direction: MessageDirection, content: str) -> Message:
        """构造带平台合成 ID 的文本消息供真实只读核对使用。"""

        return Message(
            message_id=message_id, direction=direction, type=MessageType.TEXT, content=content,
        )

    def _view(self, messages: list[Message], *, ui_xml: str | None = None) -> ConversationView:
        """把合成消息包装为已到最新尾部的聊天视口，可附同次 XML。"""

        return ConversationView(
            ref=None, messages=tuple(messages), read_scope="viewport",
            latest_tail_visible=True, history_start_visible=False,
            ui_xml=ui_xml,
        )

    def _real_verify_actions(self, views: list[ConversationView]) -> MagicMock:
        """构造已打开目标聊天的假动作，按脚本依次返回只读聊天视口。"""

        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        actions.inspect_page.return_value = SimpleNamespace(kind=PageKind.CHAT)
        actions.locate_message.return_value = SimpleNamespace(status="found")
        actions.read_conversation.side_effect = views
        return actions

    def _record_auto_outbound(self, connection, *, content: str,
                              message_key: str = "boss:unread:outbound:synthetic-auto",
                              observed_at: str = "2026-12-20T10:07:00+08:00") -> None:
        """登记一条由未读工作流自动发送并以不透明键入库的合成出站。"""

        with transaction(connection):
            insert_model(connection, HRMessage(
                message_key=message_key, conversation_key=self.conversation_key,
                platform="boss", direction="outbound", message_type="text",
                content=content, classification="new_outbound_verified",
                reason_code="unread_hr_reply_verified", observed_at=observed_at,
            ))

    def _send_stub(self, calls: list[dict]):
        """构造不接触设备的 send_text 替身，记录回调核验结果与发送次数。"""

        def fake_send_text(actions, ref, text, **kwargs):
            """模拟输入核验回调与一次发送成功结果。"""
            callback = kwargs.get("on_input_verified")
            calls.append({
                "text": text,
                "callback": callback() if callback is not None else None,
            })
            return SimpleNamespace(status="performed", reason=None)

        return fake_send_text

    def _request_run(self, connection, context, request, frames, verify_results, *,
                     outbound=True, outbound_key="synthetic-outbound", dump_snapshots=None):
        """以真实 Inbox/B2 入口运行替身设备，并只替换设备 freshness 数据源。"""

        with device_context(_FakeDevice, frames, name="inbox-reply-flow") as (_trace, device):
            device.serial = "synthetic-serial"
            if dump_snapshots is not None:
                device.dump_snapshots = dump_snapshots
            actions = BossActions(device)
            with patch("workflows.boss.inbox_reply.run_inbox_verify", side_effect=verify_results) as verify, \
                    patch("workflows.boss.inbox_reply._verified_outbound",
                          return_value=records.VerifiedOutbound(
                              message_key=outbound_key, conversation_key=self.conversation_key,
                              platform="boss", direction="outbound", message_type="text",
                              content=request.text, observed_at=context.now_local(),
                              classification="new_outbound_verified",
                          ) if outbound else None):
                result = run_inbox_reply(
                    request, ctx=context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
        return result, device, verify

    def test_freshness_change_blocks_exact_input_and_records_not_performed(self):
        """人工已答、未核实或身份异常仍在精确输入后阻止发送点击并审计。"""

        cases = (
            ("human_answer", self._verified(outbound=("synthetic-human-out",)), 0),
            ("unverified", self._verified(
                status="unverified", reason="latest_tail_not_visible"), 1),
            ("blocked", self._verified(
                status="blocked", reason="identity_mismatch"), 1),
        )
        for name, freshness, pending_count in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                connection, context, request, followup_id = self._database(directory, f"op-{name}")
                stack.callback(connection.close)
                frames = [_send_chat_xml(), _send_chat_xml(input_text=self.text), _send_chat_xml()]
                result, device, verify = self._request_run(
                    connection, context, request, frames,
                    [self._verified(), freshness],
                )
                taps = [call for call in device.calls if call[0] == "tap"]
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(len(taps), 1)
                self.assertEqual(verify.call_count, 2)
                row = connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?", (result.reply_decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "not_performed")
                self.assertEqual(records.pending_hr_followup_count(connection), pending_count)

    def test_exact_input_sends_once_and_closes_followup(self):
        """精确全文路径仍执行 freshness，发送一次后核验并结清对应待办。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(directory, "op-success")
            stack.callback(connection.close)
            frames = [_send_chat_xml(), _send_chat_xml(input_text=self.text),
                      _send_chat_xml(outbound=(self.text,))]
            result, device, verify = self._request_run(
                connection, context, request, frames,
                [self._verified(), self._verified()],
            )
            self.assertEqual(result.status, "sent")
            self.assertEqual(verify.call_count, 2)
            self.assertFalse(verify.call_args_list[0].kwargs.get("freshness_only", False))
            self.assertTrue(verify.call_args_list[1].kwargs.get("freshness_only"))
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)
            self.assertEqual(records.pending_hr_followup_count(connection), 0)
            self.assertEqual(connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?",
                (result.reply_decision_id,),
            ).fetchone()["action_result"], "performed")

    def test_mismatched_input_never_reaches_freshness_or_send_click(self):
        """输入全文不一致且没有视觉救援时零发送，预留审计为 not_performed。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(directory, "op-mismatch")
            stack.callback(connection.close)
            frames = [_send_chat_xml(), _send_chat_xml(input_text="合成的错误读回")]
            result, device, verify = self._request_run(
                connection, context, request, frames, [self._verified()],
            )
            self.assertEqual(result.status, "unknown")
            self.assertEqual(verify.call_count, 1)
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
            self.assertEqual(len([call for call in device.calls if call[0] == "input_text"]), 1)
            self.assertEqual(records.pending_hr_followup_count(connection), 1)

    def test_unknown_restart_does_not_send_again(self):
        """发送结果 unknown 后重入被未解决记录拦截，不再次点击或输入。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(directory, "op-unknown")
            stack.callback(connection.close)
            frames = [_send_chat_xml(), _send_chat_xml(input_text=self.text), _send_chat_xml()]
            result, device, _verify = self._request_run(
                connection, context, request, frames,
                [self._verified(), self._verified()], outbound=False,
            )
            self.assertEqual(result.status, "unknown")
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)
            second = run_inbox_reply(
                request, ctx=context, actions=BossActions(device),
                keyboard_package="com.android.adbkeyboard", timeout_s=10,
            )
            self.assertEqual(second.status, "blocked")
            self.assertEqual(second.reason_code, "hr_followup_reply_unresolved")
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)
            self.assertEqual(len([call for call in device.calls if call[0] == "input_text"]), 1)


    def test_identity_mismatch_blocks_before_input_and_send(self):
        """身份不符在首次核对即阻断，零输入零点击且待办保持 pending。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(directory, "op-identity")
            stack.callback(connection.close)
            frames = [_send_chat_xml()]
            result, device, verify = self._request_run(
                connection, context, request, frames,
                [self._verified(status="blocked", reason="identity_mismatch")],
            )
            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.reason_code, "identity_mismatch")
            self.assertEqual(verify.call_count, 1)
            self.assertEqual(device.calls, [])
            self.assertEqual(records.pending_hr_followup_count(connection), 1)

    def test_newer_inbound_and_old_target_still_sends(self):
        """最新入站已变化且旧目标不在视口时，手动回复仍发送一次并收尾旧待办。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(directory, "op-newer")
            stack.callback(connection.close)
            self._add_inbound(
                connection, context, "synthetic-newer-inbound", "合成后续问题",
                "2026-12-20T10:05:00+08:00", followup=False,
            )
            frames = [_send_chat_xml(), _send_chat_xml(input_text=self.text),
                      _send_chat_xml(outbound=(self.text,))]
            result, device, verify = self._request_run(
                connection, context, request, frames,
                [self._verified(latest="synthetic-newer-inbound"),
                 self._verified(latest="synthetic-newer-inbound")],
            )
            self.assertEqual(result.status, "sent")
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)
            self.assertEqual(records.pending_hr_followup_count(connection), 0)
            self.assertEqual((result.answered_count, result.superseded_count), (0, 1))

    def test_consecutive_hr_inbound_followups_reply_as_same_context(self):
        """同一轮多条 HR 入站待办按同一会话上下文回复，发送后全部正确收尾。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, first_followup = self._database(directory, "op-consecutive")
            stack.callback(connection.close)
            second_followup = self._add_inbound(
                connection, context, "synthetic-second-inbound", "合成第二条问题",
                "2026-12-20T10:02:00+08:00",
            )
            grouped = InboxReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                message_key="synthetic-second-inbound",
                followup_ids=(first_followup, second_followup),
                contact_name="合成联系人", company="合成公司", preview_hash=None,
                serial="synthetic-serial", operation_id=context.operation_id, text=self.text,
                job="合成职位",
            )
            frames = [_send_chat_xml(), _send_chat_xml(input_text=self.text),
                      _send_chat_xml(outbound=(self.text,))]
            result, _device, _verify = self._request_run(
                connection, context, grouped, frames,
                [self._verified(latest="synthetic-second-inbound"),
                 self._verified(latest="synthetic-second-inbound")],
            )
            self.assertEqual(result.status, "sent")
            self.assertEqual(records.pending_hr_followup_count(connection), 0)
            states = {
                int(row[0]): str(row[1]) for row in connection.execute(
                    "SELECT id, action_result FROM workflow_decisions WHERE decision_type = 'hr_followup'"
                )
            }
            self.assertEqual(states, {first_followup: "superseded", second_followup: "answered"})

    def test_repeated_manual_replies_after_followup_closed(self):
        """待办已关闭后仍可对同一会话连续发送多次手动回复，不被旧绑定或已回复状态拦截。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(directory, "op-repeat-1")
            stack.callback(connection.close)
            first_frames = [_send_chat_xml(), _send_chat_xml(input_text=self.text),
                            _send_chat_xml(outbound=(self.text,))]
            first, _device, _verify = self._request_run(
                connection, context, request, first_frames,
                [self._verified(), self._verified()],
                outbound_key="synthetic-outbound-1",
            )
            self.assertEqual(first.status, "sent")
            self.assertEqual(records.pending_hr_followup_count(connection), 0)

            second_context = self._new_operation(connection, "op-repeat-2")
            second_request = InboxReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                message_key=self.message_key, followup_ids=(),
                contact_name="合成联系人", company="合成公司", preview_hash=None,
                serial="synthetic-serial", operation_id="op-repeat-2", text=self.text,
                job="合成职位",
            )
            second_frames = [
                _send_chat_xml(outbound=(self.text,)),
                _send_chat_xml(input_text=self.text, outbound=(self.text,)),
                _send_chat_xml(outbound=(self.text, self.text)),
            ]
            second, device, _verify = self._request_run(
                connection, second_context, second_request, second_frames,
                [self._verified(), self._verified()],
                outbound_key="synthetic-outbound-2",
            )
            self.assertEqual(second.status, "sent")
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)
            outbound_keys = {
                str(row[0]) for row in connection.execute(
                    "SELECT message_key FROM hr_messages WHERE direction = 'outbound'"
                )
            }
            self.assertEqual(outbound_keys, {"synthetic-outbound-1", "synthetic-outbound-2"})

    def _add_auto_operation(self, connection, operation_id: str = "op-auto-top") -> None:
        """登记同会话执行顶部动作与自动回复的合成 operation。"""

        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T10:04:00+08:00",
            ))

    def _add_top_action(
        self, connection, action_type: str, *, state: str = "performed",
        operation_id: str = "op-auto-top",
        action_at: str = "2026-12-20T10:05:00+08:00",
    ) -> None:
        """写入一条已审计顶部入口图动作，供只读核对关联本流程产物。"""

        now = action_at
        payload = json.dumps({
            "version": 1, "state": state, "action_type": action_type,
            "subject_type": "conversation", "subject_key": self.conversation_key,
        })
        connection.execute(
            """INSERT INTO workflow_decisions
               (operation_id, workflow_id, decision_type, subject_type, subject_key,
                decision_value, authorized, authorization_source, action_taken,
                action_result, action_at, created_at, updated_at)
               VALUES (?, ?, 'graph_action', 'conversation', ?, ?, 1, 'user_explicit', ?,
                       ?, ?, ?, ?)""",
            (operation_id, records.HR_WORKFLOW_ID, self.conversation_key, payload,
             int(state != "not_performed"), state, action_at, now, now),
        )
        connection.commit()

    def _add_reply_outbound_with_link(
        self, connection, *, content: str,
        message_key: str = "boss:unread:outbound:synthetic-holding",
        operation_id: str = "op-auto-top",
        observed_at: str = "2026-12-20T10:07:00+08:00",
    ) -> None:
        """登记自动 holding 出站及其同 operation 已核验 hr_reply 决定。"""

        with transaction(connection):
            insert_model(connection, HRMessage(
                message_key=message_key, conversation_key=self.conversation_key,
                platform="boss", direction="outbound", message_type="text",
                content=content, classification="new_outbound_verified",
                reason_code="unread_hr_reply_verified", observed_at=observed_at,
            ))
        payload = json.dumps({
            "version": 1, "state": "sent", "reply_text": content,
            "outbound_message_key": message_key,
        })
        connection.execute(
            """INSERT INTO workflow_decisions
               (operation_id, workflow_id, decision_type, subject_type, subject_key,
                decision_value, authorized, authorization_source, action_taken,
                action_result, action_at, created_at, updated_at)
               VALUES (?, ?, 'hr_reply', 'message', ?, ?, 1, 'policy_default', 1,
                       'performed', ?, ?, ?)""",
            (operation_id, records.HR_WORKFLOW_ID, self.message_key, payload,
             observed_at, observed_at, observed_at),
        )
        connection.commit()

    def _timed_message(
        self, message_id: str | None, direction: MessageDirection, content: str,
        timestamp_text: str | None = None, *, message_type: MessageType = MessageType.TEXT,
    ) -> Message:
        """构造带可选时间文本的合成消息，用于钟点与同文对齐回归。"""

        return Message(
            message_id=message_id, direction=direction, type=message_type,
            content=content, timestamp_text=timestamp_text,
        )

    def _run_real_reply(self, connection, context, request, views, *, outbound_key="synthetic-outbound"):
        """走真实 verify/freshness 核对并替换发送动作，记录输入回调与点击。"""

        actions = self._real_verify_actions(views)
        calls: list[dict] = []
        with patch("workflows.boss.inbox_reply.send_text", side_effect=self._send_stub(calls)):
            result = run_inbox_reply(
                request, ctx=context, actions=actions,
                keyboard_package="com.android.adbkeyboard", timeout_s=10,
            )
        return result, calls, actions

    def test_top_action_artifacts_with_holding_allow_manual_reply(self):
        """顶部动作产物位于已记录 holding 之前时归为内部，手动回复正常发送收尾。"""

        holding = "合成的自动回复"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, followup_id = self._database(
                directory, "op-top-artifact-ok",
            )
            stack.callback(connection.close)
            self._add_auto_operation(connection)
            for action_type in (
                "unread_resume", "unread_wechat_entry", "unread_wechat_confirm",
                "unread_phone_entry", "unread_phone_confirm",
            ):
                self._add_top_action(connection, action_type)
            self._add_reply_outbound_with_link(connection, content=holding)
            base = [
                self._message("in-1", MessageDirection.INBOUND, "合成问题"),
                self._timed_message("artifact-resume", MessageDirection.OUTBOUND, "合成的简历请求"),
                self._timed_message("artifact-wechat", MessageDirection.OUTBOUND, "合成的微信请求"),
                self._timed_message("artifact-phone", MessageDirection.OUTBOUND, "合成的电话请求"),
                self._timed_message("out-holding", MessageDirection.OUTBOUND, holding),
            ]
            after_send = base + [
                self._timed_message("out-manual", MessageDirection.OUTBOUND, self.text),
            ]
            result, calls, _actions = self._run_real_reply(
                connection, context, request,
                [self._view(base), self._view(base), self._view(after_send)],
            )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0]["callback"])
            self.assertEqual(records.pending_hr_followup_count(connection), 0)
            self.assertEqual(connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?", (followup_id,),
            ).fetchone()["action_result"], "answered")
            outbound = connection.execute(
                """SELECT message_key, content, classification FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound' ORDER BY id""",
                (self.conversation_key,),
            ).fetchall()
            self.assertIn((self.text, "new_outbound_verified"),
                          [(row["content"], row["classification"]) for row in outbound])

    def test_top_action_artifacts_do_not_hide_real_external_reply(self):
        """存在本流程顶部产物时，真正未记录的外部人工文本仍触发 answered_external。"""

        holding = "合成的自动回复"
        cases = ("after_holding", "before_holding_overflow")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                connection, context, request, followup_id = self._database(
                    directory, f"op-top-artifact-external-{case}",
                )
                stack.callback(connection.close)
                self._add_auto_operation(connection)
                for action_type in ("unread_resume", "unread_wechat_confirm", "unread_phone_confirm"):
                    self._add_top_action(connection, action_type)
                self._add_reply_outbound_with_link(connection, content=holding)
                artifacts = [
                    self._timed_message("artifact-resume", MessageDirection.OUTBOUND, "合成的简历请求"),
                    self._timed_message("artifact-wechat", MessageDirection.OUTBOUND, "合成的微信请求"),
                    self._timed_message("artifact-phone", MessageDirection.OUTBOUND, "合成的电话请求"),
                ]
                external = self._timed_message(
                    "out-external", MessageDirection.OUTBOUND, "合成的外部人工回复",
                )
                holding_msg = self._timed_message("out-holding", MessageDirection.OUTBOUND, holding)
                body = (
                    artifacts + [external, holding_msg]
                    if case == "before_holding_overflow"
                    else artifacts + [holding_msg, external]
                )
                base = [self._message("in-1", MessageDirection.INBOUND, "合成问题")] + body
                result, calls, _actions = self._run_real_reply(
                    connection, context, request, [self._view(base)],
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason_code, "answered_external")
                self.assertEqual(calls, [])
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?", (followup_id,),
                ).fetchone()["action_result"], "superseded")
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM workflow_decisions WHERE decision_type = 'hr_followup_reply'",
                ).fetchone()[0], 0)

    def test_top_action_only_without_holding_recognized_by_clock_and_type(self):
        """仅顶部动作无 holding 时，同钟点文本产物及卡片仍不误判，外部异时文本仍拒绝。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, followup_id = self._database(
                directory, "op-top-only",
            )
            stack.callback(connection.close)
            self._add_auto_operation(connection)
            for action_type in (
                "unread_resume", "unread_wechat_entry", "unread_wechat_confirm",
                "unread_phone_entry", "unread_phone_confirm",
            ):
                self._add_top_action(connection, action_type)
            base = [
                self._message("in-1", MessageDirection.INBOUND, "合成问题"),
                self._timed_message(
                    "artifact-text-1", MessageDirection.OUTBOUND, "合成的同文请求", "10:05",
                ),
                self._timed_message(
                    "artifact-text-2", MessageDirection.OUTBOUND, "合成的同文请求", "10:05",
                ),
                self._timed_message(
                    "artifact-card", MessageDirection.OUTBOUND, "合成的请求卡片",
                    message_type=MessageType.CARD,
                ),
            ]
            after_send = base + [
                self._timed_message("out-manual", MessageDirection.OUTBOUND, self.text),
            ]
            result, calls, _actions = self._run_real_reply(
                connection, context, request,
                [self._view(base), self._view(base), self._view(after_send)],
            )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual(len(calls), 1)
            self.assertEqual(records.pending_hr_followup_count(connection), 0)

            external_context = self._new_operation(connection, "op-top-only-external")
            external_request = InboxReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                message_key=self.message_key, followup_ids=(),
                contact_name="合成联系人", company="合成公司", preview_hash=None,
                serial="synthetic-serial", operation_id="op-top-only-external",
                text=self.text, job="合成职位",
            )
            external_view = base + [
                self._timed_message(
                    "out-external", MessageDirection.OUTBOUND, "合成的外部人工回复", "10:35",
                ),
            ]
            rejected, rejected_calls, _actions = self._run_real_reply(
                connection, external_context, external_request, [self._view(external_view)],
            )
            self.assertEqual(rejected.status, "not_performed")
            self.assertEqual(rejected.reason_code, "answered_external")
            self.assertEqual(rejected_calls, [])

    def test_verified_outbound_skips_same_text_top_action_artifact(self):
        """发送后核验跳过与本次人工回复同文且已归属的内部顶部动作文本。"""

        from workflows.boss.inbox_verify import top_action_context_from_record

        artifact_text = self.text
        messages = [
            self._message("in-1", MessageDirection.INBOUND, "合成问题"),
            self._timed_message("artifact", MessageDirection.OUTBOUND, artifact_text, "10:05"),
            self._message("manual-new", MessageDirection.OUTBOUND, artifact_text),
        ]
        ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
        second_key = outbound_message_key_for_view(ref, self.conversation_key, messages, 2)
        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        actions.read_conversation.return_value = self._view(messages)
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        context = RunContext(connection, "op-outbound-artifact", 90)
        request = InboxReplyInput(
            item_id=self.conversation_key, conversation_key=self.conversation_key,
            message_key=self.message_key, followup_ids=(),
            contact_name="合成联系人", company="合成公司", preview_hash=None,
            serial="synthetic-serial", operation_id="op-outbound-artifact", text=self.text,
            job="合成职位",
        )
        top_context = top_action_context_from_record({
            "actions": [{
                "action_type": "unread_resume", "state": "performed",
                "action_at": "2026-12-20T10:05:00+08:00",
            }],
            "reply_outbound_keys": [],
            "latest_inbound_at": "2026-12-20T10:00:00+08:00",
        })
        evidence = _verified_outbound(
            actions, request, deadline=time.monotonic() + 10, ctx=context,
            top_action_context=top_context,
        )
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence.message_key, second_key)

    def test_verified_outbound_requires_empty_input_without_residual_draft(self):
        """发送后核对视口输入框必须为空，不把残留草稿字符当作已发送成功证据。"""

        messages = [
            self._message("in-1", MessageDirection.INBOUND, "合成问题"),
            self._message("out-1", MessageDirection.OUTBOUND, self.text),
        ]
        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        context = RunContext(connection, "op-outbound-draft", 90)
        request = InboxReplyInput(
            item_id=self.conversation_key, conversation_key=self.conversation_key,
            message_key=self.message_key, followup_ids=(),
            contact_name="合成联系人", company="合成公司", preview_hash=None,
            serial="synthetic-serial", operation_id="op-outbound-draft", text=self.text,
            job="合成职位",
        )
        actions.read_conversation.return_value = self._view(
            messages, ui_xml=_send_chat_xml(input_text="5"),
        )
        self.assertIsNone(_verified_outbound(
            actions, request, deadline=time.monotonic() + 10, ctx=context,
        ))
        actions.read_conversation.return_value = self._view(
            messages, ui_xml=_send_chat_xml(),
        )
        evidence = _verified_outbound(
            actions, request, deadline=time.monotonic() + 10, ctx=context,
        )
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence.content, self.text)

    def test_verified_outbound_accepts_new_duplicate_text_after_known_key(self):
        """连续发送同文人工回复时，只把视口内尚未记录的新出站作为本次证据。"""

        messages = [
            Message(message_id="in-1", direction=MessageDirection.INBOUND,
                    type=MessageType.TEXT, content="合成问题"),
            Message(message_id=None, direction=MessageDirection.OUTBOUND,
                    type=MessageType.TEXT, content=self.text),
            Message(message_id=None, direction=MessageDirection.OUTBOUND,
                    type=MessageType.TEXT, content=self.text),
        ]
        ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
        first_key = outbound_message_key_for_view(
            ref, self.conversation_key, messages, 1,
        )
        second_key = outbound_message_key_for_view(
            ref, self.conversation_key, messages, 2,
        )
        actions = MagicMock()
        actions.read_conversation.return_value = ConversationView(
            ref=None, messages=tuple(messages), read_scope="viewport",
            latest_tail_visible=True, history_start_visible=False,
        )
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        context = RunContext(connection, "op-outbound-key", 90)
        request = InboxReplyInput(
            item_id=self.conversation_key, conversation_key=self.conversation_key,
            message_key=self.message_key, followup_ids=(),
            contact_name="合成联系人", company="合成公司", preview_hash=None,
            serial="synthetic-serial", operation_id="op-outbound-key", text=self.text,
            job="合成职位",
        )
        evidence = _verified_outbound(
            actions, request, deadline=time.monotonic() + 10, ctx=context,
            known_outbound_keys=frozenset({first_key}),
        )
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence.message_key, second_key)
        self.assertIsNone(_verified_outbound(
            actions, request, deadline=time.monotonic() + 10, ctx=context,
        ))

    def test_verified_outbound_skips_recorded_opaque_same_text(self):
        """库内已核验自动出站使用不透明键时，同文人工新增仍按出现顺序唯一识别。"""

        messages = [
            self._message("in-1", MessageDirection.INBOUND, "合成问题"),
            self._message("auto-218", MessageDirection.OUTBOUND, self.text),
            self._message("manual-new", MessageDirection.OUTBOUND, self.text),
        ]
        ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
        first_key = outbound_message_key_for_view(
            ref, self.conversation_key, messages, 1,
        )
        second_key = outbound_message_key_for_view(
            ref, self.conversation_key, messages, 2,
        )
        self.assertNotEqual(first_key, second_key)
        actions = MagicMock()
        actions.read_conversation.return_value = self._view(messages)
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        context = RunContext(connection, "op-outbound-opaque", 90)
        request = InboxReplyInput(
            item_id=self.conversation_key, conversation_key=self.conversation_key,
            message_key=self.message_key, followup_ids=(),
            contact_name="合成联系人", company="合成公司", preview_hash=None,
            serial="synthetic-serial", operation_id="op-outbound-opaque", text=self.text,
            job="合成职位",
        )
        record = KnownOutboundMessage(
            "boss:unread:outbound:synthetic-auto", "text", self.text,
            "new_outbound_verified",
        )
        evidence = _verified_outbound(
            actions, request, deadline=time.monotonic() + 10, ctx=context,
            known_outbound_keys=frozenset({record.message_key}),
            known_outbound_messages=(record,),
        )
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence.message_key, second_key)
        actions.read_conversation.return_value = self._view(messages[:2])
        self.assertIsNone(_verified_outbound(
            actions, request, deadline=time.monotonic() + 10, ctx=context,
            known_outbound_keys=frozenset({record.message_key}),
            known_outbound_messages=(record,),
        ))

    def test_auto_recorded_outbound_is_known_and_manual_reply_sends(self):
        """会话已有自动回复出站记录时，手动入口仍核验通过并发送收尾旧待办。"""

        auto_text = "合成的自动回复"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, followup_id = self._database(
                directory, "op-auto-recorded",
            )
            stack.callback(connection.close)
            self._add_inbound(
                connection, context, "synthetic-in-new-1", "合成新问题一",
                "2026-12-20T10:05:00+08:00", followup=False,
            )
            self._add_inbound(
                connection, context, "synthetic-in-new-2", "合成新问题二",
                "2026-12-20T10:06:00+08:00", followup=False,
            )
            self._record_auto_outbound(connection, content=auto_text)
            base = [
                self._message("in-old", MessageDirection.INBOUND, "合成问题"),
                self._message("in-new-1", MessageDirection.INBOUND, "合成新问题一"),
                self._message("in-new-2", MessageDirection.INBOUND, "合成新问题二"),
                self._message("out-auto", MessageDirection.OUTBOUND, auto_text),
            ]
            after_send = base + [self._message("out-manual", MessageDirection.OUTBOUND, self.text)]
            actions = self._real_verify_actions([
                self._view(base), self._view(base), self._view(after_send),
            ])
            calls: list[dict] = []
            with patch("workflows.boss.inbox_reply.send_text", side_effect=self._send_stub(calls)):
                result = run_inbox_reply(
                    request, ctx=context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertIsNone(result.reason_code)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0]["callback"])
            self.assertEqual(calls[0]["text"], self.text)
            self.assertEqual(records.pending_hr_followup_count(connection), 0)
            followup = connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?", (followup_id,),
            ).fetchone()
            self.assertEqual(followup["action_result"], "superseded")
            reply = connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?",
                (result.reply_decision_id,),
            ).fetchone()
            self.assertEqual(reply["action_result"], "performed")
            outbound = connection.execute(
                """SELECT content, classification FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound' ORDER BY id""",
                (self.conversation_key,),
            ).fetchall()
            self.assertEqual(
                [(row["content"], row["classification"]) for row in outbound],
                [(auto_text, "new_outbound_verified"), (self.text, "new_outbound_verified")],
            )

    def test_reply_without_pending_followup_still_sends_and_audits(self):
        """旧待办已 superseded 且无 pending 时，会话级手动回复仍发送并记录审计。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, followup_id = self._database(
                directory, "op-no-pending",
            )
            stack.callback(connection.close)
            self.assertTrue(records.mark_followup_superseded(
                context, followup_id, reason="newer_inbound_replied",
            ))
            request = InboxReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                message_key=self.message_key, followup_ids=(),
                contact_name="合成联系人", company="合成公司", preview_hash=None,
                serial="synthetic-serial", operation_id="op-no-pending", text=self.text,
                job="合成职位",
            )
            base = [self._message("in-old", MessageDirection.INBOUND, "合成问题")]
            after_send = base + [self._message("out-manual", MessageDirection.OUTBOUND, self.text)]
            actions = self._real_verify_actions([
                self._view(base), self._view(base), self._view(after_send),
            ])
            calls: list[dict] = []
            with patch("workflows.boss.inbox_reply.send_text", side_effect=self._send_stub(calls)):
                result = run_inbox_reply(
                    request, ctx=context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual((result.answered_count, result.superseded_count), (0, 0))
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0]["callback"])
            self.assertEqual(records.pending_hr_followup_count(connection), 0)
            states = {
                int(row[0]): str(row[1]) for row in connection.execute(
                    "SELECT id, action_result FROM workflow_decisions WHERE decision_type = 'hr_followup'"
                )
            }
            self.assertEqual(states, {followup_id: "superseded"})
            reply = connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?",
                (result.reply_decision_id,),
            ).fetchone()
            self.assertEqual(reply["action_result"], "performed")
            manual = connection.execute(
                """SELECT message_key, content, classification FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound'""",
                (self.conversation_key,),
            ).fetchall()
            self.assertEqual(len(manual), 1)
            self.assertEqual(
                (manual[0]["content"], manual[0]["classification"]),
                (self.text, "new_outbound_verified"),
            )

    def test_superseded_followup_with_top_action_artifacts_still_sends(self):
        """当前现场：旧待办已 superseded 无 pending 且顶部产物存在时仍可会话级发送。"""

        holding = "合成的自动回复"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, _request, followup_id = self._database(
                directory, "op-top-artifact-no-pending",
            )
            stack.callback(connection.close)
            self.assertTrue(records.mark_followup_superseded(
                context, followup_id, reason="verified_external_outbound",
            ))
            self._add_auto_operation(connection)
            for action_type in (
                "unread_resume", "unread_wechat_confirm", "unread_phone_confirm",
            ):
                self._add_top_action(connection, action_type)
            self._add_reply_outbound_with_link(connection, content=holding)
            request = InboxReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                message_key=self.message_key, followup_ids=(),
                contact_name="合成联系人", company="合成公司", preview_hash=None,
                serial="synthetic-serial", operation_id="op-top-artifact-no-pending",
                text=self.text, job="合成职位",
            )
            base = [
                self._message("in-1", MessageDirection.INBOUND, "合成问题"),
                self._timed_message("artifact-wechat", MessageDirection.OUTBOUND, "合成的微信请求"),
                self._timed_message("out-holding", MessageDirection.OUTBOUND, holding),
            ]
            after_send = base + [
                self._timed_message("out-manual", MessageDirection.OUTBOUND, self.text),
            ]
            result, calls, _actions = self._run_real_reply(
                connection, context, request,
                [self._view(base), self._view(base), self._view(after_send)],
            )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual(len(calls), 1)
            self.assertEqual((result.answered_count, result.superseded_count), (0, 0))
            self.assertEqual(connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?", (followup_id,),
            ).fetchone()["action_result"], "superseded")

    def test_unrecorded_external_reply_still_blocks_and_preserves_state(self):
        """真正未记录的会话外人工出站仍触发 answered_external，不发送不覆盖。"""

        auto_text = "合成的自动回复"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, followup_id = self._database(
                directory, "op-external",
            )
            stack.callback(connection.close)
            self._add_inbound(
                connection, context, "synthetic-in-new-1", "合成新问题一",
                "2026-12-20T10:05:00+08:00", followup=False,
            )
            self._add_inbound(
                connection, context, "synthetic-in-new-2", "合成新问题二",
                "2026-12-20T10:06:00+08:00", followup=False,
            )
            self._record_auto_outbound(connection, content=auto_text)
            view_messages = [
                self._message("in-old", MessageDirection.INBOUND, "合成问题"),
                self._message("in-new-1", MessageDirection.INBOUND, "合成新问题一"),
                self._message("in-new-2", MessageDirection.INBOUND, "合成新问题二"),
                self._message("out-auto", MessageDirection.OUTBOUND, auto_text),
                self._message("out-external", MessageDirection.OUTBOUND, "合成的外部人工回复"),
            ]
            actions = self._real_verify_actions([self._view(view_messages)])
            calls: list[dict] = []
            with patch("workflows.boss.inbox_reply.send_text", side_effect=self._send_stub(calls)):
                result = run_inbox_reply(
                    request, ctx=context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
            self.assertEqual(result.status, "not_performed")
            self.assertEqual(result.reason_code, "answered_external")
            self.assertEqual(result.reply_decision_id, None)
            self.assertEqual((result.answered_count, result.superseded_count), (0, 1))
            self.assertEqual(calls, [])
            self.assertEqual(records.pending_hr_followup_count(connection), 0)
            followup = connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?", (followup_id,),
            ).fetchone()
            self.assertEqual(followup["action_result"], "superseded")
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE decision_type = 'hr_followup_reply'"
            ).fetchone()[0], 0)
            outbound = connection.execute(
                """SELECT content FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound'""",
                (self.conversation_key,),
            ).fetchall()
            self.assertEqual([row["content"] for row in outbound], [auto_text])

    def _unknown_reply_decision(self, context, followup_id: int, *,
                                reply_text: str | None = None) -> int:
        """登记一次 unknown 人工回复预占，并把旧待办置为 superseded 模拟当前现场。"""

        decision_id, created = records.reserve_hr_followup_reply(
            context, self.message_key, followup_id,
            reply_sha256=(sha256(reply_text.encode("utf-8")).hexdigest()
                          if reply_text is not None else None),
        )
        self.assertTrue(created)
        self.assertTrue(records.record_hr_followup_reply_result(
            context, decision_id, "unknown",
        ))
        self.assertTrue(records.mark_followup_superseded(
            context, followup_id, reason="synthetic_old_superseded",
        ))
        return decision_id

    def _confirm_unknown_not_sent(
        self, connection, context, followup_id: int, *, residual_text: str,
        reply_text: str | None = None,
    ) -> tuple[int, dict]:
        """登记 unknown 预占并在只读核对携带残留草稿哈希后完成确认未发出收敛。"""

        decision_id = self._unknown_reply_decision(
            context, followup_id, reply_text=reply_text,
        )
        reconcile_context = self._new_operation(
            connection, f"{context.operation_id}-reconcile",
        )
        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        with patch(
            "workflows.boss.inbox_reply.run_inbox_verify",
            return_value=self._verified(
                evidence_ref="synthetic-evidence",
                draft_sha256=sha256(residual_text.encode("utf-8")).hexdigest(),
            ),
        ):
            outcome = run_inbox_reconcile_reply(
                InboxReconcileReplyInput(
                    item_id=self.conversation_key, conversation_key=self.conversation_key,
                    decision_id=decision_id, contact_name="合成联系人", company="合成公司",
                    preview_hash=None, serial="synthetic-serial",
                    operation_id=reconcile_context.operation_id,
                    confirmed_not_sent=True, job="合成职位",
                ), ctx=reconcile_context, actions=actions, timeout_s=10,
            )
        self.assertEqual(outcome.status, "confirmed_not_sent", outcome.reason_code)
        row = connection.execute(
            "SELECT decision_value FROM workflow_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()
        return decision_id, json.loads(row["decision_value"])

    def _sent_fixture(
        self, directory: str, operation_id: str, *, reply_text: str,
        keep_pending: bool = True,
    ):
        """创建待收敛 unknown 人工回复与 pending 待办，返回真实目标入站键。"""

        target_key = _message_key(self.conversation_key, ("id", "in-1"))
        connection = initialized_db(Path(directory) / "inbox-sent.sqlite")
        context = RunContext(connection, operation_id, 90)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.conversation_key, platform="boss",
                contact_name="合成联系人", company="合成公司", position="合成职位",
            ))
            insert_model(connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T10:00:00+08:00",
            ))
            insert_model(connection, HRMessage(
                message_key=target_key, conversation_key=self.conversation_key,
                platform="boss", direction="inbound", message_type="text",
                content="合成问题", classification="unread_hr_evidence_v1",
                observed_at="2026-12-20T10:00:00+08:00",
            ))
        followup_id, created = records.save_hr_followup(context, target_key, {
            "message_key": target_key, "original_question": "合成问题",
            "evidence": [{"message_key": target_key}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": reply_text,
        })
        self.assertTrue(created)
        decision_id, reserved = records.reserve_hr_followup_reply(
            context, target_key, followup_id,
            reply_sha256=sha256(reply_text.encode("utf-8")).hexdigest(),
        )
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(
            context, decision_id, "unknown",
        ))
        if not keep_pending:
            self.assertTrue(records.mark_followup_superseded(
                context, followup_id, reason="synthetic_old_superseded",
            ))
        return connection, context, followup_id, decision_id, target_key

    def _sent_verify_result(self, target_key: str, reply_text: str, **overrides):
        """构造已发送核对替身结果，默认包含唯一匹配的原始文本出站。"""

        values = {
            "status": "verified", "reason_code": None,
            "conversation_key": self.conversation_key,
            "target_message_key": target_key, "latest_inbound_message_key": target_key,
            "unmatched_outbound_message_keys": ["synthetic-sent-out"],
            "unmatched_outbound_texts": [reply_text.strip()],
            "read_scope": "current_viewport", "scan_complete": True,
            "budget_exhausted": False, "filter_restore": "not_needed",
            "evidence_ref": "synthetic-evidence", "target_inbound_visible": True,
            "outbound_after_target_message_keys": ["synthetic-sent-out"],
            "outbound_after_target_texts": [reply_text.strip()],
            "outbound_after_target_contents": [reply_text],
        }
        values.update(overrides)
        return InboxVerifyResult(**values)

    def test_confirmed_sent_reconciles_unknown_atomically_and_is_idempotent(self):
        """唯一哈希匹配出站经只读核对收敛 sent、写唯一出站并结清待办；重复执行幂等。"""

        reply_text = "合成的 Inbox 回复\n第二行 "
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-confirmed-sent-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            messages = [
                self._message("in-1", MessageDirection.INBOUND, "合成问题"),
                self._message("out-sent", MessageDirection.OUTBOUND, reply_text),
            ]
            view = ConversationView(
                ref=None, messages=tuple(messages), read_scope="viewport",
                latest_tail_visible=True, history_start_visible=False,
                context_ref="synthetic-evidence",
            )
            actions = self._real_verify_actions([view])
            reconcile = self._new_operation(connection, "op-confirmed-sent-reconcile")
            input_value = InboxReconcileReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                decision_id=decision_id, contact_name="合成联系人", company="合成公司",
                preview_hash=None, serial="synthetic-serial",
                operation_id=reconcile.operation_id, confirmed_sent=True, job="合成职位",
            )
            # 同一现场若显式走未发出模式仍必须被未记录出站拒绝，最终保持 unknown。
            unsent_actions = self._real_verify_actions([view])
            with patch("workflows.boss.inbox_reply.send_text") as send_text:
                not_sent = run_inbox_reconcile_reply(
                    InboxReconcileReplyInput(
                        item_id=self.conversation_key, conversation_key=self.conversation_key,
                        decision_id=decision_id, contact_name="合成联系人",
                        company="合成公司", preview_hash=None, serial="synthetic-serial",
                        operation_id=reconcile.operation_id, confirmed_not_sent=True,
                        job="合成职位",
                    ), ctx=reconcile, actions=unsent_actions, timeout_s=10,
                )
                send_text.assert_not_called()
            self.assertEqual((not_sent.status, not_sent.reason_code),
                             ("blocked", "outbound_evidence_present"))
            self.assertFalse(not_sent.changed)
            self.assertEqual(connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?", (decision_id,),
            ).fetchone()["action_result"], "unknown")

            with patch("workflows.boss.inbox_reply.send_text") as send_text:
                outcome = run_inbox_reconcile_reply(
                    input_value, ctx=reconcile, actions=actions, timeout_s=10,
                )
                send_text.assert_not_called()
            self.assertEqual((outcome.status, outcome.reason_code),
                             ("confirmed_sent", None))
            self.assertTrue(outcome.changed)
            self.assertEqual(actions.read_conversation.call_count, 1)
            row = connection.execute(
                "SELECT action_result, action_taken, decision_value FROM workflow_decisions WHERE id = ?",
                (decision_id,),
            ).fetchone()
            self.assertEqual((row["action_result"], row["action_taken"]), ("performed", 1))
            payload = json.loads(row["decision_value"])
            self.assertEqual(payload["state"], "sent")
            self.assertEqual(payload["resolution"], "confirmed_sent")
            self.assertEqual(payload["reply_sha256"], sha256(reply_text.encode("utf-8")).hexdigest())
            self.assertEqual(payload["sent_verification"]["target_inbound_visible"], True)
            self.assertEqual(payload["transitions"][-1]["from"], "unknown")
            self.assertEqual(payload["transitions"][-1]["to"], "sent")
            self.assertEqual(payload["transitions"][-1]["reason"], "user_confirmed_sent")
            ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
            expected_key = outbound_message_key_for_view(
                ref, self.conversation_key, messages, 1,
            )
            self.assertEqual(payload["outbound_message_key"], expected_key)
            outbound = connection.execute(
                """SELECT message_key, content, classification, observed_at FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound'""",
                (self.conversation_key,),
            ).fetchall()
            self.assertEqual(len(outbound), 1)
            self.assertEqual(outbound[0]["message_key"], expected_key)
            self.assertEqual(outbound[0]["content"], reply_text)
            self.assertEqual(outbound[0]["classification"], "new_outbound_verified")
            self.assertTrue(outbound[0]["observed_at"])
            self.assertEqual(connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?", (followup_id,),
            ).fetchone()["action_result"], "answered")
            self.assertFalse(has_unresolved_inbox_send(connection, self.conversation_key))

            snapshot = connection.execute(
                "SELECT decision_value FROM workflow_decisions WHERE id = ?", (decision_id,),
            ).fetchone()["decision_value"]
            idempotent_actions = MagicMock()
            idempotent_actions.device.serial = "synthetic-serial"
            repeated = run_inbox_reconcile_reply(
                input_value, ctx=reconcile, actions=idempotent_actions, timeout_s=10,
            )
            self.assertEqual((repeated.status, repeated.reason_code),
                             ("confirmed_sent", "already_closed"))
            self.assertFalse(repeated.changed)
            idempotent_actions.read_conversation.assert_not_called()
            idempotent_actions.inspect_page.assert_not_called()
            idempotent_actions.open_messages.assert_not_called()
            self.assertEqual(connection.execute(
                "SELECT decision_value FROM workflow_decisions WHERE id = ?", (decision_id,),
            ).fetchone()["decision_value"], snapshot)
            self.assertEqual(connection.execute(
                """SELECT COUNT(*) FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound'""",
                (self.conversation_key,),
            ).fetchone()[0], 1)

    def test_confirmed_sent_outbound_reused_by_capture_and_rejected_delete_path(self):
        """confirmed-sent 已记录出站同键采集复用不冲突，后续拒绝决策与授权删除正常收尾。"""

        reply_text = f"感谢说明。{DEFAULT_DISCLOSURE_TEXT}"
        rejection = "合成的明确拒绝回复"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, _followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-confirmed-sent-capture-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            inbound = self._message("in-1", MessageDirection.INBOUND, "合成问题")
            outbound = self._message("out-sent", MessageDirection.OUTBOUND, reply_text)
            verify_actions = self._real_verify_actions([
                ConversationView(
                    ref=None, messages=(inbound, outbound), read_scope="viewport",
                    latest_tail_visible=True, history_start_visible=False,
                    context_ref="synthetic-evidence",
                ),
            ])
            outcome, send_text = self._run_confirmed_sent(
                connection, decision_id, verify_actions,
                operation_id="op-confirmed-sent-capture-reconcile",
            )
            send_text.assert_not_called()
            self.assertEqual(
                (outcome.status, outcome.reason_code), ("confirmed_sent", None),
            )
            old = connection.execute(
                """SELECT * FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound'""",
                (self.conversation_key,),
            ).fetchone()
            self.assertEqual(old["classification"], "new_outbound_verified")
            old_snapshot = tuple(old)

            capture_ctx = self._new_operation(connection, "op-confirmed-sent-capture")
            observation_id, observation_key, created = records.save_unread_observation(
                capture_ctx, {"ref": {}},
                observation_key="boss:observation:confirmed-sent-capture",
            )
            self.assertTrue(created)
            ref = ConversationRef(
                contact="合成联系人", company="合成公司", job="合成职位",
            )
            xml = node(
                "".join((
                    node(node(text="合成问题",
                              resource_id="com.synthetic:id/tv_content_text"),
                         resource_id="message_item", message_id="in-1",
                         direction="inbound", bounds="[0,100][900,260]"),
                    node(node(text=reply_text,
                              resource_id="com.synthetic:id/tv_content_text"),
                         resource_id="message_item", message_id="out-sent",
                         direction="outbound", bounds="[0,280][900,440]"),
                    node(node(text=rejection,
                              resource_id="com.synthetic:id/tv_content_text"),
                         resource_id="message_item", message_id="in-reject",
                         direction="inbound", bounds="[0,460][900,620]"),
                )),
                at_top="true", at_bottom="true", bounds="[0,0][1080,2400]",
            )
            view = _view_from_xml(PageState(PageKind.CHAT), xml, ref)
            self.assertTrue(view.latest_tail_visible)
            self.assertTrue(view.history_start_visible)
            prepared = unread_capture.prepare_capture({
                "ctx": capture_ctx, "ref": ref,
                "conversation_key": self.conversation_key,
                "observation_key": observation_key,
                "capture_key": unread_capture._capture_key(observation_key),
                "decision_id": observation_id,
                "view": view,
                "history": {"messages": [], "reached_top": True},
            })
            capture, entries = prepared["capture"], prepared["entries"]
            self.assertEqual(capture["result"], "performed")
            self.assertEqual(
                [entry["direction"] for entry in entries],
                ["inbound", "outbound", "inbound"],
            )
            unread_capture.commit_capture(capture_ctx, observation_id, capture, entries)
            self.assertEqual(capture["evidence_saved_count"], 1)
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0], 3,
            )
            self.assertEqual(tuple(connection.execute(
                "SELECT * FROM hr_messages WHERE message_key = ?", (old["message_key"],),
            ).fetchone()), old_snapshot)
            new_inbound_key = _message_key(self.conversation_key, ("id", "in-reject"))
            self.assertEqual(connection.execute(
                "SELECT classification FROM hr_messages WHERE message_key = ?",
                (new_inbound_key,),
            ).fetchone()["classification"], "unread_hr_evidence_v1")
            unread_capture.commit_capture(capture_ctx, observation_id, capture, entries)
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0], 3,
            )
            self.assertEqual(tuple(connection.execute(
                "SELECT * FROM hr_messages WHERE message_key = ?", (old["message_key"],),
            ).fetchone()), old_snapshot)

            captured: dict[str, object] = {}

            def adapter(_view, _profile, _settings, *, disclosure_status, **kwargs):
                """记录决策输入披露状态与来源，并返回明确拒绝的无草稿决定。"""

                captured["disclosure_status"] = disclosure_status
                captured["message_origins"] = kwargs.get("message_origins")
                return SimpleNamespace(valid=True, decision=SimpleNamespace(
                    intent="rejected", response_mode="none", human_reason_codes=(),
                    sub_intents=(), evidence=(SimpleNamespace(message_key=new_inbound_key),),
                    used_fact_keys=(), missing_fact_keys=(), todo_required=False,
                    reply_text=None, profile_revision=0, prompt_version="", prompt_sha256="",
                ))

            runtime = _visual_runtime()
            runtime.ctx = capture_ctx
            runtime.profile = Profile(
                schema_version=1,
                source=ProfileSource(kind="fact_list_markdown", revision=0),
                identity=ProfileIdentity(
                    disclosure=DEFAULT_DISCLOSURE_TEXT,
                    first_reply_order="answer_then_disclose",
                ),
                keeps_contact=False, facts=[],
            )
            runtime.settings = Settings(
                llm_base_url="http://synthetic.test/v1",
                llm_model="synthetic-model", llm_api_key="synthetic-key",
            )
            runtime.decision_adapter = adapter
            runtime.holding_adapter = None
            runtime.authorize_delete_rejected = True
            runtime.authorize_replies = True
            node_obj = unread_graph._UnreadGraphNodes(runtime)
            decision = node_obj._decision_result(
                capture_ctx, capture, ref,
                prefetch=node_obj._decision_prefetch(capture_ctx, capture),
            )
            self.assertEqual(decision["status"], "ok", decision)
            self.assertEqual(captured["disclosure_status"], "disclosed")
            self.assertEqual(captured["message_origins"]["out-sent"], "verified_outbound")
            persisted = node_obj._persist_decision({
                "hr_decision_result": decision,
                "pending_decision_id": observation_id,
                "target_message_key": new_inbound_key,
            }, capture_ctx, capture)
            self.assertEqual(persisted["intent"], "rejected")
            self.assertTrue(persisted["decision_saved"])
            self.assertEqual(runtime.counts["decisions"], 1)

            delete_calls: list[ConversationRef] = []

            def fake_delete(target, *, timeout_s, before=None):
                """记录一次 B4 删除调用并返回已删除终态。"""

                delete_calls.append(target)
                return SimpleNamespace(
                    status="deleted", reason=None, effect_may_have_occurred=False,
                )

            listing = ListPage(
                items=(ConversationSummary(ref=ref),), filter_active=True,
                page=PageState(PageKind.MESSAGES), ui_xml="<synthetic/>",
            )
            runtime.actions = SimpleNamespace(
                boss_package="com.hpbr.bosszhipin",
                return_to=lambda target, *, timeout_s: PageState(kind=PageKind.MESSAGES),
                delete_conversation=fake_delete,
            )
            state = {
                "target": unread_graph.target_payload(ref),
                "conversation_key": self.conversation_key,
                "target_message_key": new_inbound_key,
                "pending_decision_id": observation_id,
                "capture_key": capture["capture_key"],
                "decision_saved": True,
                "intent": "rejected",
            }
            with patch.object(
                unread_nodes_exit, "_read_message_list", return_value=listing,
            ) as read_list:
                deleted = node_obj.rejected_delete(state)
            read_list.assert_called_once()
            self.assertEqual(delete_calls, [ref])
            self.assertEqual(runtime.counts["rejected_deleted"], 1)
            self.assertEqual(deleted["stage"], "rejected_deleted")
            self.assertTrue(deleted["rejected_delete_continue"])
            self.assertEqual(connection.execute(
                """SELECT action_result FROM workflow_decisions
                   WHERE decision_type = 'rejected_delete' ORDER BY id DESC LIMIT 1"""
            ).fetchone()["action_result"], "performed")
            self.assertEqual(connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?",
                (observation_id,),
            ).fetchone()["action_result"], "performed")
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0], 3,
            )
            self.assertEqual(tuple(connection.execute(
                "SELECT * FROM hr_messages WHERE message_key = ?", (old["message_key"],),
            ).fetchone()), old_snapshot)

    def test_confirmed_sent_rejects_unverified_or_ambiguous_evidence_without_writes(self):
        """零匹配、多匹配、哈希不符、目标不可见、尾部未证、身份异常等均保持 unknown 零写库。"""

        reply_text = "合成的 Inbox 回复"
        base_verify = {
            "unmatched_outbound_message_keys": ["synthetic-sent-out"],
            "unmatched_outbound_texts": [reply_text],
            "outbound_after_target_message_keys": ["synthetic-sent-out"],
            "outbound_after_target_texts": [reply_text],
            "outbound_after_target_contents": [reply_text],
        }
        cases = (
            ("zero_match", {
                "unmatched_outbound_message_keys": [],
                "unmatched_outbound_texts": [],
                "outbound_after_target_message_keys": [],
                "outbound_after_target_texts": [],
                "outbound_after_target_contents": [],
            }, "blocked", "outbound_matches_zero"),
            ("multiple_matches", {
                "unmatched_outbound_message_keys": ["k1", "k2"],
                "unmatched_outbound_texts": [reply_text, reply_text],
                "outbound_after_target_message_keys": ["k1", "k2"],
                "outbound_after_target_texts": [reply_text, reply_text],
                "outbound_after_target_contents": [reply_text, reply_text],
            }, "blocked", "outbound_matches_multiple"),
            ("hash_mismatch", {
                "unmatched_outbound_message_keys": ["synthetic-sent-out"],
                "unmatched_outbound_texts": ["合成的另一条回复"],
                "outbound_after_target_message_keys": ["synthetic-sent-out"],
                "outbound_after_target_texts": ["合成的另一条回复"],
                "outbound_after_target_contents": ["合成的另一条回复"],
            }, "blocked", "outbound_text_mismatch"),
            ("extra_unrecorded_outbound", {
                "unmatched_outbound_message_keys": ["k1", "k2"],
                "unmatched_outbound_texts": [reply_text, "合成的外部回复"],
                "outbound_after_target_message_keys": ["k1", "k2"],
                "outbound_after_target_texts": [reply_text, "合成的外部回复"],
                "outbound_after_target_contents": [reply_text, "合成的外部回复"],
            }, "blocked", "outbound_matches_multiple"),
            ("unmatched_extra_outbound", {
                "unmatched_outbound_message_keys": ["k1", "k2"],
            }, "blocked", "outbound_matches_multiple"),
            ("target_not_visible", {
                "target_inbound_visible": False,
                "unmatched_outbound_message_keys": [],
                "unmatched_outbound_texts": [],
                "outbound_after_target_message_keys": [],
                "outbound_after_target_texts": [],
                "outbound_after_target_contents": [],
            }, "blocked", "target_message_not_visible"),
            ("outbound_identity_unavailable", {
                "outbound_after_target_identity_unavailable": True,
                "unmatched_outbound_message_keys": [],
                "unmatched_outbound_texts": [],
                "outbound_after_target_message_keys": [],
                "outbound_after_target_texts": [],
                "outbound_after_target_contents": [],
            }, "blocked", "outbound_identity_unavailable"),
            ("invalid_outbound_key_whitespace", {
                "unmatched_outbound_message_keys": [" synthetic-sent-out "],
                "unmatched_outbound_texts": [reply_text],
                "outbound_after_target_message_keys": [" synthetic-sent-out "],
                "outbound_after_target_texts": [reply_text],
                "outbound_after_target_contents": [reply_text],
            }, "blocked", "outbound_identity_unavailable"),
            ("blank_outbound_content", {
                "unmatched_outbound_message_keys": ["synthetic-sent-out"],
                "unmatched_outbound_texts": [reply_text],
                "outbound_after_target_message_keys": ["synthetic-sent-out"],
                "outbound_after_target_texts": [reply_text],
                "outbound_after_target_contents": [""],
            }, "blocked", "outbound_text_mismatch"),
            ("budget_exhausted", {
                "budget_exhausted": True,
            }, "blocked", "budget_exhausted"),
            ("conversation_key_mismatch", {
                "conversation_key": "boss:contact:synthetic-other",
            }, "blocked", "hr_followup_reply_target_mismatch"),
            ("tail_incomplete", {
                "status": "unverified", "reason_code": "latest_tail_not_visible",
            }, "not_performed", "latest_tail_not_visible"),
            ("identity_mismatch", {
                "status": "blocked", "reason_code": "identity_mismatch",
            }, "blocked", "identity_mismatch"),
            ("evidence_unavailable", {
                "evidence_ref": None,
            }, "not_performed", "verification_evidence_unavailable"),
        )
        for name, overrides, expected_status, expected_reason in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                connection, _context, followup_id, decision_id, target_key = self._sent_fixture(
                    directory, f"op-sent-reject-{name}", reply_text=reply_text,
                )
                stack.callback(connection.close)
                before = connection.execute(
                    "SELECT decision_value FROM workflow_decisions WHERE id = ?", (decision_id,),
                ).fetchone()["decision_value"]
                reconcile = self._new_operation(connection, f"op-sent-reject-reconcile-{name}")
                actions = MagicMock()
                actions.device.serial = "synthetic-serial"
                values = dict(base_verify)
                values.update(overrides)
                verify_result = self._sent_verify_result(target_key, reply_text, **values)
                with patch(
                    "workflows.boss.inbox_reply.run_inbox_verify",
                    return_value=verify_result,
                ):
                    outcome = run_inbox_reconcile_reply(
                        InboxReconcileReplyInput(
                            item_id=self.conversation_key,
                            conversation_key=self.conversation_key,
                            decision_id=decision_id, contact_name="合成联系人",
                            company="合成公司", preview_hash=None,
                            serial="synthetic-serial", operation_id=reconcile.operation_id,
                            confirmed_sent=True, job="合成职位",
                        ), ctx=reconcile, actions=actions, timeout_s=10,
                    )
                self.assertEqual((outcome.status, outcome.reason_code),
                                 (expected_status, expected_reason))
                self.assertFalse(outcome.changed)
                row = connection.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "unknown")
                self.assertEqual(row["decision_value"], before)
                self.assertEqual(connection.execute(
                    """SELECT COUNT(*) FROM hr_messages
                       WHERE conversation_key = ? AND direction = 'outbound'""",
                    (self.conversation_key,),
                ).fetchone()[0], 0)
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?", (followup_id,),
                ).fetchone()["action_result"], "pending")

    def test_confirmed_sent_rejects_non_unknown_and_other_item_decision_before_device(self):
        """performed/reserved/non-unknown 或决定不属当前 item 时拒绝且零设备读取零写入。"""

        reply_text = "合成的 Inbox 回复"
        for name in ("performed", "reserved"):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                connection, context, request, _followup_id = self._database(
                    directory, f"op-sent-state-origin-{name}",
                )
                stack.callback(connection.close)
                if name == "performed":
                    case_decision_id, reserved = records.reserve_hr_followup_reply(
                        context, request.message_key, None,
                    )
                    self.assertTrue(reserved)
                    self.assertTrue(records.record_hr_followup_reply_result(
                        context, case_decision_id, "sent",
                        evidence=records.VerifiedOutbound(
                            message_key="synthetic-performed-out",
                            conversation_key=self.conversation_key, platform="boss",
                            direction="outbound", message_type="text",
                            content=reply_text, observed_at=context.now_local(),
                            classification="new_outbound_verified",
                        ),
                    ))
                else:
                    case_decision_id, reserved = records.reserve_hr_followup_reply(
                        context, request.message_key, None,
                    )
                    self.assertTrue(reserved)
                reconcile = self._new_operation(connection, f"op-sent-state-{name}")
                actions = MagicMock()
                actions.device.serial = "synthetic-serial"
                with patch("workflows.boss.inbox_reply.run_inbox_verify") as verify:
                    outcome = run_inbox_reconcile_reply(
                        InboxReconcileReplyInput(
                            item_id=self.conversation_key,
                            conversation_key=self.conversation_key,
                            decision_id=case_decision_id,
                            contact_name="合成联系人", company="合成公司",
                            preview_hash=None, serial="synthetic-serial",
                            operation_id=reconcile.operation_id,
                            confirmed_sent=True, job="合成职位",
                        ), ctx=reconcile, actions=actions, timeout_s=10,
                    )
                self.assertEqual(
                    (outcome.status, outcome.reason_code),
                    ("blocked", "hr_followup_reply_not_unknown"),
                )
                verify.assert_not_called()
                expected = "performed" if name == "performed" else "pending"
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (case_decision_id,),
                ).fetchone()["action_result"], expected)

        with self.subTest(case="other_item_decision"):
            with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                connection, context, _followup_id, _decision_id, _target_key = self._sent_fixture(
                    directory, "op-sent-other-origin", reply_text=reply_text,
                )
                stack.callback(connection.close)
                other_key = "boss:contact:synthetic-other-item"
                with transaction(connection):
                    insert_model(connection, HRConversation(
                        conversation_key=other_key, platform="boss",
                        contact_name="另一合成联系人", company="另一合成公司",
                        position="合成职位",
                    ))
                    insert_model(connection, HRMessage(
                        message_key="synthetic-other-in", conversation_key=other_key,
                        platform="boss", direction="inbound", message_type="text",
                        content="合成的另一会话问题", classification="unread_hr_evidence_v1",
                        observed_at="2026-12-20T10:00:00+08:00",
                    ))
                other_followup, created = records.save_hr_followup(
                    context, "synthetic-other-in", {
                        "message_key": "synthetic-other-in",
                        "original_question": "合成的另一会话问题",
                        "evidence": [{"message_key": "synthetic-other-in"}],
                        "intent": "uncertain", "sub_intents": [],
                        "reason_codes": ["other_review_required"],
                        "missing_fact_keys": [], "suggested_reply": reply_text,
                    },
                )
                self.assertTrue(created)
                other_decision, reserved = records.reserve_hr_followup_reply(
                    context, "synthetic-other-in", other_followup,
                    reply_sha256=sha256(reply_text.encode("utf-8")).hexdigest(),
                )
                self.assertTrue(reserved)
                self.assertTrue(records.record_hr_followup_reply_result(
                    context, other_decision, "unknown",
                ))
                reconcile = self._new_operation(connection, "op-sent-other-reconcile")
                actions = MagicMock()
                actions.device.serial = "synthetic-serial"
                with patch("workflows.boss.inbox_reply.run_inbox_verify") as verify:
                    outcome = run_inbox_reconcile_reply(
                        InboxReconcileReplyInput(
                            item_id=self.conversation_key,
                            conversation_key=self.conversation_key,
                            decision_id=other_decision, contact_name="合成联系人",
                            company="合成公司", preview_hash=None,
                            serial="synthetic-serial", operation_id=reconcile.operation_id,
                            confirmed_sent=True, job="合成职位",
                        ), ctx=reconcile, actions=actions, timeout_s=10,
                    )
                self.assertEqual((outcome.status, outcome.reason_code),
                                 ("blocked", "hr_followup_reply_target_mismatch"))
                verify.assert_not_called()
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (other_decision,),
                ).fetchone()["action_result"], "unknown")

    def test_freshness_only_reads_current_chat_without_scroll_or_navigation(self):
        """发送前 freshness 只读当前聊天一次，不导航、不滚动，保持输入后布局不变。"""

        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        inbound = self._message("in-1", MessageDirection.INBOUND, "合成问题")
        actions.read_conversation.return_value = ConversationView(
            ref=None, messages=(inbound,), read_scope="viewport",
            latest_tail_visible=None, context_ref="synthetic-evidence",
        )
        request = InboxVerifyInput(
            item_id=self.conversation_key, conversation_key=self.conversation_key,
            message_key=self.message_key, followup_id=0,
            contact_name="合成联系人", company="合成公司", preview_hash=None,
            serial="synthetic-serial", operation_id="op-freshness-only", job="合成职位",
        )
        result = run_inbox_verify(
            request, actions=actions, timeout_s=10, freshness_only=True,
        )
        self.assertEqual(result.status, "verified")
        self.assertEqual(result.evidence_ref, "synthetic-evidence")
        actions.read_conversation.assert_called_once()
        actions.inspect_page.assert_not_called()
        actions.locate_message.assert_not_called()
        actions.scroll_conversation.assert_not_called()
        actions.open_messages.assert_not_called()
        actions.read_conversation_list.assert_not_called()

        actions.read_conversation.return_value = ConversationView(
            ref=None, messages=(
                inbound, self._message("out-x", MessageDirection.OUTBOUND, "合成人工答复"),
            ), read_scope="viewport", latest_tail_visible=None,
            context_ref="synthetic-evidence",
        )
        external = run_inbox_verify(
            request, actions=actions, timeout_s=10, freshness_only=True,
        )
        self.assertEqual(external.status, "verified")
        self.assertEqual(external.reason_code, "answered_external")
        self.assertEqual(len(external.unmatched_outbound_message_keys), 1)
        actions.scroll_conversation.assert_not_called()

    def test_confirmed_not_sent_reconciles_unknown_and_retry_succeeds(self):
        """显式确认未发出且只读核对无出站时收敛 unknown，随后会话级重试发送成功。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, followup_id = self._database(
                directory, "op-confirm-origin",
            )
            stack.callback(connection.close)
            decision_id = self._unknown_reply_decision(context, followup_id)
            reconcile_context = self._new_operation(connection, "op-confirm-reconcile")
            actions = MagicMock()
            actions.device.serial = "synthetic-serial"
            with patch(
                "workflows.boss.inbox_reply.run_inbox_verify",
                return_value=self._verified(evidence_ref="synthetic-evidence"),
            ) as verify:
                outcome = run_inbox_reconcile_reply(
                    InboxReconcileReplyInput(
                        item_id=self.conversation_key, conversation_key=self.conversation_key,
                        decision_id=decision_id, contact_name="合成联系人", company="合成公司",
                        preview_hash=None, serial="synthetic-serial",
                        operation_id="op-confirm-reconcile", confirmed_not_sent=True,
                        job="合成职位",
                    ), ctx=reconcile_context, actions=actions, timeout_s=10,
                )
            self.assertEqual(outcome.status, "confirmed_not_sent", outcome.reason_code)
            self.assertTrue(outcome.changed)
            self.assertEqual(verify.call_count, 1)
            row = connection.execute(
                "SELECT action_result, action_taken, decision_value FROM workflow_decisions WHERE id = ?",
                (decision_id,),
            ).fetchone()
            self.assertEqual(row["action_result"], "not_performed")
            self.assertEqual(row["action_taken"], 0)
            payload = json.loads(row["decision_value"])
            self.assertEqual(payload["state"], "not_performed")
            self.assertEqual(payload["resolution"], "confirmed_not_sent")
            self.assertEqual(payload["transitions"][-1]["from"], "unknown")
            self.assertEqual(payload["transitions"][-1]["to"], "not_performed")
            self.assertEqual(
                payload["transitions"][-1]["reason"], "user_confirmed_not_sent",
            )
            self.assertFalse(has_unresolved_inbox_send(
                connection, self.conversation_key,
            ))

            retry_context = self._new_operation(connection, "op-confirm-retry")
            retry_request = InboxReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                message_key=self.message_key, followup_ids=(),
                contact_name="合成联系人", company="合成公司", preview_hash=None,
                serial="synthetic-serial", operation_id="op-confirm-retry", text=self.text,
                job="合成职位",
            )
            frames = [_send_chat_xml(), _send_chat_xml(input_text=self.text),
                      _send_chat_xml(outbound=(self.text,))]
            result, _device, _verify = self._request_run(
                connection, retry_context, retry_request, frames,
                [self._verified(), self._verified()],
            )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertNotEqual(result.reply_decision_id, decision_id)
            self.assertEqual(connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?",
                (result.reply_decision_id,),
            ).fetchone()["action_result"], "performed")
            outbound = connection.execute(
                """SELECT content FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound'""",
                (self.conversation_key,),
            ).fetchall()
            self.assertEqual([row["content"] for row in outbound], [self.text])

    def test_confirm_not_sent_refuses_outbound_or_unverified_evidence(self):
        """只读发现未记录出站或核对未通过时保持 unknown 并继续阻断重试。"""

        cases = (
            ("outbound", self._verified(
                outbound=("synthetic-unrecorded",), evidence_ref="synthetic-evidence",
            ), "blocked", "outbound_evidence_present"),
            ("blocked_identity", self._verified(
                status="blocked", reason="identity_mismatch",
            ), "blocked", "identity_mismatch"),
            ("unverified", self._verified(
                status="unverified", reason="latest_tail_not_visible",
            ), "not_performed", "latest_tail_not_visible"),
            ("no_evidence", self._verified(evidence_ref=None),
             "not_performed", "verification_evidence_unavailable"),
        )
        for name, verify_result, expected_status, expected_reason in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                connection, context, request, followup_id = self._database(
                    directory, f"op-refuse-origin-{name}",
                )
                stack.callback(connection.close)
                decision_id = self._unknown_reply_decision(context, followup_id)
                reconcile_context = self._new_operation(
                    connection, f"op-refuse-reconcile-{name}",
                )
                actions = MagicMock()
                actions.device.serial = "synthetic-serial"
                with patch(
                    "workflows.boss.inbox_reply.run_inbox_verify",
                    return_value=verify_result,
                ):
                    outcome = run_inbox_reconcile_reply(
                        InboxReconcileReplyInput(
                            item_id=self.conversation_key, conversation_key=self.conversation_key,
                            decision_id=decision_id, contact_name="合成联系人",
                            company="合成公司", preview_hash=None,
                            serial="synthetic-serial",
                            operation_id=f"op-refuse-reconcile-{name}",
                            confirmed_not_sent=True, job="合成职位",
                        ), ctx=reconcile_context, actions=actions, timeout_s=10,
                    )
                self.assertEqual(outcome.status, expected_status)
                self.assertEqual(outcome.reason_code, expected_reason)
                row = connection.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "unknown")
                self.assertEqual(json.loads(row["decision_value"])["state"], "unknown")

                retry_context = self._new_operation(connection, f"op-refuse-retry-{name}")
                retry = run_inbox_reply(
                    InboxReplyInput(
                        item_id=self.conversation_key, conversation_key=self.conversation_key,
                        message_key=self.message_key, followup_ids=(),
                        contact_name="合成联系人", company="合成公司", preview_hash=None,
                        serial="synthetic-serial",
                        operation_id=f"op-refuse-retry-{name}", text=self.text,
                        job="合成职位",
                    ), ctx=retry_context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
                self.assertEqual(retry.status, "blocked")
                self.assertEqual(retry.reason_code, "hr_followup_reply_unresolved")

    def test_confirm_not_sent_requires_explicit_flag_and_unknown_state(self):
        """未显式确认或决定不是 unknown 时拒绝构造/收敛，已发送记录保持不变。"""

        with self.assertRaises(ValueError):
            InboxReconcileReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                decision_id=1, contact_name="合成联系人", company="合成公司",
                preview_hash=None, serial="synthetic-serial", operation_id="op-no-confirm",
                confirmed_not_sent=False,
            )
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, followup_id = self._database(
                directory, "op-sent-origin",
            )
            stack.callback(connection.close)
            decision_id, created = records.reserve_hr_followup_reply(
                context, self.message_key, followup_id,
            )
            self.assertTrue(created)
            evidence = records.VerifiedOutbound(
                message_key="synthetic-sent-out", conversation_key=self.conversation_key,
                platform="boss", direction="outbound", message_type="text",
                content=self.text, observed_at=context.now_local(),
                classification="new_outbound_verified",
            )
            self.assertTrue(records.record_hr_followup_reply_result(
                context, decision_id, "sent", evidence=evidence,
            ))
            reconcile_context = self._new_operation(connection, "op-sent-reconcile")
            actions = MagicMock()
            actions.device.serial = "synthetic-serial"
            with patch("workflows.boss.inbox_reply.run_inbox_verify") as verify:
                outcome = run_inbox_reconcile_reply(
                    InboxReconcileReplyInput(
                        item_id=self.conversation_key, conversation_key=self.conversation_key,
                        decision_id=decision_id, contact_name="合成联系人", company="合成公司",
                        preview_hash=None, serial="synthetic-serial",
                        operation_id="op-sent-reconcile", confirmed_not_sent=True,
                        job="合成职位",
                    ), ctx=reconcile_context, actions=actions, timeout_s=10,
                )
            self.assertEqual(outcome.status, "blocked")
            self.assertEqual(outcome.reason_code, "hr_followup_reply_not_unknown")
            verify.assert_not_called()
            row = connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?", (decision_id,),
            ).fetchone()
            self.assertEqual(row["action_result"], "performed")

    def test_confirmed_not_sent_legacy_unknown_resumes_same_text_draft_once(self):
        """旧记录无原哈希时，确认时只读捕获残留草稿哈希；同文重试直接续发且只点一次。"""

        old_hash = sha256(self.text.encode("utf-8")).hexdigest()
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, _request, followup_id = self._database(
                directory, "op-draft-legacy-origin",
            )
            stack.callback(connection.close)
            _decision_id, payload = self._confirm_unknown_not_sent(
                connection, context, followup_id, residual_text=self.text,
                reply_text=None,
            )
            self.assertEqual(payload["residual_draft_sha256"], old_hash)
            retry_context = self._new_operation(connection, "op-draft-legacy-retry")
            retry_request = InboxReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                message_key=self.message_key, followup_ids=(),
                contact_name="合成联系人", company="合成公司", preview_hash=None,
                serial="synthetic-serial", operation_id="op-draft-legacy-retry",
                text=self.text, job="合成职位",
            )
            frames = [
                _send_chat_xml(input_text=self.text),
                _send_chat_xml(outbound=(self.text,)),
            ]
            result, device, _verify = self._request_run(
                connection, retry_context, retry_request, frames,
                [self._verified(), self._verified()],
            )
            self.assertEqual(result.status, "sent", result.reason_code)
            taps = [call for call in device.calls if call[0] == "tap"]
            self.assertEqual(len(taps), 1)
            self.assertEqual(taps[0][1:3], (990, 2075))
            self.assertEqual(
                [call for call in device.calls if call[0] == "input_text"], [],
            )

    def test_confirmed_not_sent_residual_draft_replaced_after_hash_match(self):
        """确认时观察到的旧草稿哈希匹配时，重试不同原文先清空再输入并单次发送。"""

        old_text = "合成旧草稿"
        new_text = "合成新回复"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, _request, followup_id = self._database(
                directory, "op-draft-replace-origin",
            )
            stack.callback(connection.close)
            _decision_id, payload = self._confirm_unknown_not_sent(
                connection, context, followup_id, residual_text=old_text,
                reply_text=old_text,
            )
            self.assertEqual(
                payload["reply_sha256"], sha256(old_text.encode("utf-8")).hexdigest(),
            )
            self.assertEqual(
                payload["residual_draft_sha256"], sha256(old_text.encode("utf-8")).hexdigest(),
            )
            retry_context = self._new_operation(connection, "op-draft-replace-retry")
            retry_request = InboxReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                message_key=self.message_key, followup_ids=(),
                contact_name="合成联系人", company="合成公司", preview_hash=None,
                serial="synthetic-serial", operation_id="op-draft-replace-retry",
                text=new_text, job="合成职位",
            )
            frames = [
                _send_chat_xml(input_text=old_text),
                _send_chat_xml(input_text=new_text),
                _send_chat_xml(outbound=(new_text,)),
            ]
            result, device, _verify = self._request_run(
                connection, retry_context, retry_request, frames,
                [self._verified(), self._verified()],
            )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual(
                [call[1] for call in device.calls if call[0] == "input_text"],
                [new_text],
            )
            self.assertEqual(device.input_replace_flags, [True])
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_confirmed_not_sent_unknown_phone_draft_still_blocks_zero_touch(self):
        """手机草稿与已确认哈希不符（用户另输入内容）时保持 draft_present 零触碰。"""

        confirmed_text = "合成已确认未发草稿"
        stranger_text = "合成陌生草稿"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, _request, followup_id = self._database(
                directory, "op-draft-block-origin",
            )
            stack.callback(connection.close)
            self._confirm_unknown_not_sent(
                connection, context, followup_id, residual_text=confirmed_text,
                reply_text=confirmed_text,
            )
            retry_context = self._new_operation(connection, "op-draft-block-retry")
            retry_request = InboxReplyInput(
                item_id=self.conversation_key, conversation_key=self.conversation_key,
                message_key=self.message_key, followup_ids=(),
                contact_name="合成联系人", company="合成公司", preview_hash=None,
                serial="synthetic-serial", operation_id="op-draft-block-retry",
                text="合成新的发送请求", job="合成职位",
            )
            frames = [_send_chat_xml(input_text=stranger_text)]
            result, device, _verify = self._request_run(
                connection, retry_context, retry_request, frames,
                [self._verified()],
            )
            self.assertEqual(result.status, "not_performed")
            self.assertEqual(result.reason_code, "draft_present")
            self.assertEqual(
                [call for call in device.calls if call[0] in {"tap", "input_text"}], [],
            )
            self.assertEqual(
                [call for call in device.calls if call[0] == "prepare_text_input"], [],
            )


    def test_default_flag_and_unreadable_observed_draft_still_reject_unknown_draft(self):
        """默认关闭或 verify 未读到草稿哈希时，任意未知草稿仍 draft_present 零触碰。"""

        draft_text = "合成未知草稿"
        draft_hash = sha256(draft_text.encode("utf-8")).hexdigest()
        cases = (
            ("flag_off_with_observed_draft", False, draft_hash),
            ("flag_on_with_unreadable_observed_draft", True, None),
        )
        for name, confirmed, observed in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                connection, context, request, _followup_id = self._database(
                    directory, "op-draft-reject-" + name,
                )
                stack.callback(connection.close)
                guarded = InboxReplyInput(
                    item_id=request.item_id, conversation_key=request.conversation_key,
                    message_key=request.message_key, followup_ids=request.followup_ids,
                    contact_name=request.contact_name, company=request.company,
                    preview_hash=request.preview_hash, serial=request.serial,
                    operation_id=request.operation_id, text=request.text,
                    job=request.job, confirmed_replace_draft=confirmed,
                )
                result, device, verify = self._request_run(
                    connection, context, guarded,
                    [_send_chat_xml(input_text=draft_text)],
                    [self._verified(draft_sha256=observed)],
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason_code, "draft_present")
                self.assertEqual(verify.call_count, 1)
                self.assertFalse(any(
                    call[0] in {"tap", "input_text", "prepare_text_input"}
                    for call in device.calls
                ))
                self.assertEqual(records.pending_hr_followup_count(connection), 1)
                row = connection.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (result.reply_decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "not_performed")
                self.assertNotIn("confirmed_replace_draft_sha256", json.loads(row["decision_value"]))
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'",
                ).fetchone()[0], 0)

    def test_confirmed_replace_draft_replaces_different_text_and_audits_hash_only(self):
        """显式确认且 verify 观察哈希未变时，清空旧草稿输入新文并单次发送，审计只存哈希。"""

        old_draft = "合成非本人留下的旧草稿"
        old_hash = sha256(old_draft.encode("utf-8")).hexdigest()
        reply_hash = sha256(self.text.encode("utf-8")).hexdigest()
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(
                directory, "op-confirmed-replace-diff",
            )
            stack.callback(connection.close)
            guarded = InboxReplyInput(
                item_id=request.item_id, conversation_key=request.conversation_key,
                message_key=request.message_key, followup_ids=request.followup_ids,
                contact_name=request.contact_name, company=request.company,
                preview_hash=request.preview_hash, serial=request.serial,
                operation_id=request.operation_id, text=request.text,
                job=request.job, confirmed_replace_draft=True,
            )
            frames = [
                _send_chat_xml(input_text=old_draft),
                _send_chat_xml(input_text=self.text),
                _send_chat_xml(outbound=(self.text,)),
            ]
            result, device, verify = self._request_run(
                connection, context, guarded, frames,
                [self._verified(draft_sha256=old_hash),
                 self._verified(draft_sha256=reply_hash)],
            )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(
                [call[1] for call in device.calls if call[0] == "input_text"],
                [self.text],
            )
            self.assertEqual(device.input_replace_flags, [True])
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)
            self.assertEqual(records.pending_hr_followup_count(connection), 0)
            row = connection.execute(
                "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                (result.reply_decision_id,),
            ).fetchone()
            self.assertEqual(row["action_result"], "performed")
            payload = json.loads(row["decision_value"])
            self.assertEqual(payload["confirmed_replace_draft_sha256"], old_hash)
            self.assertNotIn(old_draft, row["decision_value"])
            outbound = connection.execute(
                """SELECT content FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound'""",
                (self.conversation_key,),
            ).fetchall()
            self.assertEqual([entry["content"] for entry in outbound], [self.text])

    def test_confirmed_replace_draft_same_text_resumes_existing_draft_once(self):
        """确认清空的草稿与本次回复同文时沿用直接发送路径，不重新输入且只点一次。"""

        draft_hash = sha256(self.text.encode("utf-8")).hexdigest()
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(
                directory, "op-confirmed-replace-same",
            )
            stack.callback(connection.close)
            guarded = InboxReplyInput(
                item_id=request.item_id, conversation_key=request.conversation_key,
                message_key=request.message_key, followup_ids=request.followup_ids,
                contact_name=request.contact_name, company=request.company,
                preview_hash=request.preview_hash, serial=request.serial,
                operation_id=request.operation_id, text=request.text,
                job=request.job, confirmed_replace_draft=True,
            )
            frames = [
                _send_chat_xml(input_text=self.text),
                _send_chat_xml(outbound=(self.text,)),
            ]
            result, device, verify = self._request_run(
                connection, context, guarded, frames,
                [self._verified(draft_sha256=draft_hash),
                 self._verified(draft_sha256=draft_hash)],
            )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(
                [call for call in device.calls if call[0] == "input_text"], [],
            )
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
            row = connection.execute(
                "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                (result.reply_decision_id,),
            ).fetchone()
            self.assertEqual(row["action_result"], "performed")
            self.assertEqual(
                json.loads(row["decision_value"])["confirmed_replace_draft_sha256"],
                draft_hash,
            )

    def test_confirmed_replace_draft_rejects_changed_or_missing_draft_before_input(self):
        """确认后草稿在发送前改变/消失/变为其它哈希时 draft_present 零输入零点击。"""

        old_draft = "合成确认时的旧草稿"
        old_hash = sha256(old_draft.encode("utf-8")).hexdigest()
        other_draft = "合成期间出现的陌生草稿"
        old_xml = _send_chat_xml(input_text=old_draft)
        cases = (
            ("changed_before_read", [other_draft], None),
            ("missing_before_read", [""], None),
            ("changed_before_input", [old_draft], [old_xml, _send_chat_xml(input_text=other_draft)]),
            ("missing_before_input", [old_draft], [old_xml, _send_chat_xml()]),
        )
        for name, frame_texts, dumps in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                connection, context, request, _followup_id = self._database(
                    directory, "op-confirmed-reject-" + name,
                )
                stack.callback(connection.close)
                guarded = InboxReplyInput(
                    item_id=request.item_id, conversation_key=request.conversation_key,
                    message_key=request.message_key, followup_ids=request.followup_ids,
                    contact_name=request.contact_name, company=request.company,
                    preview_hash=request.preview_hash, serial=request.serial,
                    operation_id=request.operation_id, text=request.text,
                    job=request.job, confirmed_replace_draft=True,
                )
                frames = [
                    _send_chat_xml(input_text=text) for text in frame_texts
                ]
                result, device, verify = self._request_run(
                    connection, context, guarded, frames,
                    [self._verified(draft_sha256=old_hash)],
                    dump_snapshots=dumps,
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason_code, "draft_present")
                self.assertEqual(verify.call_count, 1)
                self.assertFalse(any(
                    call[0] in {"tap", "input_text"} for call in device.calls
                ))
                self.assertEqual(records.pending_hr_followup_count(connection), 1)
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'",
                ).fetchone()[0], 0)
                row = connection.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (result.reply_decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "not_performed")
                payload = json.loads(row["decision_value"])
                self.assertEqual(payload["confirmed_replace_draft_sha256"], old_hash)
                self.assertNotIn(old_draft, row["decision_value"])

    def test_confirmed_replace_draft_freshness_rejects_changed_draft_before_send_click(self):
        """发送前 freshness 必须仍见本次精确输入哈希；期间改稿/消失/回退均不点击发送。"""

        old_draft = "合成确认时的旧草稿"
        old_hash = sha256(old_draft.encode("utf-8")).hexdigest()
        cases = (
            ("changed_after_input", sha256("合成点击前又改的草稿".encode("utf-8")).hexdigest()),
            ("missing_after_input", None),
            ("reverted_to_old_draft", old_hash),
        )
        for name, freshness_draft in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                connection, context, request, _followup_id = self._database(
                    directory, "op-confirmed-fresh-" + name,
                )
                stack.callback(connection.close)
                guarded = InboxReplyInput(
                    item_id=request.item_id, conversation_key=request.conversation_key,
                    message_key=request.message_key, followup_ids=request.followup_ids,
                    contact_name=request.contact_name, company=request.company,
                    preview_hash=request.preview_hash, serial=request.serial,
                    operation_id=request.operation_id, text=request.text,
                    job=request.job, confirmed_replace_draft=True,
                )
                frames = [
                    _send_chat_xml(input_text=old_draft),
                    _send_chat_xml(input_text=self.text),
                ]
                result, device, verify = self._request_run(
                    connection, context, guarded, frames,
                    [self._verified(draft_sha256=old_hash),
                     self._verified(draft_sha256=freshness_draft)],
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason_code, "input_review_rejected")
                self.assertEqual(verify.call_count, 2)
                self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'",
                ).fetchone()[0], 0)
                row = connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (result.reply_decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "not_performed")
                self.assertEqual(records.pending_hr_followup_count(connection), 1)

    def test_confirmed_replace_draft_without_observed_draft_sends_normally(self):
        """verify 未观察到草稿时开启 flag 不改变正常空输入框发送路径且不写替换审计。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(
                directory, "op-confirmed-no-draft",
            )
            stack.callback(connection.close)
            guarded = InboxReplyInput(
                item_id=request.item_id, conversation_key=request.conversation_key,
                message_key=request.message_key, followup_ids=request.followup_ids,
                contact_name=request.contact_name, company=request.company,
                preview_hash=request.preview_hash, serial=request.serial,
                operation_id=request.operation_id, text=request.text,
                job=request.job, confirmed_replace_draft=True,
            )
            frames = [
                _send_chat_xml(),
                _send_chat_xml(input_text=self.text),
                _send_chat_xml(outbound=(self.text,)),
            ]
            result, device, verify = self._request_run(
                connection, context, guarded, frames,
                [self._verified(), self._verified()],
            )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(
                [call[1] for call in device.calls if call[0] == "input_text"],
                [self.text],
            )
            self.assertEqual(device.input_replace_flags, [False])
            row = connection.execute(
                "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                (result.reply_decision_id,),
            ).fetchone()
            self.assertEqual(row["action_result"], "performed")
            self.assertNotIn(
                "confirmed_replace_draft_sha256", json.loads(row["decision_value"]),
            )

    def _active_filter_actions(self, *, mode: str | None, restored=None,
                               clear_error: BossActionError | None = None,
                               views: list[ConversationView],
                               initial_listing: ListPage | None = None):
        """构造列表有激活筛选或指定初始列表且已打开目标聊天的假动作。"""

        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        actions.inspect_page.return_value = PageState(kind=PageKind.MESSAGES)
        actions.read_conversation_list.return_value = initial_listing or ListPage(
            items=(), page=PageState(kind=PageKind.MESSAGES),
            filter_active=True, filter_mode=mode, filter_source="existing_filter",
            ui_xml="<hierarchy/>",
        )
        if clear_error is not None:
            actions.restore_conversation_filter.side_effect = [
                clear_error, ListPage(
                    items=(), page=PageState(kind=PageKind.MESSAGES),
                    filter_active=True, filter_mode=mode, filter_source="existing_filter",
                    ui_xml="<hierarchy/>",
                ),
            ]
        else:
            actions.restore_conversation_filter.return_value = ListPage(
                items=(), page=PageState(kind=PageKind.MESSAGES),
                filter_active=False, filter_mode="all", filter_source="unfiltered",
                ui_xml="<hierarchy/>",
            )
        actions.locate_conversation.return_value = SimpleNamespace(
            status="found",
            summary=SimpleNamespace(ref=ConversationRef(
                contact="合成联系人", company="合成公司",
            )),
            budget_exhausted=False, scans=0,
        )
        actions.open_conversation.return_value = SimpleNamespace(
            page=PageState(kind=PageKind.CHAT),
        )
        actions.locate_message.return_value = SimpleNamespace(status="found")
        actions.read_conversation.side_effect = views
        actions.return_to.return_value = PageState(kind=PageKind.MESSAGES)
        if restored is not None:
            actions.set_conversation_filter.side_effect = restored
        elif mode is not None:
            actions.set_conversation_filter.return_value = ListPage(
                items=(), page=PageState(kind=PageKind.MESSAGES),
                filter_active=True, filter_mode=mode, filter_source=mode,
                ui_xml="<hierarchy/>",
            )
        return actions

    def _filter_error(self, reason: str) -> BossActionError:
        """构造不含真实现场的筛选动作错误。"""

        return BossActionError(
            reason=reason, page=PageState(kind=PageKind.MESSAGES),
            trace_id=None, operation_id="op-filter-synthetic",
        )

    def test_short_list_without_filter_control_sends_without_filter_restore(self):
        """短列表缺筛选控件按未筛选处理，inbox reply 正常发送且不误清除/恢复筛选。"""

        short_xml = _messages_xml().replace(
            '<node resource-id="tv_filter" text="筛选" clickable="true" '
            'bounds="[859,383][1025,457]"/>',
            "",
            1,
        )
        listing = messages.parse_conversation_list(PageState(PageKind.MESSAGES), short_xml)
        self.assertIs(listing.filter_active, False)
        self.assertEqual(listing.filter_source, "unfiltered")
        self.assertIn("filter_control_absent", listing.status_evidence)
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(
                directory, "op-short-list-send",
            )
            stack.callback(connection.close)
            base = [self._message("in-1", MessageDirection.INBOUND, "合成问题")]
            after_send = base + [
                self._message("out-manual", MessageDirection.OUTBOUND, self.text),
            ]
            actions = self._active_filter_actions(
                mode=None, views=[self._view(base), self._view(base), self._view(after_send)],
                initial_listing=listing,
            )
            calls: list[dict] = []
            with patch("workflows.boss.inbox_reply.send_text", side_effect=self._send_stub(calls)):
                result = run_inbox_reply(
                    request, ctx=context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual(result.filter_restore, "not_needed")
            self.assertEqual(len(calls), 1)
            actions.restore_conversation_filter.assert_not_called()
            actions.set_conversation_filter.assert_not_called()
            self.assertEqual(records.pending_hr_followup_count(connection), 0)

    def test_active_filter_unknown_mode_verify_and_send_leave_unfiltered(self):
        """模式未知的激活筛选下核对与发送正常完成，结束时如实记录未恢复原模式。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(
                directory, "op-filter-unknown",
            )
            stack.callback(connection.close)
            base = [self._message("in-1", MessageDirection.INBOUND, "合成问题")]
            after_send = base + [
                self._message("out-manual", MessageDirection.OUTBOUND, self.text),
            ]
            actions = self._active_filter_actions(
                mode=None, views=[self._view(base), self._view(base), self._view(after_send)],
            )
            calls: list[dict] = []
            with patch("workflows.boss.inbox_reply.send_text", side_effect=self._send_stub(calls)):
                result = run_inbox_reply(
                    request, ctx=context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual(result.filter_restore, "not_restored_original_mode_unknown")
            self.assertEqual(len(calls), 1)
            actions.restore_conversation_filter.assert_called_once()
            self.assertFalse(
                actions.restore_conversation_filter.call_args.kwargs["original_active"],
            )
            actions.set_conversation_filter.assert_not_called()
            actions.return_to.assert_not_called()
            self.assertEqual(records.pending_hr_followup_count(connection), 0)

    def test_active_filter_known_mode_restores_after_sent(self):
        """原模式明确为 unread 时发送成功后回列表重新应用并确认原筛选。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(
                directory, "op-filter-known",
            )
            stack.callback(connection.close)
            base = [self._message("in-1", MessageDirection.INBOUND, "合成问题")]
            after_send = base + [
                self._message("out-manual", MessageDirection.OUTBOUND, self.text),
            ]
            actions = self._active_filter_actions(
                mode="unread",
                views=[self._view(base), self._view(base), self._view(after_send)],
            )
            calls: list[dict] = []
            with patch("workflows.boss.inbox_reply.send_text", side_effect=self._send_stub(calls)):
                result = run_inbox_reply(
                    request, ctx=context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
            self.assertEqual(result.status, "sent", result.reason_code)
            self.assertEqual(result.filter_restore, "restored")
            actions.set_conversation_filter.assert_called_once()
            self.assertEqual(actions.set_conversation_filter.call_args.args[0], "unread")
            calls_order = [call[0] for call in actions.method_calls]
            self.assertLess(calls_order.index("return_to"), calls_order.index("set_conversation_filter"))

    def test_active_filter_restore_failure_after_sent_keeps_sent_warning(self):
        """文本已发送但原筛选恢复失败时保留 sent，并显式附加 filter_restore=failed。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(
                directory, "op-filter-restore-fail",
            )
            stack.callback(connection.close)
            base = [self._message("in-1", MessageDirection.INBOUND, "合成问题")]
            after_send = base + [
                self._message("out-manual", MessageDirection.OUTBOUND, self.text),
            ]
            actions = self._active_filter_actions(
                mode="unread", restored=self._filter_error("filter_option_unavailable"),
                views=[self._view(base), self._view(base), self._view(after_send)],
            )
            calls: list[dict] = []
            with patch("workflows.boss.inbox_reply.send_text", side_effect=self._send_stub(calls)):
                result = run_inbox_reply(
                    request, ctx=context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
            self.assertEqual(result.status, "sent")
            self.assertIsNone(result.reason_code)
            self.assertEqual(result.filter_restore, "failed")
            self.assertEqual(len(calls), 1)

    def test_active_filter_clear_failure_blocks_before_send(self):
        """筛选清除本身失败时以真实原因 blocked，不进入发送。"""

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, context, request, _followup_id = self._database(
                directory, "op-filter-clear-fail",
            )
            stack.callback(connection.close)
            actions = self._active_filter_actions(
                mode=None, clear_error=self._filter_error("filter_cancel_control_unavailable"),
                views=[self._view([])],
            )
            calls: list[dict] = []
            with patch("workflows.boss.inbox_reply.send_text", side_effect=self._send_stub(calls)):
                result = run_inbox_reply(
                    request, ctx=context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.reason_code, "filter_cancel_control_unavailable")
            self.assertEqual(calls, [])
            actions.locate_conversation.assert_not_called()

    def _history_view(
        self, messages: list[Message], *, tail: bool | None = None,
        top: bool = False, missing: tuple[str, ...] = (),
        context_ref: str | None = "synthetic-evidence",
    ) -> ConversationView:
        """构造历史扫描用合成视口，保留重叠、边界与不完整标记。"""

        return ConversationView(
            ref=None, messages=tuple(messages), read_scope="viewport",
            latest_tail_visible=tail, history_start_visible=top,
            missing_or_truncated=missing, context_ref=context_ref,
        )

    def _history_actions(
        self, tail_view: ConversationView, scroll_views: list[ConversationView],
    ) -> MagicMock:
        """构造只读历史滚动假动作：首次读取尾部，向上按脚本返回历史视口。"""

        actions = self._real_verify_actions([tail_view])
        actions.scroll_conversation.side_effect = list(scroll_views)
        return actions

    def _assert_history_scroll(self, call) -> None:
        """断言已发送历史扫描向上滚动使用小跨度与慢时长，避免惯性跳屏。"""

        self.assertEqual(call.args[0], "up")
        self.assertEqual(call.kwargs.get("swipe_fraction"), _HISTORY_SCAN_SWIPE_FRACTION)
        self.assertEqual(
            call.kwargs.get("swipe_duration_ms"), _HISTORY_SCAN_SWIPE_DURATION_MS,
        )
        self.assertTrue(0.1 <= _HISTORY_SCAN_SWIPE_FRACTION <= 0.2)
        self.assertTrue(800 <= _HISTORY_SCAN_SWIPE_DURATION_MS <= 1000)

    def _run_confirmed_sent(
        self, connection, decision_id: int, actions: MagicMock, *,
        operation_id: str, timeout_s: float = 10,
    ):
        """以显式已发送模式运行收敛，并替换发送入口断言零发送。"""

        reconcile = self._new_operation(connection, operation_id)
        with patch("workflows.boss.inbox_reply.send_text") as send_text:
            outcome = run_inbox_reconcile_reply(
                InboxReconcileReplyInput(
                    item_id=self.conversation_key,
                    conversation_key=self.conversation_key,
                    decision_id=decision_id, contact_name="合成联系人",
                    company="合成公司", preview_hash=None,
                    serial="synthetic-serial", operation_id=reconcile.operation_id,
                    confirmed_sent=True, job="合成职位",
                ), ctx=reconcile, actions=actions, timeout_s=timeout_s,
            )
        return outcome, send_text

    def _assert_confirmed_sent_history_converged(
        self, connection, actions: MagicMock, outcome, send_text: MagicMock, *,
        decision_id: int, followup_id: int, expected_key: str,
        reply_text: str, expected_outbound_total: int,
        expected_scroll_calls: int,
    ) -> None:
        """核对确认已发送历史扫描收敛结果、唯一新增出站与零发送。"""

        send_text.assert_not_called()
        self.assertEqual(
            (outcome.status, outcome.reason_code), ("confirmed_sent", None),
        )
        self.assertTrue(outcome.changed)
        self.assertEqual(actions.read_conversation.call_count, 1)
        self.assertEqual(
            actions.scroll_conversation.call_count, expected_scroll_calls,
        )
        for call in actions.scroll_conversation.call_args_list:
            self._assert_history_scroll(call)
        self.assertEqual(
            connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?",
                (decision_id,),
            ).fetchone()["action_result"],
            "performed",
        )
        payload = json.loads(connection.execute(
            "SELECT decision_value FROM workflow_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()["decision_value"])
        self.assertEqual(payload["state"], "sent")
        self.assertEqual(payload["resolution"], "confirmed_sent")
        self.assertEqual(payload["outbound_message_key"], expected_key)
        self.assertEqual(payload["sent_verification"]["target_inbound_visible"], True)
        outbound = connection.execute(
            """SELECT message_key, content, classification FROM hr_messages
               WHERE conversation_key = ? AND direction = 'outbound'""",
            (self.conversation_key,),
        ).fetchall()
        self.assertEqual(len(outbound), expected_outbound_total)
        added = [row for row in outbound if row["message_key"] == expected_key]
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["content"], reply_text)
        self.assertEqual(added[0]["classification"], "new_outbound_verified")
        self.assertEqual(
            connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?",
                (followup_id,),
            ).fetchone()["action_result"],
            "answered",
        )
        self.assertFalse(has_unresolved_inbox_send(connection, self.conversation_key))

    def test_confirmed_sent_scans_long_history_and_converges_without_sending(self):
        """目标旧入站与最新回复隔多屏时按重叠历史收集并仅收敛 sent。"""

        reply_text = "合成的历史回复\n第二行 "
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-confirmed-sent-history-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            with transaction(connection):
                insert_model(connection, HRMessage(
                    message_key="boss:unread:outbound:known-history",
                    conversation_key=self.conversation_key,
                    platform="boss", direction="outbound", message_type="text",
                    content="合成自动回复", classification="new_outbound_verified",
                    reason_code="unread_hr_reply_verified",
                    observed_at="2026-12-20T10:05:00+08:00",
                ))
            target = self._message("in-1", MessageDirection.INBOUND, "合成问题")
            system_line = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="12-24 16:43 系统记录",
                timestamp_text="16:43",
            )
            wx_card = Message(
                message_id="card-1", direction=MessageDirection.OUTBOUND,
                type=MessageType.CARD, content="合成微信卡片",
                timestamp_text="18:01",
            )
            known = self._message("known-1", MessageDirection.OUTBOUND, "合成自动回复")
            notice = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.UNKNOWN, content="12-25 08:41 简历已读",
                timestamp_text="08:41",
            )
            reply = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content=reply_text,
                timestamp_text="21:33",
            )
            full_history = [target, system_line, wx_card, known, notice, reply]
            views = [
                self._history_view([notice, reply], tail=True),
                self._history_view([known, notice]),
                self._history_view([system_line, wx_card, known]),
                self._history_view([target, system_line]),
            ]
            actions = self._history_actions(views[0], views[1:])
            outcome, send_text = self._run_confirmed_sent(
                connection, decision_id, actions,
                operation_id="op-confirmed-sent-history-reconcile",
            )
            ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
            expected_key = outbound_message_key_for_view(
                ref, self.conversation_key, full_history, 5,
            )
            self._assert_confirmed_sent_history_converged(
                connection, actions, outcome, send_text,
                decision_id=decision_id, followup_id=followup_id,
                expected_key=expected_key, reply_text=reply_text,
                expected_outbound_total=2, expected_scroll_calls=3,
            )

            repeat_actions = MagicMock()
            repeat_actions.device.serial = "synthetic-serial"
            repeated, repeat_send = self._run_confirmed_sent(
                connection, decision_id, repeat_actions,
                operation_id="op-confirmed-sent-history-repeat",
            )
            repeat_send.assert_not_called()
            self.assertEqual(
                (repeated.status, repeated.reason_code),
                ("confirmed_sent", "already_closed"),
            )
            self.assertFalse(repeated.changed)
            repeat_actions.read_conversation.assert_not_called()
            repeat_actions.inspect_page.assert_not_called()
            repeat_actions.scroll_conversation.assert_not_called()

    def test_confirmed_sent_scans_clipped_boundary_history_and_converges_without_sending(self):
        """边界裁切局部行不阻塞多屏历史收集，完整重叠仍唯一收敛 sent 且幂等。"""

        reply_text = "合成的边界裁切历史回复\n第二行 "
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-clipped-history-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            with transaction(connection):
                insert_model(connection, HRMessage(
                    message_key="boss:unread:outbound:known-history",
                    conversation_key=self.conversation_key,
                    platform="boss", direction="outbound", message_type="text",
                    content="合成自动回复", classification="new_outbound_verified",
                    reason_code="unread_hr_reply_verified",
                    observed_at="2026-12-20T10:05:00+08:00",
                ))
            target = self._message("in-1", MessageDirection.INBOUND, "合成问题")
            date_line = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="12-24 16:43 日期分隔",
                timestamp_text="16:43",
            )
            wx_card = Message(
                message_id="card-1", direction=MessageDirection.OUTBOUND,
                type=MessageType.CARD, content="合成微信名片",
                timestamp_text="18:01",
            )
            known = self._message("known-1", MessageDirection.OUTBOUND, "合成自动回复")
            date_line_2 = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="12-25 08:40 日期分隔",
                timestamp_text="08:40",
            )
            notice = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.UNKNOWN, content="12-25 08:41 简历已读",
                timestamp_text="08:41",
            )
            reply = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content=reply_text,
                timestamp_text="21:33",
            )
            unknown_slice = Message(
                message_id=None, direction=MessageDirection.UNKNOWN,
                type=MessageType.UNKNOWN, content=None,
            )
            full_history = [
                target, date_line, wx_card, known, date_line_2, notice, reply,
            ]
            views = [
                self._history_view([
                    replace(wx_card, boundary_clipped=True), known, date_line_2, notice, reply,
                ], tail=True),
                self._history_view([
                    replace(unknown_slice, boundary_clipped=True),
                    date_line, wx_card, known,
                    replace(notice, boundary_clipped=True),
                ], missing=("message_type_unresolved",)),
                self._history_view([
                    replace(unknown_slice, boundary_clipped=True), target, date_line,
                    replace(wx_card, boundary_clipped=True),
                ], missing=("message_type_unresolved",)),
            ]
            actions = self._history_actions(views[0], views[1:])
            outcome, send_text = self._run_confirmed_sent(
                connection, decision_id, actions,
                operation_id="op-clipped-history-reconcile",
            )
            ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
            expected_key = outbound_message_key_for_view(
                ref, self.conversation_key, full_history, 6,
            )
            self._assert_confirmed_sent_history_converged(
                connection, actions, outcome, send_text,
                decision_id=decision_id, followup_id=followup_id,
                expected_key=expected_key, reply_text=reply_text,
                expected_outbound_total=2, expected_scroll_calls=2,
            )

            repeat_actions = MagicMock()
            repeat_actions.device.serial = "synthetic-serial"
            repeated, repeat_send = self._run_confirmed_sent(
                connection, decision_id, repeat_actions,
                operation_id="op-clipped-history-repeat",
            )
            repeat_send.assert_not_called()
            self.assertEqual(
                (repeated.status, repeated.reason_code),
                ("confirmed_sent", "already_closed"),
            )
            self.assertFalse(repeated.changed)
            repeat_actions.read_conversation.assert_not_called()
            repeat_actions.scroll_conversation.assert_not_called()

    def test_confirmed_sent_tolerates_real_clipped_empty_card_and_unknown_card_history(self):
        """真机式首部无标记空卡片残片与合法未知方向卡片进入完整历史并收敛 sent 且幂等。"""

        reply_text = "合成的真机式历史回复\n第二行 "
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-unknown-card-history-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            target = self._message("in-1", MessageDirection.INBOUND, "合成问题")
            early_system = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="12-24 16:43 日期分隔",
                timestamp_text="16:43",
            )
            wechat_request = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="已请求交换微信",
                timestamp_text="18:00",
            )
            phone_request = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="已请求交换电话",
                timestamp_text="18:01",
            )
            wx_card = Message(
                message_id=None, direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content="合成微信名片",
                bounds=(44, 520, 700, 700),
            )
            date_line = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="12-25 08:40 日期分隔",
                timestamp_text="08:40",
            )
            resume_status = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="简历已查看",
                timestamp_text="08:41",
            )
            reply = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content=reply_text,
                timestamp_text="21:33",
            )

            def boundary_empty_card():
                """构造真机视口仅露局部、bounds 已在视口内的空卡片残片。"""

                return Message(
                    message_id=None, direction=MessageDirection.UNKNOWN,
                    type=MessageType.CARD, content=None,
                    bounds=(0, 427, 1080, 506), boundary_clipped=False,
                )

            full_history = [
                target, early_system, wechat_request, phone_request,
                wx_card, date_line, resume_status, reply,
            ]
            views = [
                self._history_view([
                    boundary_empty_card(), wechat_request, phone_request,
                    wx_card, date_line, resume_status, reply,
                ], tail=True),
                self._history_view([
                    boundary_empty_card(), early_system, wechat_request,
                    phone_request, wx_card, boundary_empty_card(),
                ]),
                self._history_view([
                    boundary_empty_card(), target, early_system,
                ]),
            ]
            actions = self._history_actions(views[0], views[1:])
            outcome, send_text = self._run_confirmed_sent(
                connection, decision_id, actions,
                operation_id="op-unknown-card-history-reconcile",
            )
            ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
            expected_key = outbound_message_key_for_view(
                ref, self.conversation_key, full_history, 7,
            )
            self._assert_confirmed_sent_history_converged(
                connection, actions, outcome, send_text,
                decision_id=decision_id, followup_id=followup_id,
                expected_key=expected_key, reply_text=reply_text,
                expected_outbound_total=1, expected_scroll_calls=2,
            )

            repeat_actions = MagicMock()
            repeat_actions.device.serial = "synthetic-serial"
            repeated, repeat_send = self._run_confirmed_sent(
                connection, decision_id, repeat_actions,
                operation_id="op-unknown-card-history-repeat",
            )
            repeat_send.assert_not_called()
            self.assertEqual(
                (repeated.status, repeated.reason_code),
                ("confirmed_sent", "already_closed"),
            )
            self.assertFalse(repeated.changed)
            repeat_actions.read_conversation.assert_not_called()
            repeat_actions.scroll_conversation.assert_not_called()

    def test_confirmed_sent_slow_small_history_scrolls_progressively_across_big_cards(self):
        """多屏大卡片/系统行/空裁切边界按小步慢滚逐屏重叠到旧目标并原子收敛。"""

        reply_text = "合成的慢速历史回复\n第二行 "
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-slow-history-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            target = self._message("in-1", MessageDirection.INBOUND, "合成问题")
            big_card = Message(
                message_id="big-card-1", direction=MessageDirection.OUTBOUND,
                type=MessageType.CARD, content="合成大卡片消息",
                bounds=(40, 300, 1000, 1300),
            )
            date_line = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="12-24 16:43 日期分隔",
                timestamp_text="16:43",
            )
            wx_card = Message(
                message_id=None, direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content="合成微信名片",
                bounds=(44, 520, 700, 700),
            )
            big_card_2 = Message(
                message_id="big-card-2", direction=MessageDirection.OUTBOUND,
                type=MessageType.CARD, content="合成第二张大卡片",
                bounds=(40, 200, 1000, 1200),
            )
            notice = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="12-25 08:41 简历已读",
                timestamp_text="08:41",
            )
            reply = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content=reply_text,
                timestamp_text="21:33",
            )

            def empty_clipped_card() -> Message:
                """构造视口边界仅露局部且 XML 裁切后无正文的空卡片残片。"""

                return Message(
                    message_id=None, direction=MessageDirection.UNKNOWN,
                    type=MessageType.CARD, content=None,
                    bounds=(0, 427, 1080, 506),
                )

            full_history = [
                target, big_card, date_line, wx_card, big_card_2, notice, reply,
            ]
            views = [
                self._history_view([
                    empty_clipped_card(), wx_card, big_card_2, notice, reply,
                ], tail=True),
                self._history_view([
                    empty_clipped_card(), date_line, wx_card, big_card_2,
                    empty_clipped_card(),
                ]),
                self._history_view([
                    empty_clipped_card(), target, big_card, date_line,
                    empty_clipped_card(),
                ]),
            ]
            actions = self._history_actions(views[0], views[1:])
            outcome, send_text = self._run_confirmed_sent(
                connection, decision_id, actions,
                operation_id="op-slow-history-reconcile",
            )
            send_text.assert_not_called()
            self.assertEqual(
                (outcome.status, outcome.reason_code), ("confirmed_sent", None),
            )
            self.assertTrue(outcome.changed)
            self.assertEqual(actions.read_conversation.call_count, 1)
            self.assertEqual(actions.scroll_conversation.call_count, 2)
            for call in actions.scroll_conversation.call_args_list:
                self._assert_history_scroll(call)
            payload = json.loads(connection.execute(
                "SELECT decision_value FROM workflow_decisions WHERE id = ?",
                (decision_id,),
            ).fetchone()["decision_value"])
            ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
            expected_key = outbound_message_key_for_view(
                ref, self.conversation_key, full_history, 6,
            )
            self.assertEqual(payload["state"], "sent")
            self.assertEqual(payload["resolution"], "confirmed_sent")
            self.assertEqual(payload["outbound_message_key"], expected_key)
            self.assertEqual(
                connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (followup_id,),
                ).fetchone()["action_result"],
                "answered",
            )
            outbound = connection.execute(
                """SELECT message_key, content, classification FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound'""",
                (self.conversation_key,),
            ).fetchall()
            self.assertEqual(len(outbound), 1)
            self.assertEqual(outbound[0]["message_key"], expected_key)
            self.assertEqual(outbound[0]["content"], reply_text)
            self.assertEqual(outbound[0]["classification"], "new_outbound_verified")
            self.assertFalse(has_unresolved_inbox_send(connection, self.conversation_key))

            repeat_actions = MagicMock()
            repeat_actions.device.serial = "synthetic-serial"
            repeated, repeat_send = self._run_confirmed_sent(
                connection, decision_id, repeat_actions,
                operation_id="op-slow-history-repeat",
            )
            repeat_send.assert_not_called()
            self.assertEqual(
                (repeated.status, repeated.reason_code),
                ("confirmed_sent", "already_closed"),
            )
            repeat_actions.read_conversation.assert_not_called()
            repeat_actions.scroll_conversation.assert_not_called()

    def test_confirmed_sent_bridges_clipped_cards_long_messages_and_bounce(self):
        """大卡片/长消息边界锚点、回弹与视口高度变化均只读收敛且不重放。"""

        reply_text = "合成的边界锚点历史回复\n第二行 "
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-anchor-history-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            target = self._message("in-1", MessageDirection.INBOUND, "合成问题")
            big_card = Message(
                message_id="big-card-1", direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content="合成职位详情大卡片",
                bounds=(0, 0, 1080, 1800),
            )
            long_message = Message(
                message_id="long-in-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT,
                content="合成超长历史消息\n" + "\n".join(
                    f"虚构长消息第{index}段" for index in range(1, 25)
                ),
                bounds=(40, 0, 1000, 2500),
            )
            date_line = Message(
                message_id=None, direction=MessageDirection.SYSTEM,
                type=MessageType.TEXT, content="12-25 09:00 日期分隔",
                timestamp_text="09:00",
            )
            reply = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content=reply_text,
                timestamp_text="21:33",
            )
            full_history = [target, big_card, long_message, date_line, reply]
            views = [
                self._history_view([
                    replace(long_message, boundary_clipped=True), date_line, reply,
                ], tail=True),
                self._history_view([
                    replace(big_card, boundary_clipped=True),
                    replace(long_message, boundary_clipped=True),
                ]),
                self._history_view([
                    target, replace(big_card, boundary_clipped=True),
                ]),
            ]
            actions = self._history_actions(views[0], views[1:])
            outcome, send_text = self._run_confirmed_sent(
                connection, decision_id, actions,
                operation_id="op-anchor-history-reconcile",
            )
            ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
            expected_key = outbound_message_key_for_view(
                ref, self.conversation_key, full_history, 4,
            )
            self._assert_confirmed_sent_history_converged(
                connection, actions, outcome, send_text,
                decision_id=decision_id, followup_id=followup_id,
                expected_key=expected_key, reply_text=reply_text,
                expected_outbound_total=1, expected_scroll_calls=2,
            )
            actions.tap.assert_not_called()
            actions.send_text.assert_not_called()
            actions.input_text.assert_not_called()

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-bounce-history-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            target = self._message("in-1", MessageDirection.INBOUND, "合成问题")
            m2 = self._message("m-2", MessageDirection.INBOUND, "合成较早消息")
            m3 = self._message("m-3", MessageDirection.INBOUND, "合成中间消息")
            m4 = self._message("m-4", MessageDirection.INBOUND, "合成较新消息")
            reply = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content=reply_text,
                timestamp_text="21:33",
            )
            full_history = [target, m2, m3, m4, reply]
            views = [
                self._history_view([m3, m4, reply], tail=True),
                self._history_view([m3, m4, reply]),
                self._history_view([target, m2, m3]),
            ]
            actions = self._history_actions(views[0], views[1:])
            outcome, send_text = self._run_confirmed_sent(
                connection, decision_id, actions,
                operation_id="op-bounce-history-reconcile",
            )
            ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
            expected_key = outbound_message_key_for_view(
                ref, self.conversation_key, full_history, 4,
            )
            self._assert_confirmed_sent_history_converged(
                connection, actions, outcome, send_text,
                decision_id=decision_id, followup_id=followup_id,
                expected_key=expected_key, reply_text=reply_text,
                expected_outbound_total=1, expected_scroll_calls=2,
            )

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-bounce-seen-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            target = self._message("in-1", MessageDirection.INBOUND, "合成问题")
            m2 = self._message("m-2", MessageDirection.INBOUND, "合成较早消息")
            m3 = self._message("m-3", MessageDirection.INBOUND, "合成中间消息")
            m4 = self._message("m-4", MessageDirection.INBOUND, "合成较新消息")
            reply = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content=reply_text,
                timestamp_text="21:33",
            )
            full_history = [target, m2, m3, m4, reply]
            tail_view = self._history_view([m4, reply], tail=True)
            views = [
                tail_view,
                self._history_view([m2, m3, m4]),
                tail_view,
                self._history_view([target, m2]),
            ]
            actions = self._history_actions(views[0], views[1:])
            outcome, send_text = self._run_confirmed_sent(
                connection, decision_id, actions,
                operation_id="op-bounce-seen-reconcile",
            )
            ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
            expected_key = outbound_message_key_for_view(
                ref, self.conversation_key, full_history, 4,
            )
            self._assert_confirmed_sent_history_converged(
                connection, actions, outcome, send_text,
                decision_id=decision_id, followup_id=followup_id,
                expected_key=expected_key, reply_text=reply_text,
                expected_outbound_total=1, expected_scroll_calls=3,
            )

    def test_confirmed_sent_paginates_large_cards_between_messages_without_gap(self):
        """大卡片分页夹多条消息/连续无文本节点/跨屏出站按锚点拼接并唯一收敛。"""

        reply_text = "合成的跨卡片历史回复\n第二行 "
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-card-pagination-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            target = self._message("in-1", MessageDirection.INBOUND, "合成问题")
            job_card = Message(
                message_id=None, direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content="合成职位详情大卡片：岗位与公司",
                bounds=(0, 0, 1080, 1300),
            )
            between_one = self._message("in-2", MessageDirection.INBOUND, "卡片之间的问题")
            textless_one = Message(
                message_id=None, direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content=None, bounds=(0, 500, 1080, 900),
            )
            textless_two = Message(
                message_id="empty-card-1", direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content=None, bounds=(0, 900, 1080, 1200),
            )
            contact_card = Message(
                message_id=None, direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content="合成联系人名片卡片：张三",
                bounds=(40, 300, 900, 1500),
            )
            between_two = self._message("in-3", MessageDirection.INBOUND, "另一张卡片之间的问题")
            pk_card = Message(
                message_id="pk-card-1", direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content="合成竞争者PK卡片",
                bounds=(40, 100, 1040, 1600),
            )
            reply = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content=reply_text,
                timestamp_text="21:33",
            )
            full_history = [
                target, job_card, between_one, textless_one, textless_two,
                contact_card, between_two, pk_card, reply,
            ]
            views = [
                self._history_view([
                    replace(
                        contact_card,
                        content="合成联系人名片卡片：张三", boundary_clipped=True,
                    ),
                    between_two, pk_card, reply,
                ], tail=True),
                self._history_view([
                    job_card, between_one, textless_one, textless_two,
                    replace(
                        contact_card,
                        content="合成联系人名片卡片", boundary_clipped=True,
                    ),
                ]),
                self._history_view([
                    target, replace(job_card, boundary_clipped=True),
                ]),
            ]
            actions = self._history_actions(views[0], views[1:])
            outcome, send_text = self._run_confirmed_sent(
                connection, decision_id, actions,
                operation_id="op-card-pagination-reconcile",
            )
            ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
            expected_key = outbound_message_key_for_view(
                ref, self.conversation_key, full_history, 8,
            )
            self._assert_confirmed_sent_history_converged(
                connection, actions, outcome, send_text,
                decision_id=decision_id, followup_id=followup_id,
                expected_key=expected_key, reply_text=reply_text,
                expected_outbound_total=1, expected_scroll_calls=2,
            )
            self.assertFalse(any(
                call.args and call.args[0] != "up"
                for call in actions.scroll_conversation.call_args_list
            ))

    def test_confirmed_sent_scans_from_bottom_viewport_across_cards_metadata_and_clipping(self):
        """底部初始视口含待核对出站/大卡片/元数据时多步向上扫描到上一屏目标入站。"""

        reply_text = "合成的底部待核对回复\n第二行 "
        disclosure_text = "合成的历史披露说明文本"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-bottom-screen-history-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            with transaction(connection):
                insert_model(connection, HRMessage(
                    message_key="boss:unread:outbound:known-disclosure",
                    conversation_key=self.conversation_key,
                    platform="boss", direction="outbound", message_type="text",
                    content=disclosure_text, classification="new_outbound_verified",
                    reason_code="unread_hr_reply_verified",
                    observed_at="2026-12-29T21:54:00+08:00",
                ))
            date_separator = Message(
                message_id=None, direction=MessageDirection.UNKNOWN,
                type=MessageType.TEXT, content="12-29 21:54",
                timestamp_text="21:54",
            )
            target = self._message("in-1", MessageDirection.INBOUND, "合成问题")
            disclosure = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content=disclosure_text,
                timestamp_text="21:54",
            )
            job_card = Message(
                message_id="job-card-1", direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content="合成职位详情大卡片",
                bounds=(0, 100, 1080, 1500),
                geometry_clipped=True,
            )
            contact_card = Message(
                message_id=None, direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content="合成联系人名片卡片",
                bounds=(40, 1500, 900, 2200),
            )
            pk_card = Message(
                message_id="pk-card-1", direction=MessageDirection.UNKNOWN,
                type=MessageType.CARD, content="合成竞争者PK卡片",
                bounds=(40, 2200, 1050, 3200),
            )
            delivery_status = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content="送达",
            )
            reply = Message(
                message_id=None, direction=MessageDirection.OUTBOUND,
                type=MessageType.TEXT, content=reply_text,
                timestamp_text="22:06",
            )
            full_history = [
                date_separator, target, disclosure, job_card, contact_card,
                pk_card, delivery_status, reply,
            ]
            tail_messages = [
                disclosure, job_card, contact_card, pk_card,
                delivery_status, reply,
            ]
            shifted_tail = [
                replace(item, bounds=(
                    item.bounds[0], item.bounds[1] + 120,
                    item.bounds[2], item.bounds[3] + 120,
                )) if item.bounds is not None else item
                for item in tail_messages
            ]
            views = [
                self._history_view(tail_messages, tail=True),
                self._history_view(
                    shifted_tail, missing=("message_geometry_clipped",),
                ),
                self._history_view([
                    date_separator, target, disclosure,
                ]),
            ]
            actions = self._history_actions(views[0], views[1:])
            outcome, send_text = self._run_confirmed_sent(
                connection, decision_id, actions,
                operation_id="op-bottom-screen-history-reconcile",
            )
            ref = ConversationRef(contact="合成联系人", company="合成公司", job="合成职位")
            expected_key = outbound_message_key_for_view(
                ref, self.conversation_key, full_history, 7,
            )
            self._assert_confirmed_sent_history_converged(
                connection, actions, outcome, send_text,
                decision_id=decision_id, followup_id=followup_id,
                expected_key=expected_key, reply_text=reply_text,
                expected_outbound_total=2, expected_scroll_calls=2,
            )
            self.assertFalse(any(
                call.args and call.args[0] != "up"
                for call in actions.scroll_conversation.call_args_list
            ))

    def test_confirmed_sent_rejects_history_scan_failures_without_writes(self):
        """历史扫描缺失/歧义/无进展/断档/不完整/预算/尾部异常均 blocked 零写库。"""

        reply_text = "合成的历史回复"
        target = self._message("in-1", MessageDirection.INBOUND, "合成问题")
        reply = self._message("out-sent", MessageDirection.OUTBOUND, reply_text)

        def changing_down(*_args, **_kwargs):
            """让尾部证明下滚始终看到变化视图，模拟无法证明最新尾部。"""

            changing_down.counter += 1
            return self._history_view([
                self._message("in-other", MessageDirection.INBOUND, "另一个问题"),
                self._message(
                    f"out-fill-{changing_down.counter}", MessageDirection.OUTBOUND,
                    f"合成填充{changing_down.counter}",
                ),
            ])

        def tail_not_visible_actions():
            """构造无尾部标记且下滚不沉降的假动作。"""

            changing_down.counter = 0
            actions = self._history_actions(
                self._history_view([
                    self._message("in-other", MessageDirection.INBOUND, "另一个问题"),
                    reply,
                ], tail=None),
                [],
            )
            actions.scroll_conversation.side_effect = changing_down
            return actions

        cases = [
            (
                "target_missing",
                "history_target_not_found",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("in-other", MessageDirection.INBOUND, "另一个问题"),
                        reply,
                    ], tail=True),
                    [self._history_view([
                        self._message("in-old", MessageDirection.INBOUND, "更早问题"),
                        self._message("in-other", MessageDirection.INBOUND, "另一个问题"),
                    ], top=True)],
                ),
            ),
            (
                "target_duplicate_content",
                "history_identity_ambiguous",
                lambda: self._history_actions(
                    self._history_view([
                        target,
                        self._message("in-2", MessageDirection.INBOUND, "合成问题"),
                        reply,
                    ], tail=True),
                    [],
                ),
            ),
            (
                "target_wrong_identity",
                "history_identity_ambiguous",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("other-id", MessageDirection.INBOUND, "合成问题"),
                        reply,
                    ], tail=True),
                    [],
                ),
            ),
            (
                "scroll_no_progress",
                "history_scroll_no_progress",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("in-other", MessageDirection.INBOUND, "另一个问题"),
                    ], tail=True),
                    [self._history_view([
                        self._message("in-other", MessageDirection.INBOUND, "另一个问题"),
                    ])] * _HISTORY_SCROLL_RETRY_LIMIT,
                ),
            ),
            (
                "viewport_gap",
                "history_viewport_gap",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("in-new", MessageDirection.INBOUND, "较新问题"),
                        reply,
                    ], tail=True),
                    [self._history_view([
                        self._message("in-old", MessageDirection.INBOUND, "较旧问题"),
                    ])],
                ),
            ),
            (
                "scroll_jumps_over_intermediate_messages",
                "history_viewport_gap",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("in-new", MessageDirection.INBOUND, "较新问题"),
                        reply,
                    ], tail=True),
                    [self._history_view([
                        target,
                        self._message("in-skipped", MessageDirection.INBOUND, "被跳过的问题"),
                    ])],
                ),
            ),
            (
                "tail_view_incomplete",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view(
                        [target, reply], tail=True,
                        missing=("no_message_nodes_observed",),
                    ),
                    [],
                ),
            ),
            (
                "scroll_view_incomplete",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("in-new", MessageDirection.INBOUND, "较新问题"),
                        reply,
                    ], tail=True),
                    [self._history_view(
                        [self._message("in-new", MessageDirection.INBOUND, "较新问题")],
                        missing=("message_type_unresolved",),
                    )] * _HISTORY_SCROLL_RETRY_LIMIT,
                ),
            ),
            (
                "zero_outbound",
                "outbound_matches_zero",
                lambda: self._history_actions(
                    self._history_view([
                        self._message(None, MessageDirection.SYSTEM, "日期分隔"),
                    ], tail=True),
                    [self._history_view([
                        target,
                        self._message(None, MessageDirection.SYSTEM, "日期分隔"),
                    ], top=True)],
                ),
            ),
            (
                "multiple_outbound",
                "outbound_matches_multiple",
                lambda: self._history_actions(
                    self._history_view([
                        reply,
                        self._message("out-extra", MessageDirection.OUTBOUND, "另一条未记录回复"),
                    ], tail=True),
                    [self._history_view([target, reply], top=True)],
                ),
            ),
            (
                "extra_unrecorded_outbound",
                "outbound_matches_multiple",
                lambda: self._history_actions(
                    self._history_view([
                        reply,
                        self._message("out-extra", MessageDirection.OUTBOUND, "额外未记录回复"),
                    ], tail=True),
                    [self._history_view([target, reply])],
                ),
            ),
            (
                "hash_mismatch",
                "outbound_text_mismatch",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("out-wrong", MessageDirection.OUTBOUND, "合成另一条回复"),
                    ], tail=True),
                    [self._history_view([
                        target,
                        self._message("out-wrong", MessageDirection.OUTBOUND, "合成另一条回复"),
                    ])],
                ),
            ),
            (
                "latest_inbound_after_reply",
                "latest_tail_changed",
                lambda: self._history_actions(
                    self._history_view([
                        reply,
                        self._message("in-new", MessageDirection.INBOUND, "合成新入站"),
                    ], tail=True),
                    [self._history_view([target, reply])],
                ),
            ),
            (
                "identity_mismatch",
                "identity_mismatch",
                lambda: self._identity_mismatch_actions(target, reply),
            ),
            ("latest_tail_not_visible", "latest_tail_not_visible", tail_not_visible_actions),
            (
                "step_too_large_misses_card_anchors",
                "history_viewport_gap",
                lambda: self._history_actions(
                    self._history_view([
                        Message(
                            message_id="card-new", direction=MessageDirection.UNKNOWN,
                            type=MessageType.CARD, content="合成较新大卡片",
                        ),
                        self._message("in-new", MessageDirection.INBOUND, "较新问题"),
                        reply,
                    ], tail=True),
                    [self._history_view([
                        target,
                        Message(
                            message_id="card-old", direction=MessageDirection.UNKNOWN,
                            type=MessageType.CARD, content="合成较旧大卡片",
                        ),
                    ])],
                ),
            ),
            (
                "clipped_text_identity_conflict",
                "history_identity_ambiguous",
                lambda: self._history_actions(
                    self._history_view([
                        replace(
                            self._message("shared-clip", MessageDirection.INBOUND, "较新问题"),
                            boundary_clipped=True,
                        ),
                        reply,
                    ], tail=True),
                    [self._history_view([
                        replace(
                            self._message("shared-clip", MessageDirection.INBOUND, "冲突内容"),
                            boundary_clipped=True,
                        ),
                    ])],
                ),
            ),
            (
                "bounce_then_viewport_gap",
                "history_viewport_gap",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("in-new", MessageDirection.INBOUND, "较新问题"),
                        reply,
                    ], tail=True),
                    [
                        self._history_view([
                            self._message("in-new", MessageDirection.INBOUND, "较新问题"),
                            reply,
                        ], tail=True),
                        self._history_view([
                            self._message("in-old", MessageDirection.INBOUND, "较旧问题"),
                        ]),
                    ],
                ),
            ),
            (
                "clipped_only_no_complete_overlap",
                "history_viewport_gap",
                lambda: self._history_actions(
                    self._history_view([
                        replace(
                            self._message("card-clip", MessageDirection.OUTBOUND, "合成卡片"),
                            boundary_clipped=True,
                        ),
                        reply,
                    ], tail=True),
                    [self._history_view([
                        self._message("in-old", MessageDirection.INBOUND, "较旧问题"),
                        replace(reply, boundary_clipped=True),
                    ])],
                ),
            ),
            (
                "boundary_clipped_middle_entry",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("in-new", MessageDirection.INBOUND, "较新问题"),
                        replace(
                            self._message("mid-clip", MessageDirection.INBOUND, "中间裁切"),
                            boundary_clipped=True,
                        ),
                        reply,
                    ], tail=True),
                    [],
                ),
            ),
            (
                "all_boundary_fragments",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view([
                        Message(
                            message_id=None, direction=MessageDirection.UNKNOWN,
                            type=MessageType.CARD, content=None,
                            bounds=(0, 427, 1080, 506),
                        ),
                        Message(
                            message_id=None, direction=MessageDirection.UNKNOWN,
                            type=MessageType.CARD, content="  ",
                            bounds=(0, 0, 1080, 120),
                        ),
                    ], tail=True),
                    [],
                ),
            ),
            (
                "unknown_direction_unknown_type",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view([
                        target,
                        Message(
                            message_id=None, direction=MessageDirection.UNKNOWN,
                            type=MessageType.UNKNOWN, content="无法识别的消息内容",
                        ),
                        reply,
                    ], tail=True),
                    [],
                ),
            ),
            (
                "empty_text_at_boundary",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view([
                        Message(
                            message_id=None, direction=MessageDirection.UNKNOWN,
                            type=MessageType.TEXT, content="",
                        ),
                        target, reply,
                    ], tail=True),
                    [],
                ),
            ),
            (
                "tail_trailing_empty_card_fragment",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view([
                        target, reply,
                        Message(
                            message_id=None, direction=MessageDirection.UNKNOWN,
                            type=MessageType.CARD, content=None,
                        ),
                    ], tail=True),
                    [],
                ),
            ),
            (
                "fragment_scroll_without_overlap",
                "history_viewport_gap",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("in-new", MessageDirection.INBOUND, "较新问题"),
                        reply,
                    ], tail=True),
                    [self._history_view([
                        Message(
                            message_id=None, direction=MessageDirection.UNKNOWN,
                            type=MessageType.CARD, content=None,
                        ),
                        self._message("in-old", MessageDirection.INBOUND, "较旧问题"),
                    ])],
                ),
            ),
            (
                "clipped_scroll_no_progress",
                "history_scroll_no_progress",
                lambda: self._history_actions(
                    self._history_view([
                        replace(
                            self._message("card-a", MessageDirection.OUTBOUND, "合成卡片一"),
                            boundary_clipped=True,
                        ),
                        reply,
                    ], tail=True),
                    [self._history_view([
                        replace(
                            self._message("card-b", MessageDirection.OUTBOUND, "合成卡片二"),
                            boundary_clipped=True,
                        ),
                        reply,
                    ])] * _HISTORY_SCROLL_RETRY_LIMIT,
                ),
            ),
            (
                "truncated_body_text",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view([
                        replace(
                            self._message("card-clip", MessageDirection.OUTBOUND, "合成卡片"),
                            boundary_clipped=True,
                        ),
                        reply,
                    ], tail=True, missing=("message_content_truncated",)),
                    [],
                ),
            ),
            (
                "blank_text_body",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("in-new", MessageDirection.INBOUND, "较新问题"),
                        Message(
                            message_id="out-blank", direction=MessageDirection.OUTBOUND,
                            type=MessageType.TEXT, content="   ",
                        ),
                        reply,
                    ], tail=True),
                    [],
                ),
            ),
            (
                "genuine_unknown_type",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view([
                        Message(
                            message_id=None, direction=MessageDirection.SYSTEM,
                            type=MessageType.UNKNOWN, content="12-25 08:41 未知通知",
                            timestamp_text="08:41",
                        ),
                        reply,
                    ], tail=True, missing=("message_type_unresolved",)),
                    [],
                ),
            ),
            (
                "genuine_unknown_direction",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view([
                        Message(
                            message_id=None, direction=MessageDirection.UNKNOWN,
                            type=MessageType.TEXT, content="方向未知消息",
                        ),
                        reply,
                    ], tail=True),
                    [],
                ),
            ),
            (
                "duplicate_message_ids",
                "history_identity_ambiguous",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("dup-1", MessageDirection.INBOUND, "较新问题"),
                        self._message("dup-1", MessageDirection.OUTBOUND, "重复ID回复"),
                        reply,
                    ], tail=True),
                    [],
                ),
            ),
            (
                "overlap_content_conflict",
                "history_identity_ambiguous",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("shared-1", MessageDirection.INBOUND, "较新问题"),
                        reply,
                    ], tail=True),
                    [self._history_view([
                        self._message("shared-1", MessageDirection.INBOUND, "冲突内容"),
                    ])],
                ),
            ),
            (
                "tail_trailing_boundary_clipped",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view(
                        [target, replace(reply, boundary_clipped=True)], tail=True,
                    ),
                    [],
                ),
            ),
            (
                "interior_geometry_clipped",
                "history_view_incomplete",
                lambda: self._history_actions(
                    self._history_view(
                        [target, reply], tail=True,
                        missing=("message_geometry_clipped",),
                    ),
                    [],
                ),
            ),
            (
                "budget_exhausted",
                "budget_exhausted",
                lambda: self._history_actions(
                    self._history_view([
                        self._message("in-other", MessageDirection.INBOUND, "另一个问题"),
                    ], tail=True),
                    [],
                ),
            ),
        ]
        for name, expected_reason, actions_factory in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                    directory, f"op-history-reject-{name}", reply_text=reply_text,
                )
                stack.callback(connection.close)
                before = connection.execute(
                    "SELECT decision_value FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()["decision_value"]
                actions = actions_factory()
                if name == "budget_exhausted":
                    with patch(
                        "workflows.boss.inbox_verify._remaining", return_value=0.0,
                    ):
                        outcome, send_text = self._run_confirmed_sent(
                            connection, decision_id, actions,
                            operation_id=f"op-history-reject-run-{name}",
                        )
                else:
                    outcome, send_text = self._run_confirmed_sent(
                        connection, decision_id, actions,
                        operation_id=f"op-history-reject-run-{name}",
                    )
                send_text.assert_not_called()
                self.assertEqual(outcome.status, "blocked", (name, outcome))
                self.assertEqual(outcome.reason_code, expected_reason)
                for call in actions.scroll_conversation.call_args_list:
                    if call.args and call.args[0] == "up":
                        self._assert_history_scroll(call)
                self.assertFalse(outcome.changed)
                row = connection.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "unknown")
                self.assertEqual(row["decision_value"], before)
                self.assertEqual(connection.execute(
                    """SELECT COUNT(*) FROM hr_messages
                       WHERE conversation_key = ? AND direction = 'outbound'""",
                    (self.conversation_key,),
                ).fetchone()[0], 0)
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (followup_id,),
                ).fetchone()["action_result"], "pending")

    def test_confirmed_sent_stops_at_history_scan_limit_without_writes(self):
        """向上扫描达到有界滚动上限仍未找到目标时 blocked 且保持 unknown。"""

        reply_text = "合成的历史回复"
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            connection, _context, followup_id, decision_id, _target_key = self._sent_fixture(
                directory, "op-history-limit-origin", reply_text=reply_text,
            )
            stack.callback(connection.close)
            before = connection.execute(
                "SELECT decision_value FROM workflow_decisions WHERE id = ?",
                (decision_id,),
            ).fetchone()["decision_value"]
            newest = self._message("in-newest", MessageDirection.INBOUND, "较新问题")
            middle = self._message("in-middle", MessageDirection.INBOUND, "中间问题")
            older = self._message("in-older", MessageDirection.INBOUND, "较旧问题")
            actions = self._history_actions(
                self._history_view([newest], tail=True),
                [
                    self._history_view([middle, newest]),
                    self._history_view([older, middle]),
                ],
            )
            with patch("workflows.boss.inbox_verify._HISTORY_SCAN_SCROLL_LIMIT", 1):
                outcome, send_text = self._run_confirmed_sent(
                    connection, decision_id, actions,
                    operation_id="op-history-limit-run",
                )
            send_text.assert_not_called()
            self.assertEqual(
                (outcome.status, outcome.reason_code),
                ("blocked", "history_scan_limit_reached"),
            )
            self.assertFalse(outcome.changed)
            self.assertEqual(actions.scroll_conversation.call_count, 1)
            self._assert_history_scroll(actions.scroll_conversation.call_args)
            row = connection.execute(
                "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                (decision_id,),
            ).fetchone()
            self.assertEqual(row["action_result"], "unknown")
            self.assertEqual(row["decision_value"], before)
            self.assertEqual(connection.execute(
                """SELECT COUNT(*) FROM hr_messages
                   WHERE conversation_key = ? AND direction = 'outbound'""",
                (self.conversation_key,),
            ).fetchone()[0], 0)
            self.assertEqual(connection.execute(
                "SELECT action_result FROM workflow_decisions WHERE id = ?",
                (followup_id,),
            ).fetchone()["action_result"], "pending")

    def _identity_mismatch_actions(
        self, target: Message, reply: Message,
    ) -> MagicMock:
        """构造首次探身份通过、后续聊天身份核验失败的假动作。"""

        actions = self._history_actions(
            self._history_view([target, reply], tail=True), [],
        )
        actions.locate_message.side_effect = [
            SimpleNamespace(status="found"),
            SimpleNamespace(status="identity_mismatch"),
        ]
        return actions


if __name__ == "__main__":
    unittest.main()
