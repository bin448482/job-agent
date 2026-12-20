"""用临时 SQLite、合成帧和替身设备验证 Inbox 回复入口的发送边界。"""

from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from actions.boss import BossActions
from database.models import HRConversation, HRMessage, OperationRecord
from database.queries import insert_model, open_db, transaction
from tests.test_boss_messages import _FakeDevice, _send_chat_xml
from tests.support.factories import device_context
from workflows import records
from workflows.boss.inbox_reply import InboxReplyInput, run_inbox_reply
from workflows.boss.inbox_verify import InboxVerifyResult
from workflows.context import RunContext


class InboxReplyFlowTests(unittest.TestCase):
    """检查入口 freshness、一次发送、unknown 保留及本地待办审计。"""

    text = "合成的 Inbox 回复"
    conversation_key = "boss:contact:synthetic-inbox-flow"
    message_key = "synthetic-inbound"

    def _database(self, directory: str, operation_id: str):
        """创建隔离业务库，并登记一条待人工回复的合成入站消息。"""

        connection = open_db(Path(directory) / "inbox.sqlite")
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

    def _verified(self, latest: str | None = None, *, outbound=(), status="verified"):
        """构造 Inbox freshness 只读结果，不接触数据库或设备。"""

        return InboxVerifyResult(
            status=status, reason_code=None, conversation_key=self.conversation_key,
            target_message_key=self.message_key, latest_inbound_message_key=latest or self.message_key,
            unmatched_outbound_message_keys=list(outbound), unmatched_outbound_texts=[],
            read_scope="current_viewport", scan_complete=True, budget_exhausted=False,
            filter_restore="not_needed", evidence_ref=None,
        )

    def _request_run(self, connection, context, request, frames, verify_results, *, outbound=True):
        """以真实 Inbox/B2 入口运行替身设备，并只替换设备 freshness 数据源。"""

        with device_context(_FakeDevice, frames, name="inbox-reply-flow") as (_trace, device):
            device.serial = "synthetic-serial"
            actions = BossActions(device)
            with patch("workflows.boss.inbox_reply.run_inbox_verify", side_effect=verify_results) as verify, \
                    patch("workflows.boss.inbox_reply._verified_outbound",
                          return_value=records.VerifiedOutbound(
                              message_key="synthetic-outbound", conversation_key=self.conversation_key,
                              platform="boss", direction="outbound", message_type="text",
                              content=self.text, observed_at=context.now_local(),
                              classification="new_outbound_verified",
                          ) if outbound else None):
                result = run_inbox_reply(
                    request, ctx=context, actions=actions,
                    keyboard_package="com.android.adbkeyboard", timeout_s=10,
                )
        return result, device, verify

    def test_freshness_change_blocks_exact_input_and_records_not_performed(self):
        """新入站、人工已答或目标变化均在精确输入后阻止发送点击。"""

        cases = (
            ("new_inbound", self._verified(status="superseded"), 0),
            ("human_answer", self._verified(outbound=("synthetic-human-out",)), 0),
            ("target_changed", self._verified(latest="synthetic-new-inbound"), 1),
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


if __name__ == "__main__":
    unittest.main()
