"""验证 Inbox 尾部证明、筛选恢复、回复记录、unknown 收敛与运行审核记录。"""

import json
import sqlite3
import tempfile
import unittest
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock
from pathlib import Path
from actions.boss import BossActionError, ListPage, PageKind, PageState
from actions.boss.messages import (
    ConversationRef,
    Message,
    MessageDirection,
    MessageType,
)
from database.models import (
    HRConversation,
    HRMessage,
    Job,
    OperationRecord,
    WorkflowDecision as WorkflowDecisionRecord,
)
from database.queries import SCHEMA_PATH, insert_model, open_db, transaction
from workflows import records
from workflows.boss import unread_graph
from workflows.boss.unread import (
    nodes_entry as unread_nodes_entry,
    nodes_exit as unread_nodes_exit,
)
from workflows.boss.inbox_verify import (
    InboxVerifyInput,
    KnownOutboundMessage,
    KnownTopAction,
    TopActionContext,
    run_inbox_verify,
)
from workflows.boss.unread_capture import (
    _target_message_key,
    outbound_message_key_for_view,
)
from workflows.context import RunContext
from scripts.init_database import validate_schema_report
from tests.test_workflows.workflow_test_helpers import (
    _message,
    _view,
)


class KnownAutoDraftTests(unittest.TestCase):
    """验证仅列出本系统明确失败/未发送的自动输入草稿哈希。"""

    CONVERSATION_KEY = "boss:contact:synthetic-draft"
    NOW = "2026-12-17T10:00:00+08:00"

    def _db(self):
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-jobs", platform="boss", workflow_id="boss_new_jobs",
                started_at=self.NOW))
            insert_model(connection, OperationRecord(
                operation_id="op-unread", platform="boss", workflow_id="unread_hr",
                started_at=self.NOW))
        return connection

    def test_lists_only_failed_job_drafts_for_linked_conversation(self):
        """按旧 job_id 或显式 conversation_key 关联 failed 决定，排除 unknown/未执行。"""

        connection = self._db()
        failed = sha256("旧固定招呼".encode("utf-8")).hexdigest()
        explicit = sha256("另一旧招呼".encode("utf-8")).hexdigest()
        unknown = sha256("可能已发送".encode("utf-8")).hexdigest()
        other = sha256("别的会话草稿".encode("utf-8")).hexdigest()
        with transaction(connection):
            job_id = insert_model(connection, Job(
                dedupe_key="boss:synthetic-draft", platform="boss",
                title="合成职位", company="合成公司"))
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name="合成联系人", company="合成公司", job_id=job_id))
            for subject_key, digest, result, action_taken, conversation in (
                (str(job_id), failed, "failed", False, None),
                ("117", explicit, "failed", False, self.CONVERSATION_KEY),
                ("118", unknown, "unknown", True, self.CONVERSATION_KEY),
                ("119", other, "failed", False, "boss:contact:other"),
            ):
                payload = {"sha256": digest, "characters": 5}
                if conversation is not None:
                    payload["conversation_key"] = conversation
                insert_model(connection, WorkflowDecisionRecord(
                    operation_id="op-jobs", workflow_id="boss_new_jobs",
                    decision_type="send_text", subject_type="job", subject_key=subject_key,
                    decision_value=json.dumps(payload, sort_keys=True),
                    authorized=True, authorization_source="policy_default",
                    action_taken=action_taken, action_result=result,
                    created_at=self.NOW, updated_at=self.NOW))
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY),
            tuple(sorted({failed, explicit})),
        )

    def test_lists_unread_failed_reply_draft_but_excludes_performed_reply(self):
        """未读输入已尝试且回复非 performed 的草稿可替换；已成功回复的旧草稿不列入。"""

        connection = self._db()
        failed_reply = sha256("未读失败草稿".encode("utf-8")).hexdigest()
        sent_reply = sha256("未读已发草稿".encode("utf-8")).hexdigest()
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name="合成联系人", company="合成公司"))
            for message_key, direction in (
                ("m-failed", "inbound"), ("m-sent", "inbound"),
            ):
                insert_model(connection, HRMessage(
                    message_key=message_key, conversation_key=self.CONVERSATION_KEY,
                    platform="boss", direction=direction, message_type="text",
                    content="合成入站", classification="unread_hr_evidence_v1",
                    observed_at=self.NOW))
            for message_key, reply_text, reply_result in (
                ("m-failed", "未读失败草稿", "unknown"),
                ("m-sent", "未读已发草稿", "performed"),
            ):
                insert_model(connection, WorkflowDecisionRecord(
                    operation_id="op-unread", workflow_id="unread_hr",
                    decision_type="graph_action", subject_type="message",
                    subject_key=message_key,
                    decision_value=json.dumps({
                        "version": 1, "state": "performed",
                        "action_type": "unread_reply_input",
                    }, sort_keys=True),
                    authorized=True, authorization_source="user_explicit",
                    action_taken=True, action_result="performed",
                    created_at=self.NOW, updated_at=self.NOW))
                insert_model(connection, WorkflowDecisionRecord(
                    operation_id="op-unread", workflow_id="unread_hr",
                    decision_type="hr_decision", subject_type="message",
                    subject_key=message_key,
                    decision_value=json.dumps({
                        "version": 1, "state": "recorded",
                        "reply_text": reply_text,
                    }, ensure_ascii=False, sort_keys=True),
                    authorized=True, authorization_source="user_explicit",
                    action_taken=False, action_result="not_performed",
                    created_at=self.NOW, updated_at=self.NOW))
                insert_model(connection, WorkflowDecisionRecord(
                    operation_id="op-unread", workflow_id="unread_hr",
                    decision_type="hr_reply", subject_type="message",
                    subject_key=message_key,
                    decision_value=json.dumps({"version": 1, "state": reply_result}),
                    authorized=True, authorization_source="user_explicit",
                    action_taken=reply_result == "performed", action_result=reply_result,
                    created_at=self.NOW, updated_at=self.NOW))
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY),
            (failed_reply,),
        )
        self.assertNotIn(sent_reply, records.known_auto_draft_hashes(
            connection, self.CONVERSATION_KEY))

    def test_lists_confirmed_not_sent_inbox_draft_only_after_explicit_convergence(self):
        """unknown 回复草稿不自动可替换；显式确认未发出后才列出，后续成功回复再排除。"""

        connection = self._db()
        reply_text = "合成的 Inbox 旧回复"
        reply_hash = sha256(reply_text.encode("utf-8")).hexdigest()
        residual_hash = sha256("合成的手机残留草稿".encode("utf-8")).hexdigest()
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name="合成联系人", company="合成公司"))
            insert_model(connection, HRMessage(
                message_key="m-inbox", conversation_key=self.CONVERSATION_KEY,
                platform="boss", direction="inbound", message_type="text",
                content="合成入站", classification="unread_hr_evidence_v1",
                observed_at=self.NOW))
        ctx = RunContext(connection=connection, operation_id="op-unread", max_seconds=600)
        followup_id, created = records.save_hr_followup(ctx, "m-inbox", {
            "message_key": "m-inbox", "original_question": "合成入站",
            "evidence": [{"message_key": "m-inbox"}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": reply_text,
        })
        self.assertTrue(created)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, "m-inbox", followup_id, reply_sha256=reply_hash,
        )
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(ctx, decision_id, "unknown"))
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY), (),
        )
        self.assertTrue(records.confirm_hr_followup_reply_not_sent(
            ctx, decision_id, conversation_key=self.CONVERSATION_KEY,
            verification={
                "status": "verified", "reason_code": None,
                "observed_at": "2026-12-17T10:01:00+08:00",
                "evidence_ref": "synthetic-evidence", "scan_complete": True,
                "budget_exhausted": False, "unmatched_outbound_message_keys": [],
            },
            confirmed_not_sent=True,
            residual_draft_sha256=residual_hash,
        ))
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY),
            tuple(sorted({reply_hash, residual_hash})),
        )
        retry_id, created = records.reserve_hr_followup_reply(
            ctx, "m-inbox", followup_id, reply_sha256=reply_hash,
        )
        self.assertTrue(created)
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, retry_id, "sent",
            evidence=records.VerifiedOutbound(
                message_key="synthetic-out", conversation_key=self.CONVERSATION_KEY,
                platform="boss", direction="outbound", message_type="text",
                content=reply_text, observed_at="2026-12-17T10:02:00+08:00",
                classification="new_outbound_verified",
            ),
        ))
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY), (),
        )

    def test_confirmed_replace_draft_hash_is_audited_without_authorizing_future_drafts(self):
        """用户确认替换草稿只在预留 payload 留哈希，不保存正文，也不自动加入自动草稿集合。"""

        connection = self._db()
        draft_text = "合成用户确认清空的旧草稿"
        draft_hash = sha256(draft_text.encode("utf-8")).hexdigest()
        reply_text = "合成的本次回复"
        reply_hash = sha256(reply_text.encode("utf-8")).hexdigest()
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name="合成联系人", company="合成公司"))
            insert_model(connection, HRMessage(
                message_key="m-draft", conversation_key=self.CONVERSATION_KEY,
                platform="boss", direction="inbound", message_type="text",
                content="合成入站", classification="unread_hr_evidence_v1",
                observed_at=self.NOW))
        ctx = RunContext(connection=connection, operation_id="op-unread", max_seconds=600)
        followup_id, created = records.save_hr_followup(ctx, "m-draft", {
            "message_key": "m-draft", "original_question": "合成入站",
            "evidence": [{"message_key": "m-draft"}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": reply_text,
        })
        self.assertTrue(created)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, "m-draft", followup_id, reply_sha256=reply_hash,
            confirmed_replace_draft_sha256=draft_hash,
        )
        self.assertTrue(reserved)
        row = connection.execute(
            "SELECT decision_value FROM workflow_decisions WHERE id = ?", (decision_id,),
        ).fetchone()
        payload = json.loads(row["decision_value"])
        self.assertEqual(payload["confirmed_replace_draft_sha256"], draft_hash)
        self.assertNotIn(draft_text, row["decision_value"])
        self.assertEqual(
            records.known_auto_draft_hashes(connection, self.CONVERSATION_KEY), (),
        )
        with self.assertRaises(records.RecordError):
            records.reserve_hr_followup_reply(
                ctx, "m-draft", None, reply_sha256=reply_hash,
                confirmed_replace_draft_sha256="not-a-sha256",
            )


class InboxVerifyTailProofTests(unittest.TestCase):
    """验证真机无 XML 尾部标记时，下滚签名不变可证明尾部并完成正向核对。"""

    CONVERSATION_KEY = "boss:contact:synthetic-tail"
    REF = ConversationRef(contact="合成联系人", company="合成公司")

    def _target_key(self, messages):
        """按采集同一规则计算合成视口的最新入站键。"""
        return _target_message_key(
            list(messages), ref=self.REF,
            conversation_key=self.CONVERSATION_KEY, history_start=False,
        )

    def _request(self, message_key):
        """构造合成 Inbox 核对输入。"""
        return InboxVerifyInput(
            item_id="item-1", conversation_key=self.CONVERSATION_KEY,
            message_key=message_key, followup_id=1,
            contact_name="合成联系人", company="合成公司", preview_hash=None,
            serial="synthetic-serial", operation_id="op-inbox-test",
        )

    def _actions(self, view, scroll_side_effect):
        """构造已打开目标聊天的假动作，定位与读取按脚本返回。"""
        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        actions.inspect_page.return_value = PageState(kind=PageKind.CHAT)
        actions.locate_message.return_value = SimpleNamespace(status="found")
        actions.read_conversation.return_value = view
        actions.scroll_conversation.side_effect = scroll_side_effect
        return actions

    def _base_messages(self):
        """构造一屏合成消息：出站后跟随目标入站为最新入站。"""
        return [
            _message("out-1", MessageDirection.OUTBOUND, "合成出站"),
            _message("in-1", MessageDirection.INBOUND, "合成入站问题"),
        ]

    def test_verified_when_scroll_down_signature_unchanged_without_marker(self):
        """无尾部标记时下滚一次签名不变即证明在底部，正向核对通过。"""
        messages = self._base_messages()
        view = _view(messages, tail=None)
        actions = self._actions(view, lambda *a, **k: view)
        result = run_inbox_verify(self._request(self._target_key(messages)), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertIsNone(result.reason_code)
        self.assertEqual(actions.scroll_conversation.call_count, 1)
        call = actions.scroll_conversation.call_args
        self.assertEqual(call.args, ("down",))
        self.assertEqual(set(call.kwargs), {"timeout_s", "expected_ref"})

    def test_marker_true_skips_tail_proof_scroll(self):
        """尾部标记明确为真时直接核对，不发起证明下滚。"""
        messages = self._base_messages()
        view = _view(messages, tail=True)
        def _forbidden(*_a, **_k):
            raise AssertionError("scroll must not run when marker proves tail")
        actions = self._actions(view, _forbidden)
        result = run_inbox_verify(self._request(self._target_key(messages)), actions=actions)
        self.assertEqual(result.status, "verified")

    def test_verified_when_settled_tail_reveals_newer_inbound(self):
        """下滚后出现更新入站且再次下滚不变时，仍按会话级上下文核对通过并返回最新入站键。"""
        base = self._base_messages()
        newer = base + [_message("in-2", MessageDirection.INBOUND, "合成更新入站")]
        first = _view(base, tail=None)
        settled = _view(newer, tail=None)
        actions = self._actions(first, [settled, settled])
        result = run_inbox_verify(self._request(self._target_key(base)), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertIsNone(result.reason_code)
        self.assertEqual(result.latest_inbound_message_key, self._target_key(newer))
        self.assertEqual(actions.scroll_conversation.call_count, 2)

    def test_verified_when_old_target_not_in_viewport(self):
        """目标旧消息滚出视口且视口只有更新入站时，不再报 target_message_not_visible。"""
        base = self._base_messages()
        newer = [
            _message("in-2", MessageDirection.INBOUND, "合成新问题一"),
            _message("in-3", MessageDirection.INBOUND, "合成新问题二"),
        ]
        view = _view(newer, tail=None)
        actions = self._actions(view, lambda *a, **k: view)
        result = run_inbox_verify(self._request(self._target_key(base)), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertIsNone(result.reason_code)
        self.assertEqual(result.latest_inbound_message_key, self._target_key(newer))

    def test_verified_answered_external_for_no_id_outbound(self):
        """目标后有无平台 ID 的人工出站时判 answered_external 并派生稳定键。"""
        messages = self._base_messages() + [
            _message(None, MessageDirection.OUTBOUND, "合成人工回复"),
        ]
        view = _view(messages, tail=None)
        actions = self._actions(view, lambda *a, **k: view)
        target_messages = self._base_messages()
        result = run_inbox_verify(self._request(self._target_key(target_messages)), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertEqual(result.reason_code, "answered_external")
        self.assertEqual(len(result.unmatched_outbound_message_keys), 1)
        self.assertTrue(result.unmatched_outbound_message_keys[0].startswith("boss:unread:"))

    def test_recorded_verified_outbound_with_opaque_key_is_not_external(self):
        """库内已核验自动回复使用不透明键时，仍按完整会话记录识别为已知出站。"""

        messages = [
            _message("in-1", MessageDirection.INBOUND, "合成问题一"),
            _message("in-2", MessageDirection.INBOUND, "合成问题二"),
            _message("auto-218", MessageDirection.OUTBOUND, "合成自动回复"),
        ]
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        record = KnownOutboundMessage(
            "boss:unread:outbound:synthetic-auto", "text", "合成自动回复",
            "new_outbound_verified",
        )
        result = run_inbox_verify(
            self._request(self._target_key(messages[:2])), actions=actions,
            known_outbound_keys=frozenset({record.message_key}),
            known_outbound_messages=(record,),
        )
        self.assertEqual(result.status, "verified")
        self.assertIsNone(result.reason_code)
        self.assertEqual(result.unmatched_outbound_message_keys, [])

    def test_unrecorded_external_outbound_still_answered_external(self):
        """已有库内自动出站记录时，新增未记录人工出站仍返回 answered_external。"""

        messages = [
            _message("in-1", MessageDirection.INBOUND, "合成问题一"),
            _message("in-2", MessageDirection.INBOUND, "合成问题二"),
            _message("auto-218", MessageDirection.OUTBOUND, "合成自动回复"),
            _message("external-219", MessageDirection.OUTBOUND, "合成外部人工回复"),
        ]
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        record = KnownOutboundMessage(
            "boss:unread:outbound:synthetic-auto", "text", "合成自动回复",
            "new_outbound_verified",
        )
        result = run_inbox_verify(
            self._request(self._target_key(messages[:2])), actions=actions,
            known_outbound_keys=frozenset({record.message_key}),
            known_outbound_messages=(record,),
        )
        self.assertEqual(result.status, "verified")
        self.assertEqual(result.reason_code, "answered_external")
        self.assertEqual(
            result.unmatched_outbound_message_keys,
            [outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 3)],
        )

    def test_same_text_outbound_beyond_recorded_occurrence_stays_external(self):
        """视口内同文出站只对齐已记录的出现次数，多出的未记录同文仍判外部人工出站。"""

        messages = [
            _message("in-1", MessageDirection.INBOUND, "合成问题"),
            _message(None, MessageDirection.OUTBOUND, "合成同文回复"),
            _message(None, MessageDirection.OUTBOUND, "合成同文回复"),
        ]
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        record = KnownOutboundMessage(
            "boss:unread:outbound:synthetic-same", "text", "合成同文回复",
            "new_outbound_verified",
        )
        result = run_inbox_verify(
            self._request(self._target_key(messages[:1])), actions=actions,
            known_outbound_keys=frozenset({record.message_key}),
            known_outbound_messages=(record,),
        )
        self.assertEqual(result.status, "verified")
        self.assertEqual(result.reason_code, "answered_external")
        self.assertEqual(
            result.unmatched_outbound_message_keys,
            [outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 2)],
        )

    def test_top_action_artifact_before_recorded_holding_is_internal(self):
        """已审计顶部动作产物位于同 operation 已记录 holding 前时判内部已知。"""

        holding_key = "boss:unread:outbound:synthetic-holding-anchor"
        holding = "合成自动回复"
        messages = [
            _message("in-1", MessageDirection.INBOUND, "合成问题"),
            _message("artifact-1", MessageDirection.OUTBOUND, "合成顶部动作请求"),
            _message("out-holding", MessageDirection.OUTBOUND, holding),
        ]
        record = KnownOutboundMessage(holding_key, "text", holding, "new_outbound_verified")
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        context = TopActionContext(
            actions=(KnownTopAction(
                "unread_wechat_confirm", "performed",
                operation_id="op-auto", action_at="2026-12-20T10:05:00+08:00",
            ),),
            reply_outbound_keys=frozenset({holding_key}),
            latest_inbound_at="2026-12-20T10:00:00+08:00",
        )
        result = run_inbox_verify(
            self._request(self._target_key(messages[:1])), actions=actions,
            known_outbound_keys=frozenset({record.message_key}),
            known_outbound_messages=(record,), top_action_context=context,
        )
        self.assertEqual(result.status, "verified")
        self.assertIsNone(result.reason_code)
        self.assertEqual(result.unmatched_outbound_message_keys, [])

    def test_top_action_context_keeps_external_text_after_anchor_and_other_cases(self):
        """顶部动作上下文只归属有界产物；外部文本、旧动作及超额候选仍判外部。"""

        holding_key = "boss:unread:outbound:synthetic-holding-anchor"
        holding = "合成自动回复"
        record = KnownOutboundMessage(holding_key, "text", holding, "new_outbound_verified")
        actions_performed = TopActionContext(
            actions=(KnownTopAction(
                "unread_resume", "performed",
                operation_id="op-auto", action_at="2026-12-20T10:05:00+08:00",
            ),),
            reply_outbound_keys=frozenset({holding_key}),
            latest_inbound_at="2026-12-20T10:00:00+08:00",
        )
        cases = (
            (
                "after_anchor",
                actions_performed,
                [
                    _message("in-1", MessageDirection.INBOUND, "合成问题"),
                    _message("artifact-1", MessageDirection.OUTBOUND, "合成顶部动作请求"),
                    _message("out-holding", MessageDirection.OUTBOUND, holding),
                    _message("external-1", MessageDirection.OUTBOUND, "合成外部人工回复"),
                ],
                [3],
            ),
            (
                "before_anchor_overflow",
                actions_performed,
                [
                    _message("in-1", MessageDirection.INBOUND, "合成问题"),
                    _message("artifact-1", MessageDirection.OUTBOUND, "合成顶部动作请求"),
                    _message("external-1", MessageDirection.OUTBOUND, "合成外部人工回复"),
                    _message("out-holding", MessageDirection.OUTBOUND, holding),
                ],
                [1, 2],
            ),
            (
                "action_before_latest_inbound",
                TopActionContext(
                    actions=(KnownTopAction(
                        "unread_resume", "performed",
                        operation_id="op-old", action_at="2026-12-20T09:00:00+08:00",
                    ),),
                    reply_outbound_keys=frozenset({holding_key}),
                    latest_inbound_at="2026-12-20T10:00:00+08:00",
                ),
                [
                    _message("in-1", MessageDirection.INBOUND, "合成问题"),
                    _message("external-1", MessageDirection.OUTBOUND, "合成外部人工回复"),
                    _message("out-holding", MessageDirection.OUTBOUND, holding),
                ],
                [1],
            ),
            (
                "clock_mismatch_without_anchor",
                TopActionContext(
                    actions=(KnownTopAction(
                        "unread_resume", "performed",
                        operation_id="op-auto", action_at="2026-12-20T10:05:00+08:00",
                    ),),
                    latest_inbound_at="2026-12-20T10:00:00+08:00",
                ),
                [
                    _message("in-1", MessageDirection.INBOUND, "合成问题"),
                    Message(message_id="artifact-1", direction=MessageDirection.OUTBOUND,
                            type=MessageType.TEXT, content="合成顶部动作请求",
                            timestamp_text="10:05"),
                    Message(message_id="external-1", direction=MessageDirection.OUTBOUND,
                            type=MessageType.TEXT, content="合成外部人工回复",
                            timestamp_text="10:35"),
                ],
                [2],
            ),
        )
        for name, context, messages, unmatched_indexes in cases:
            with self.subTest(case=name):
                view = _view(messages, tail=True)
                actions = self._actions(view, lambda *a, **k: view)
                result = run_inbox_verify(
                    self._request(self._target_key(messages[:1])), actions=actions,
                    known_outbound_keys=frozenset({record.message_key}),
                    known_outbound_messages=(record,), top_action_context=context,
                )
                self.assertEqual(result.status, "verified")
                self.assertEqual(result.reason_code, "answered_external")
                self.assertEqual(
                    result.unmatched_outbound_message_keys,
                    [
                        outbound_message_key_for_view(
                            self.REF, self.CONVERSATION_KEY, messages, index,
                        )
                        for index in unmatched_indexes
                    ],
                )

    def test_outbound_key_helper_distinguishes_duplicate_no_id_texts(self):
        """同文无 ID 出站按出现次数派生不同键，非出站返回 None。"""
        messages = self._base_messages() + [
            _message(None, MessageDirection.OUTBOUND, "合成相同回复"),
            _message(None, MessageDirection.OUTBOUND, "合成相同回复"),
        ]
        first = outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 2)
        second = outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 3)
        self.assertIsNotNone(first)
        self.assertNotEqual(first, second)
        self.assertIsNone(outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 1))

    def test_wrong_chat_falls_back_to_list_locating(self):
        """当前停在其他会话时退出回列表重新定位目标，定位成功后完成核对。"""
        messages = self._base_messages()
        view = _view(messages, tail=None)
        actions = self._actions(view, lambda *a, **k: view)
        summary = SimpleNamespace(ref=self.REF)
        found = SimpleNamespace(status="found", summary=summary)
        actions.locate_message.side_effect = [
            SimpleNamespace(status="identity_mismatch"),
            SimpleNamespace(status="found"),
        ]
        actions.open_messages.return_value = PageState(kind=PageKind.MESSAGES)
        actions.read_conversation_list.return_value = SimpleNamespace(
            page=PageState(kind=PageKind.MESSAGES), filter_active=False,
        )
        actions.locate_conversation.side_effect = [found, found]
        actions.open_conversation.return_value = SimpleNamespace(
            page=PageState(kind=PageKind.CHAT),
        )
        result = run_inbox_verify(self._request(self._target_key(messages)), actions=actions)
        self.assertEqual(result.status, "verified")
        actions.open_messages.assert_called_once()
        self.assertEqual(actions.locate_conversation.call_count, 2)

    def test_unverified_when_tail_never_settles(self):
        """下滚视图持续变化（始终未证明在底部）时保持 unverified，不冒称核对成功。"""
        base = self._base_messages()
        counter = {"n": 0}
        def _changing(*_a, **_k):
            counter["n"] += 1
            return _view(
                base + [_message(f"out-x{counter['n']}", MessageDirection.OUTBOUND, f"合成填充{counter['n']}")],
                tail=None,
            )
        actions = self._actions(_view(base, tail=None), _changing)
        result = run_inbox_verify(self._request(self._target_key(base)), actions=actions)
        self.assertEqual(result.status, "unverified")
        self.assertEqual(result.reason_code, "latest_tail_not_visible")
        self.assertEqual(actions.scroll_conversation.call_count, 6)

    def test_target_scoped_outbounds_are_reported_after_target_inbound(self):
        """目标入站早于最新入站时，目标之后的未记录出站仍单独返回并保留原始正文。"""
        base = self._base_messages()
        messages = base + [
            _message("out-target", MessageDirection.OUTBOUND, "合成回复原文 \n"),
            _message("in-2", MessageDirection.INBOUND, "合成更新入站"),
        ]
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        result = run_inbox_verify(self._request(self._target_key(base)), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertTrue(result.target_inbound_visible)
        self.assertEqual(result.unmatched_outbound_message_keys, [])
        self.assertEqual(result.outbound_after_target_message_keys, [
            outbound_message_key_for_view(self.REF, self.CONVERSATION_KEY, messages, 2),
        ])
        self.assertEqual(result.outbound_after_target_texts, ["合成回复原文"])
        self.assertEqual(result.outbound_after_target_contents, ["合成回复原文 \n"])

    def test_target_scoped_outbounds_empty_when_target_not_visible(self):
        """目标入站不在当前视口时标记目标不可见且不伪造目标后出站证据。"""
        messages = [
            _message("in-2", MessageDirection.INBOUND, "合成更新入站"),
            _message("out-2", MessageDirection.OUTBOUND, "合成回复原文"),
        ]
        view = _view(messages, tail=True)
        actions = self._actions(view, lambda *a, **k: view)
        old_target = self._target_key(self._base_messages())
        result = run_inbox_verify(self._request(old_target), actions=actions)
        self.assertEqual(result.status, "verified")
        self.assertFalse(result.target_inbound_visible)
        self.assertEqual(result.outbound_after_target_message_keys, [])
        self.assertEqual(result.outbound_after_target_texts, [])


class InboxVerifyFilterRestoreTests(unittest.TestCase):
    """验证激活筛选下 Inbox verify 用取消控件清除、按条件恢复且不误用筛选入口。"""

    REF = ConversationRef(contact="合成联系人", company="合成公司")
    CONVERSATION_KEY = "boss:contact:synthetic-filter-verify"

    def _request(self):
        """构造合成 Inbox 核对输入。"""

        return InboxVerifyInput(
            item_id="item-filter", conversation_key=self.CONVERSATION_KEY,
            message_key="synthetic-inbound", followup_id=1,
            contact_name="合成联系人", company="合成公司", preview_hash=None,
            serial="synthetic-serial", operation_id="op-inbox-filter",
        )

    def _page(self, *, active, mode=None) -> ListPage:
        """构造只含筛选状态的合成列表页。"""

        return ListPage(
            items=(), page=PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin"),
            filter_active=active, filter_mode=mode,
            filter_source=(
                "existing_filter" if active is True
                else "unfiltered" if active is False
                else "filter_state_unknown"
            ),
            ui_xml="<hierarchy/>",
        )

    def _error(self, reason: str, *, effect: bool = False) -> BossActionError:
        """构造不含真实现场的动作错误。"""

        return BossActionError(
            reason=reason, page=PageState(kind=PageKind.MESSAGES),
            trace_id=None, operation_id="op-inbox-filter",
            effect_may_have_occurred=effect,
        )

    def _actions(self, *, active_mode: str | None = None, cleared=None,
                 clear_error: BossActionError | None = None,
                 restore_error: BossActionError | None = None,
                 preserved=None, restored=None, messages=None):
        """构造可按脚本清除/恢复筛选并完成只读核对的假动作。"""

        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        actions.inspect_page.return_value = PageState(kind=PageKind.MESSAGES)
        actions.read_conversation_list.return_value = self._page(
            active=True, mode=active_mode,
        )
        if clear_error is not None:
            actions.restore_conversation_filter.side_effect = [
                clear_error,
                preserved if preserved is not None else self._page(
                    active=True, mode=active_mode,
                ),
            ]
        else:
            actions.restore_conversation_filter.return_value = (
                cleared if cleared is not None else self._page(active=False, mode="all")
            )
        actions.locate_conversation.return_value = SimpleNamespace(
            status="found", summary=SimpleNamespace(ref=self.REF),
            budget_exhausted=False, scans=0,
        )
        actions.open_conversation.return_value = SimpleNamespace(
            page=PageState(kind=PageKind.CHAT),
        )
        actions.locate_message.return_value = SimpleNamespace(status="found")
        actions.read_conversation.return_value = _view(
            messages if messages is not None else [
                _message("synthetic-inbound", MessageDirection.INBOUND, "合成问题"),
            ],
            tail=True, top=True,
        )
        actions.return_to.return_value = PageState(kind=PageKind.MESSAGES)
        if restored is not None:
            actions.set_conversation_filter.side_effect = restored
        elif active_mode is not None:
            actions.set_conversation_filter.return_value = self._page(
                active=True, mode=active_mode,
            )
        return actions

    def test_filter_state_unknown_with_control_still_blocks_before_restore(self):
        """筛选控件存在但选中态无法识别时维持 filter_state_unknown 阻断，不尝试清除。"""

        actions = self._actions(active_mode=None)
        actions.read_conversation_list.return_value = self._page(active=None, mode=None)
        result = run_inbox_verify(self._request(), actions=actions)

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.reason_code, "filter_state_unknown")
        actions.restore_conversation_filter.assert_not_called()
        actions.locate_conversation.assert_not_called()
        actions.open_conversation.assert_not_called()

    def test_unknown_mode_clears_filter_and_reports_not_restored(self):
        """只有取消控件且模式未知时清除到未筛选并如实记录未恢复原筛选。"""

        actions = self._actions(active_mode=None)
        result = run_inbox_verify(self._request(), actions=actions)

        self.assertEqual(result.status, "verified")
        self.assertEqual(result.filter_restore, "not_restored_original_mode_unknown")
        actions.restore_conversation_filter.assert_called_once()
        self.assertFalse(
            actions.restore_conversation_filter.call_args.kwargs["original_active"],
        )
        actions.set_conversation_filter.assert_not_called()
        actions.return_to.assert_called_once()
        self.assertGreaterEqual(actions.locate_conversation.call_count, 1)
        self.assertEqual(actions.open_conversation.call_count, 1)

    def test_known_mode_reapplies_and_confirms_original_filter(self):
        """原模式可明确识别为 unread 时在结束时显式恢复并确认。"""

        actions = self._actions(active_mode="unread")
        result = run_inbox_verify(self._request(), actions=actions)

        self.assertEqual(result.status, "verified")
        self.assertEqual(result.filter_restore, "restored")
        actions.restore_conversation_filter.assert_called_once()
        self.assertFalse(
            actions.restore_conversation_filter.call_args.kwargs["original_active"],
        )
        actions.set_conversation_filter.assert_called_once()
        self.assertEqual(actions.set_conversation_filter.call_args.args[0], "unread")
        calls = [call[0] for call in actions.method_calls]
        self.assertLess(calls.index("return_to"), calls.index("set_conversation_filter"))

    def test_known_mode_restore_failure_or_unconfirmed_blocks(self):
        """已知模式恢复失败或未确认均返回 filter_restore_failed，不伪报 restored。"""

        actions = self._actions(
            active_mode="read", restored=self._error("filter_option_unavailable"),
        )
        result = run_inbox_verify(self._request(), actions=actions)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.reason_code, "filter_restore_failed")
        self.assertEqual(result.filter_restore, "failed")

        actions = self._actions(active_mode="read")
        actions.set_conversation_filter.return_value = self._page(
            active=False, mode="all",
        )
        result = run_inbox_verify(self._request(), actions=actions)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.reason_code, "filter_restore_failed")
        self.assertEqual(result.filter_restore, "failed")

    def test_clear_failure_keeps_real_reason_and_original_filter(self):
        """控件缺失/面板遮挡/清除确认失败返回真实 blocked 原因，不误报 target_unavailable。"""

        cases = (
            ("control_missing", "filter_cancel_control_unavailable", False, None),
            ("panel_covered", "filter_cancel_control_unavailable", False, None),
            ("clear_unconfirmed_raise", "filter_restore_unconfirmed", True, None),
            ("clear_unconfirmed_result", None, None, "unconfirmed"),
        )
        for name, reason, effect, mode in cases:
            with self.subTest(case=name):
                if mode == "unconfirmed":
                    actions = self._actions(active_mode=None)
                    actions.restore_conversation_filter.return_value = self._page(
                        active=True, mode=None,
                    )
                    result = run_inbox_verify(self._request(), actions=actions)
                    self.assertEqual(result.status, "blocked")
                    self.assertEqual(result.reason_code, "filter_clear_unconfirmed")
                    self.assertEqual(result.filter_restore, "restored")
                    actions.locate_conversation.assert_not_called()
                    continue
                actions = self._actions(
                    active_mode=None,
                    clear_error=self._error(reason, effect=bool(effect)),
                    preserved=self._page(active=True, mode=None),
                )
                result = run_inbox_verify(self._request(), actions=actions)
                self.assertEqual(result.status, "blocked")
                self.assertEqual(result.reason_code, reason)
                self.assertEqual(result.filter_restore, "restored")
                actions.locate_conversation.assert_not_called()
                actions.set_conversation_filter.assert_not_called()

    def test_failure_after_clear_keeps_core_reason_without_unknown_mode_block(self):
        """清除成功后核对失败仍恢复报告原失败原因，不因模式未知改成 blocked。"""

        actions = self._actions(active_mode=None, messages=[])
        result = run_inbox_verify(self._request(), actions=actions)

        self.assertEqual(result.status, "unverified")
        self.assertEqual(result.reason_code, "target_message_unavailable")
        self.assertEqual(result.filter_restore, "not_restored_original_mode_unknown")
        actions.set_conversation_filter.assert_not_called()


class InboxReplyRecordTests(unittest.TestCase):
    """验证人工回复预留 unknown 后可凭已核验出站收敛为 sent。"""

    def test_unknown_reservation_reconciles_to_sent_with_evidence(self):
        """unknown 不可降级；带证据转 sent 后待办关闭且重放幂等。"""
        from database.models import HRConversation, HRMessage
        from database.queries import boss_conversation_key
        from workflows.boss.unread_messages import _task_record

        key = boss_conversation_key("合成公司", "合成联系人")
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ctx = RunContext(connection=connection, operation_id="op-inbox-reply-record", max_seconds=600)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人",
                company="合成公司", position="合成职位"))
            insert_model(connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:00:00+08:00"))
            insert_model(connection, HRMessage(
                message_key="synthetic-in", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成入站问题",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-17T09:00:00+08:00"))
        task = _task_record(
            "synthetic-in", "合成入站问题",
            {"intent": "interested", "human_reason_codes": ["other_review_required"]}, None)
        followup_id, _created = records.save_hr_followup(ctx, "synthetic-in", task)
        decision_id, reserved = records.reserve_hr_followup_reply(ctx, "synthetic-in", followup_id)
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(ctx, decision_id, "unknown"))
        with self.assertRaises(records.RecordError):
            records.record_hr_followup_reply_result(ctx, decision_id, "not_performed")
        evidence = records.VerifiedOutbound(
            message_key="boss:unread:synthetic-outbound", conversation_key=key,
            platform="boss", direction="outbound", message_type="text",
            content="合成人工回复", observed_at="2026-12-17T09:05:00+08:00",
            classification="new_outbound_verified",
        )
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "sent", evidence=evidence))
        self.assertFalse(records.record_hr_followup_reply_result(
            ctx, decision_id, "sent", evidence=evidence))
        self.assertEqual(records.pending_hr_followup_count(connection), 0)
        stored = connection.execute(
            "SELECT message_key FROM hr_messages WHERE message_key = ?",
            ("boss:unread:synthetic-outbound",),
        ).fetchone()
        self.assertIsNotNone(stored)

    def test_old_target_and_repeated_replies_are_conversation_scoped(self):
        """旧目标非最新入站也可预留；成功后可再次预留；unknown 仍阻塞重放。"""
        from database.models import HRConversation, HRMessage
        from database.queries import boss_conversation_key
        from workflows.boss.unread_messages import _task_record

        key = boss_conversation_key("合成公司", "合成联系人")
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ctx = RunContext(connection=connection, operation_id="op-inbox-conversation", max_seconds=600)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人",
                company="合成公司", position="合成职位"))
            insert_model(connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:00:00+08:00"))
            for message_key, observed in (
                ("synthetic-old-in", "2026-12-17T09:00:00+08:00"),
                ("synthetic-new-in", "2026-12-17T09:05:00+08:00"),
            ):
                insert_model(connection, HRMessage(
                    message_key=message_key, conversation_key=key, platform="boss",
                    direction="inbound", message_type="text", content=message_key,
                    classification="unread_hr_evidence_v1", observed_at=observed))
        task = _task_record(
            "synthetic-old-in", "synthetic-old-in",
            {"intent": "interested", "human_reason_codes": ["other_review_required"]}, None)
        followup_id, _created = records.save_hr_followup(ctx, "synthetic-old-in", task)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, "synthetic-old-in", followup_id,
        )
        self.assertTrue(reserved)
        first_evidence = records.VerifiedOutbound(
            message_key="boss:unread:reply-1", conversation_key=key,
            platform="boss", direction="outbound", message_type="text",
            content="合成第一条回复", observed_at="2026-12-17T09:11:00+08:00",
            classification="new_outbound_verified",
        )
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "sent", evidence=first_evidence))
        self.assertEqual(records.pending_hr_followup_count(connection), 0)

        # 同会话前一次已成功手动回复后，无 pending 绑定仍可再次手动回复（含同文）。
        second_ctx = RunContext(connection=connection, operation_id="op-inbox-conversation-2", max_seconds=600)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=second_ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:12:00+08:00"))
        second_reply, created = records.reserve_hr_followup_reply(
            second_ctx, "synthetic-old-in", None,
        )
        self.assertTrue(created)
        second_evidence = records.VerifiedOutbound(
            message_key="boss:unread:reply-2", conversation_key=key,
            platform="boss", direction="outbound", message_type="text",
            content="合成第一条回复", observed_at="2026-12-17T09:13:00+08:00",
            classification="new_outbound_verified",
        )
        self.assertTrue(records.record_hr_followup_reply_result(
            second_ctx, second_reply, "sent", evidence=second_evidence))
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'"
        ).fetchone()[0], 2)

        # unknown 预留仍阻塞后续手动回复，不重放。
        third_ctx = RunContext(connection=connection, operation_id="op-inbox-conversation-3", max_seconds=600)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=third_ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:14:00+08:00"))
        unknown_reply, created = records.reserve_hr_followup_reply(
            third_ctx, "synthetic-old-in", None,
        )
        self.assertTrue(created)
        self.assertTrue(records.record_hr_followup_reply_result(
            third_ctx, unknown_reply, "unknown"))
        fourth_ctx = RunContext(connection=connection, operation_id="op-inbox-conversation-4", max_seconds=600)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=fourth_ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:15:00+08:00"))
        with self.assertRaises(records.RecordError):
            records.reserve_hr_followup_reply(fourth_ctx, "synthetic-old-in", None)

    def _seed_unknown_reply_for_confirmation(self, operation_id: str):
        """建立一条 unknown 人工回复记录及独立新 operation，返回记录所需上下文。"""

        from database.models import HRConversation, HRMessage
        from database.queries import boss_conversation_key

        key = boss_conversation_key("合成公司", "合成联系人")
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        origin = RunContext(connection=connection, operation_id=operation_id, max_seconds=600)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人",
                company="合成公司", position="合成职位"))
            insert_model(connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:00:00+08:00"))
            insert_model(connection, HRMessage(
                message_key="synthetic-in", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成入站问题",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-17T09:00:00+08:00"))
        followup_id, _created = records.save_hr_followup(origin, "synthetic-in", {
            "message_key": "synthetic-in", "original_question": "合成入站问题",
            "evidence": [{"message_key": "synthetic-in"}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": "合成回复",
        })
        decision_id, reserved = records.reserve_hr_followup_reply(
            origin, "synthetic-in", followup_id,
        )
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(
            origin, decision_id, "unknown",
        ))
        self.assertTrue(records.mark_followup_superseded(
            origin, followup_id, reason="newer_inbound_replied",
        ))
        reconcile_id = f"{operation_id}-reconcile"
        reconcile = RunContext(connection=connection, operation_id=reconcile_id, max_seconds=600)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=reconcile_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:10:00+08:00"))
        return connection, reconcile, key, decision_id

    def _not_sent_verification(self, **overrides):
        """构造通过只读核对且未发现出站的确认证据。"""

        value = {
            "status": "verified",
            "reason_code": None,
            "observed_at": "2026-12-17T09:11:00+08:00",
            "evidence_ref": "synthetic-evidence",
            "scan_complete": True,
            "budget_exhausted": False,
            "unmatched_outbound_message_keys": [],
        }
        value.update(overrides)
        return value

    def test_confirm_not_sent_is_explicit_cross_operation_and_idempotent(self):
        """仅凭显式确认和通过核验的证据可跨 operation 收敛 unknown 并允许重试预留。"""

        from database.queries import has_unresolved_inbox_send

        connection, reconcile, key, decision_id = self._seed_unknown_reply_for_confirmation(
            "op-inbox-confirm",
        )
        self.assertTrue(has_unresolved_inbox_send(connection, key))
        with self.assertRaises(records.RecordError) as denied:
            records.confirm_hr_followup_reply_not_sent(
                reconcile, decision_id, conversation_key=key,
                verification=self._not_sent_verification(), confirmed_not_sent=False,
            )
        self.assertEqual(denied.exception.reason, "hr_followup_reply_confirmation_required")
        self.assertTrue(records.confirm_hr_followup_reply_not_sent(
            reconcile, decision_id, conversation_key=key,
            verification=self._not_sent_verification(), confirmed_not_sent=True,
        ))
        self.assertFalse(has_unresolved_inbox_send(connection, key))
        self.assertFalse(records.confirm_hr_followup_reply_not_sent(
            reconcile, decision_id, conversation_key=key,
            verification=self._not_sent_verification(), confirmed_not_sent=True,
        ))
        row = connection.execute(
            "SELECT action_result, action_taken, decision_value FROM workflow_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()
        self.assertEqual((row["action_result"], row["action_taken"]), ("not_performed", 0))
        self.assertEqual(json.loads(row["decision_value"])["resolution"], "confirmed_not_sent")
        self.assertEqual(json.loads(row["decision_value"])["state"], "not_performed")
        retry_id, created = records.reserve_hr_followup_reply(reconcile, "synthetic-in", None)
        self.assertTrue(created)
        self.assertGreater(retry_id, decision_id)

    def test_confirm_not_sent_rejects_evidence_gaps_and_non_unknown_states(self):
        """无证据、证据显示出站、未核验或非 unknown 决定均不得降级。"""

        for name, verification in (
            ("outbound", self._not_sent_verification(
                unmatched_outbound_message_keys=["synthetic-out"],
            )),
            ("unverified", self._not_sent_verification(status="unverified")),
            ("missing_ref", self._not_sent_verification(evidence_ref=None)),
            ("absolute_ref", self._not_sent_verification(evidence_ref="/tmp/evidence")),
            ("budget", self._not_sent_verification(budget_exhausted=True)),
        ):
            with self.subTest(case=name):
                connection, reconcile, key, decision_id = self._seed_unknown_reply_for_confirmation(
                    f"op-inbox-evidence-{name}",
                )
                with self.assertRaises(records.RecordError) as rejected:
                    records.confirm_hr_followup_reply_not_sent(
                        reconcile, decision_id, conversation_key=key,
                        verification=verification, confirmed_not_sent=True,
                    )
                self.assertEqual(
                    rejected.exception.reason,
                    "hr_followup_reply_confirmation_evidence_invalid",
                )
                row = connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "unknown")

        connection, reconcile, key, decision_id = self._seed_unknown_reply_for_confirmation(
            "op-inbox-mismatch",
        )
        with self.assertRaises(records.RecordError) as mismatch:
            records.confirm_hr_followup_reply_not_sent(
                reconcile, decision_id, conversation_key="boss:contact:other",
                verification=self._not_sent_verification(), confirmed_not_sent=True,
            )
        self.assertEqual(mismatch.exception.reason, "hr_followup_reply_target_mismatch")
        with self.assertRaises(records.RecordError) as bad_draft:
            records.confirm_hr_followup_reply_not_sent(
                reconcile, decision_id, conversation_key=key,
                verification=self._not_sent_verification(), confirmed_not_sent=True,
                residual_draft_sha256="not-a-sha256",
            )
        self.assertEqual(
            bad_draft.exception.reason,
            "hr_followup_reply_confirmation_evidence_invalid",
        )

        from database.models import HRMessage
        from database.queries import boss_conversation_key

        key = boss_conversation_key("合成公司2", "合成联系人2")
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ctx = RunContext(connection=connection, operation_id="op-inbox-performed", max_seconds=600)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-17T09:20:00+08:00"))
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人2",
                company="合成公司2", position="合成职位"))
            insert_model(connection, HRMessage(
                message_key="synthetic-in-2", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成入站问题2",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-17T09:20:00+08:00"))
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, "synthetic-in-2", None,
        )
        self.assertTrue(reserved)
        evidence = records.VerifiedOutbound(
            message_key="synthetic-sent-out", conversation_key=key,
            platform="boss", direction="outbound", message_type="text",
            content="合成回复", observed_at="2026-12-17T09:21:00+08:00",
            classification="new_outbound_verified",
        )
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "sent", evidence=evidence,
        ))
        with self.assertRaises(records.RecordError) as not_unknown:
            records.confirm_hr_followup_reply_not_sent(
                ctx, decision_id, conversation_key=key,
                verification=self._not_sent_verification(), confirmed_not_sent=True,
            )
        self.assertEqual(not_unknown.exception.reason, "hr_followup_reply_not_unknown")
        self.assertEqual(connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?", (decision_id,),
        ).fetchone()["action_result"], "performed")


class UnknownActionReconcileAndOperationFinalizeTests(unittest.TestCase):
    """覆盖顶部入口 unknown 只读收敛、admission 解除与暂停/失败终态审计。"""

    conversation_key = "boss:contact:synthetic-unknown-action"
    message_key = "boss:unread:synthetic-unknown-action"
    observation_key = "boss:observation:synthetic-unknown-action"

    def _seed(self, connection) -> tuple[int, int, int]:
        """建立旧 unread_hr operation 及 unknown discovery/graph_action/followup。"""

        now = "2026-12-20T09:00:00+08:00"
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-unknown-old", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at=now,
            ))
        discovery_payload = {
            "version": 1, "state": "unknown", "platform": "boss",
            "conversation_key": self.conversation_key,
            "observation": {"ref": {
                "company": "合成公司", "contact": "合成联系人",
                "job": "合成职位", "identity_ambiguous": False,
            }},
            "capture_complete": False,
        }
        graph_payload = {
            "version": 1, "state": "unknown", "action_type": "unread_wechat_entry",
            "transitions": [], "reconcile_attempts": 0,
        }
        followup_payload = {
            "version": 1, "state": "pending", "conversation_key": self.conversation_key,
            "message_key": self.message_key, "reason_codes": ["unknown_action"],
            "unknown_action_type": "unread_wechat_entry",
        }
        with transaction(connection):
            discovery_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="unread_discovery", subject_type="capture",
                subject_key=self.observation_key,
                decision_value=json.dumps(discovery_payload, ensure_ascii=False),
                authorized=True, authorization_source="none", action_taken=1,
                action_result="unknown", created_at=now, updated_at=now,
            ))
            graph_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="graph_action", subject_type="conversation",
                subject_key=self.conversation_key,
                decision_value=json.dumps(graph_payload, ensure_ascii=False),
                authorized=False, authorization_source="none", action_taken=1,
                action_result="unknown", created_at=now, updated_at=now,
            ))
            followup_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="hr_followup", subject_type="message",
                subject_key=self.message_key,
                decision_value=json.dumps(followup_payload, ensure_ascii=False),
                authorized=False, authorization_source="none", action_taken=0,
                action_result="pending", created_at=now, updated_at=now,
            ))
        return int(discovery_id), int(graph_id), int(followup_id)

    def _runtime(self, connection):
        """构造只含 admission/finalize 所需字段的合成运行时。"""

        ctx = RunContext(connection=connection, operation_id="op-new-verify", max_seconds=60)
        return SimpleNamespace(
            ctx=ctx, counts=dict(unread_graph._base_counts()),
            authorize_actions={"resume": True, "wechat": True, "phone": True},
            checkpoint=SimpleNamespace(update=lambda *a, **k: None, resolve=lambda reason: None),
            recovery={}, connection=connection,
        )

    def test_wechat_unknown_reconcile_updates_three_records_and_unblocks_admission(self):
        """perform 证明后 graph_action/followup/discovery 原子收敛，admission 不再暂停。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        discovery_id, graph_id, followup_id = self._seed(connection)
        runtime = self._runtime(connection)
        blocked = unread_nodes_entry._UnreadEntryNodes(runtime).admission({})
        self.assertEqual(blocked["status"], "paused")
        self.assertEqual(blocked["reason"], "unresolved_discovery_requires_reconciliation")

        records.reconcile_unknown_unread_action(
            runtime.ctx, discovery_id=discovery_id, graph_action_id=graph_id,
            followup_id=followup_id, subject_key=self.conversation_key,
            action_type="unread_wechat_entry", result="performed",
            evidence={"source": "inbox_reconcile", "entry_state": "performed"},
            note="reconciled_unread_wechat_entry_performed",
        )
        graph = connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (graph_id,),
        ).fetchone()
        self.assertEqual(graph["action_result"], "performed")
        graph_value = json.loads(graph["decision_value"])
        self.assertEqual(graph_value["state"], "performed")
        self.assertEqual(graph_value["transitions"][-1]["from"], "unknown")
        followup = connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (followup_id,),
        ).fetchone()
        self.assertEqual(followup["action_result"], "answered")
        self.assertEqual(json.loads(followup["decision_value"])["resolution"], "performed")
        discovery = connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (discovery_id,),
        ).fetchone()
        self.assertEqual(discovery["action_result"], "performed")
        self.assertEqual(
            json.loads(discovery["decision_value"])["reconciled_from"], "unknown")
        self.assertEqual(records.unresolved_unread_discoveries(connection), [])

        admitted = unread_nodes_entry._UnreadEntryNodes(runtime).admission({})
        self.assertEqual(admitted["stage"], "admitted")
        self.assertIsNone(admitted["pause_reason"])

    def test_paused_and_completed_finalize_write_operation_audit(self):
        """暂停/完成路径均写入 ended_at/final_status/final_reason 与真实计数。"""

        paused_connection = open_db(":memory:")
        self.addCleanup(paused_connection.close)
        self._seed(paused_connection)
        paused_runtime = self._runtime(paused_connection)
        paused_runtime.ctx.operation_id = "op-unknown-old"
        paused = unread_nodes_exit._UnreadExitNodes(paused_runtime).finalize(
            {"status": "paused", "reason": "unknown_page", "page_kind": "unknown"})
        self.assertEqual(paused["status"], "paused")
        row = paused_connection.execute(
            "SELECT ended_at, final_status, final_reason, action_count,"
            " decisions_count FROM operation_records WHERE operation_id = ?",
            ("op-unknown-old",),
        ).fetchone()
        self.assertIsNotNone(row["ended_at"])
        self.assertEqual(row["final_status"], "paused")
        self.assertEqual(row["final_reason"], "unknown_page")
        self.assertEqual(row["decisions_count"], 3)
        self.assertEqual(row["action_count"], 2)

        completed_connection = open_db(":memory:")
        self.addCleanup(completed_connection.close)
        with transaction(completed_connection):
            insert_model(completed_connection, OperationRecord(
                operation_id="op-completed", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T09:00:00+08:00",
            ))
        completed_runtime = self._runtime(completed_connection)
        completed_runtime.ctx.operation_id = "op-completed"
        completed = unread_nodes_exit._UnreadExitNodes(completed_runtime).finalize(
            {"status": "completed", "reason": None, "page_kind": "messages"})
        self.assertEqual(completed["status"], "completed")
        row = completed_connection.execute(
            "SELECT ended_at, final_status, final_reason FROM operation_records"
            " WHERE operation_id = ?", ("op-completed",),
        ).fetchone()
        self.assertIsNotNone(row["ended_at"])
        self.assertEqual(row["final_status"], "completed")
        self.assertIsNone(row["final_reason"])

    def test_failed_finalize_and_paused_operation_reuse(self):
        """失败路径写 failed 终态；暂停 operation 仍可被下一次根运行复用。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        runtime = self._runtime(connection)
        runtime.ctx.operation_id = "op-unknown-old"
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-unknown-old", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T09:00:00+08:00",
            ))
        unread_nodes_exit._UnreadExitNodes(runtime).finalize(
            {"status": "failed", "reason": "synthetic_failure"})
        row = connection.execute(
            "SELECT ended_at, final_status, final_reason FROM operation_records"
            " WHERE operation_id = ?", ("op-unknown-old",),
        ).fetchone()
        self.assertIsNotNone(row["ended_at"])
        self.assertEqual(row["final_status"], "failed")
        self.assertEqual(row["final_reason"], "synthetic_failure")

        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-paused", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T10:00:00+08:00",
                ended_at="2026-12-20T10:01:00+08:00",
                final_status="paused", final_reason="unknown_page",
            ))
        root, created = records.ensure_root_operation(
            connection, workflow_id=records.HR_WORKFLOW_ID, platform="boss",
            operation_id="op-candidate",
        )
        self.assertFalse(created)
        self.assertEqual(root, "op-paused")

    def test_partial_coverage_unproven_finalize_and_reused_paused_operation_audit(self):
        """覆盖未证明 partial 写准确终态并暴露脱敏字段；复用暂停 operation 后终态被更新。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-coverage", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T09:00:00+08:00",
            ))
            insert_model(connection, OperationRecord(
                operation_id="op-paused-reuse", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-20T09:00:00+08:00",
                ended_at="2026-12-20T09:01:00+08:00",
                final_status="paused", final_reason="unknown_page",
            ))

        runtime = self._runtime(connection)
        runtime.ctx.operation_id = "op-coverage"
        runtime.counts["_status"] = "partial"
        runtime.counts["_reason_text"] = "list_coverage_unproven"
        result = unread_nodes_exit._UnreadExitNodes(runtime).finalize({
            "status": "completed", "reason": None, "page_kind": "messages",
            "coverage_unproven": True, "seen_viewports": ["viewport-1", "viewport-2"],
        })
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reason"], "list_coverage_unproven")
        row = connection.execute(
            "SELECT ended_at, final_status, final_reason FROM operation_records"
            " WHERE operation_id = 'op-coverage'"
        ).fetchone()
        self.assertIsNotNone(row["ended_at"])
        self.assertEqual(row["final_status"], "partial")
        self.assertEqual(row["final_reason"], "list_coverage_unproven")

        runtime.checkpoint = SimpleNamespace(
            update=lambda *a, **k: None, resolve=lambda reason: None,
            summary=lambda: {},
        )
        runtime.ui_recovery = SimpleNamespace(attempts=0)
        runtime.pending_fact_keys = set()
        runtime.phase_timing_payload = lambda: {}
        runtime.max_conversations = None
        payload = unread_graph._result_payload(
            runtime, {
                "status": "partial", "reason": "list_coverage_unproven",
                "stage": "finalized", "coverage_unproven": True,
                "seen_viewports": ["viewport-1", "viewport-2"],
            },
            resumed=False, created=True,
            checkpoint_file=Path("synthetic.sqlite3"),
        )
        self.assertEqual(payload["scan_scope"], "observed_viewports")
        self.assertTrue(payload["coverage_unproven"])
        self.assertEqual(payload["observed_viewports"], 2)

        root, created = records.ensure_root_operation(
            connection, workflow_id=records.HR_WORKFLOW_ID, platform="boss",
            operation_id="op-new-candidate",
        )
        self.assertFalse(created)
        self.assertEqual(root, "op-paused-reuse")
        reused_runtime = self._runtime(connection)
        reused_runtime.ctx.operation_id = root
        reused_runtime.counts["_status"] = "partial"
        reused_runtime.counts["_reason_text"] = "list_coverage_unproven"
        reused = unread_nodes_exit._UnreadExitNodes(reused_runtime).finalize({
            "status": "completed", "reason": None, "page_kind": "messages",
        })
        self.assertEqual(reused["status"], "partial")
        self.assertEqual(reused["reason"], "list_coverage_unproven")
        reused_row = connection.execute(
            "SELECT ended_at, final_status, final_reason FROM operation_records"
            " WHERE operation_id = 'op-paused-reuse'"
        ).fetchone()
        self.assertIsNotNone(reused_row["ended_at"])
        self.assertNotEqual(reused_row["ended_at"], "2026-12-20T09:01:00+08:00")
        self.assertEqual(reused_row["final_status"], "partial")
        self.assertEqual(reused_row["final_reason"], "list_coverage_unproven")


class UnknownSendReconcileRecordTests(unittest.TestCase):
    """覆盖 unknown_send（unread_reply_send）的只读证据原子收敛与幂等。"""

    CONVERSATION = "boss:contact:synthetic-unknown-send"
    MESSAGE = "boss:unread:synthetic-unknown-send"
    OBSERVATION = "boss:observation:synthetic-unknown-send"
    REPLY_TEXT = "合成回复原文"
    OUTBOUND_KEY = "boss:unread:outbound:synthetic-verified"

    def _seed(self, connection):
        """建立 unknown_send 对应的 discovery/graph_action/hr_reply/followup 记录。"""

        now = "2026-12-25T09:00:00+08:00"
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-unknown-send-old", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at=now,
            ))
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION, platform="boss",
                contact_name="合成联系人", company="合成公司", position="合成职位",
            ))
            insert_model(connection, HRMessage(
                message_key=self.MESSAGE, conversation_key=self.CONVERSATION,
                platform="boss", direction="inbound", message_type="text",
                content="合成入站问题", classification="unread_hr_evidence_v1",
                observed_at=now,
            ))
        with transaction(connection):
            discovery_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-send-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="unread_discovery", subject_type="capture",
                subject_key=self.OBSERVATION,
                decision_value=json.dumps({
                    "version": 1, "state": "unknown", "platform": "boss",
                    "conversation_key": self.CONVERSATION,
                    "observation": {"ref": {
                        "company": "合成公司", "contact": "合成联系人",
                        "job": "合成职位", "identity_ambiguous": False,
                    }},
                }, ensure_ascii=False),
                authorized=True, authorization_source="none", action_taken=1,
                action_result="unknown", created_at=now, updated_at=now,
            ))
            reply_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-send-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="hr_reply", subject_type="message", subject_key=self.MESSAGE,
                decision_value=json.dumps({
                    "version": 1, "state": "unknown",
                    "reply_text": self.REPLY_TEXT,
                }, ensure_ascii=False),
                authorized=True, authorization_source="policy_default", action_taken=1,
                action_result="unknown", created_at=now, updated_at=now,
            ))
            input_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-send-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="graph_action", subject_type="message", subject_key=self.MESSAGE,
                decision_value=json.dumps({
                    "version": 1, "state": "reserved", "action_type": "unread_reply_input",
                    "subject_type": "message", "subject_key": self.MESSAGE,
                    "transitions": [], "reconcile_attempts": 0,
                }, ensure_ascii=False),
                authorized=False, authorization_source="none", action_taken=0,
                action_result="pending", created_at=now, updated_at=now,
            ))
            send_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-send-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="graph_action", subject_type="message", subject_key=self.MESSAGE,
                decision_value=json.dumps({
                    "version": 1, "state": "unknown", "action_type": "unread_reply_send",
                    "subject_type": "message", "subject_key": self.MESSAGE,
                    "transitions": [{"from": "reserved", "to": "unknown",
                                     "at": now, "observed": False}],
                    "reconcile_attempts": 0,
                }, ensure_ascii=False),
                authorized=False, authorization_source="none", action_taken=1,
                action_result="unknown", created_at=now, updated_at=now,
            ))
            followup_id = insert_model(connection, WorkflowDecisionRecord(
                operation_id="op-unknown-send-old", workflow_id=records.HR_WORKFLOW_ID,
                decision_type="hr_followup", subject_type="message", subject_key=self.MESSAGE,
                decision_value=json.dumps({
                    "version": 1, "state": "pending",
                    "conversation_key": self.CONVERSATION,
                    "message_key": self.MESSAGE,
                    "reason_codes": ["unknown_send"],
                    "unknown_action_type": "unread_reply_send",
                }, ensure_ascii=False),
                authorized=False, authorization_source="none", action_taken=0,
                action_result="pending", created_at=now, updated_at=now,
            ))
        return int(discovery_id), int(reply_id), int(input_id), int(send_id), int(followup_id)

    def _ctx(self, connection, operation_id="op-unknown-send-verify"):
        """登记新的只读核对 operation 并返回运行时上下文。"""

        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-25T09:05:00+08:00",
            ))
        return RunContext(connection, operation_id, 90)

    def _verification(self, result, *, keys=()):
        """构造通过只读核对的结构化脱敏证据。"""

        return {
            "source": "inbox_verify",
            "status": "verified",
            "reason_code": (
                "outbound_unique_match" if result == "performed"
                else "outbound_matches_zero"
            ),
            "observed_at": "2026-12-25T09:05:00+08:00",
            "evidence_ref": "synthetic-evidence-ref",
            "scan_complete": True,
            "budget_exhausted": False,
            "target_inbound_visible": True,
            "unmatched_outbound_message_keys": list(keys),
        }

    def _rows(self, connection, ids):
        """读取关键决策行的 action_result、action_taken 与 payload。"""

        discovery_id, reply_id, input_id, send_id, followup_id = ids
        rows = {}
        for name, decision_id in (
            ("discovery", discovery_id), ("reply", reply_id), ("input", input_id),
            ("send", send_id), ("followup", followup_id),
        ):
            row = connection.execute(
                "SELECT action_result, action_taken, decision_value"
                " FROM workflow_decisions WHERE id = ?", (decision_id,),
            ).fetchone()
            rows[name] = (row["action_result"], row["action_taken"],
                          json.loads(row["decision_value"]))
        return rows

    def test_zero_match_converges_not_performed_and_unblocks_admission(self):
        """尾部与目标范围完整且零匹配时，未发出收敛关闭全部关联记录并解除准入。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ids = self._seed(connection)
        ctx = self._ctx(connection)
        runtime = SimpleNamespace(
            ctx=ctx, counts=dict(unread_graph._base_counts()),
            authorize_actions={"resume": True, "wechat": True, "phone": True},
            checkpoint=SimpleNamespace(update=lambda *a, **k: None, resolve=lambda reason: None),
            recovery={}, connection=connection,
        )
        blocked = unread_nodes_entry._UnreadEntryNodes(runtime).admission({})
        self.assertEqual(blocked["reason"], "unresolved_discovery_requires_reconciliation")

        self.assertTrue(records.reconcile_unknown_unread_reply_send(
            ctx, conversation_key=self.CONVERSATION, message_key=self.MESSAGE,
            followup_id=ids[4], result="not_performed",
            verification=self._verification("not_performed"),
            note="unknown_send_verified_not_sent",
        ))
        rows = self._rows(connection, ids)
        self.assertEqual(rows["reply"][0], "not_performed")
        self.assertEqual(rows["reply"][1], 0)
        self.assertEqual(rows["reply"][2]["state"], "not_performed")
        self.assertEqual(rows["reply"][2]["reconcile_evidence"]["reason_code"],
                         "outbound_matches_zero")
        self.assertEqual(rows["send"][0], "not_performed")
        self.assertEqual(rows["send"][2]["state"], "not_performed")
        self.assertEqual(rows["input"][0], "not_performed")
        self.assertEqual(rows["input"][2]["state"], "not_performed")
        self.assertEqual(rows["followup"][0], "dismissed")
        self.assertEqual(rows["followup"][2]["resolution"], "not_performed")
        self.assertEqual(rows["discovery"][0], "not_performed")
        self.assertEqual(rows["discovery"][2]["reconciled_from"], "unknown")
        self.assertEqual(records.unresolved_unread_discoveries(connection), [])
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'"
        ).fetchone()[0], 0)
        self.assertEqual(rows["reply"][2]["transitions"][-1]["to"], "not_performed")

        admitted = unread_nodes_entry._UnreadEntryNodes(runtime).admission({})
        self.assertEqual(admitted["stage"], "admitted")
        self.assertIsNone(admitted["pause_reason"])
        before = {name: json.dumps(row[2], sort_keys=True, ensure_ascii=False)
                  for name, row in rows.items()}
        # 重复收敛幂等：不变更状态/transition，不新增消息。
        self.assertTrue(records.reconcile_unknown_unread_reply_send(
            ctx, conversation_key=self.CONVERSATION, message_key=self.MESSAGE,
            followup_id=ids[4], result="not_performed",
            verification=self._verification("not_performed"),
            note="unknown_send_verified_not_sent",
        ))
        after = self._rows(connection, ids)
        for name in before:
            self.assertEqual(json.dumps(after[name][2], sort_keys=True, ensure_ascii=False),
                             before[name])

    def test_unique_match_converges_performed_answered_and_is_idempotent(self):
        """恰有一条匹配回复原文的未记录出站时收敛为已发送并保存唯一出站。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ids = self._seed(connection)
        ctx = self._ctx(connection)
        self.assertTrue(records.reconcile_unknown_unread_reply_send(
            ctx, conversation_key=self.CONVERSATION, message_key=self.MESSAGE,
            followup_id=ids[4], result="performed",
            verification=self._verification("performed", keys=(self.OUTBOUND_KEY,)),
            outbound_message_key=self.OUTBOUND_KEY, outbound_text=self.REPLY_TEXT,
            note="unknown_send_verified_sent",
        ))
        rows = self._rows(connection, ids)
        self.assertEqual(rows["reply"][0], "performed")
        self.assertEqual(rows["reply"][2]["state"], "sent")
        self.assertEqual(rows["reply"][2]["outbound_message_key"], self.OUTBOUND_KEY)
        self.assertEqual(rows["send"][0], "performed")
        self.assertEqual(rows["input"][0], "performed")
        self.assertEqual(rows["followup"][0], "answered")
        self.assertEqual(rows["followup"][2]["resolution"], "performed")
        self.assertEqual(rows["discovery"][0], "performed")
        self.assertEqual(records.unresolved_unread_discoveries(connection), [])
        outbound = connection.execute(
            "SELECT direction, content, classification, reason_code"
            " FROM hr_messages WHERE message_key = ?", (self.OUTBOUND_KEY,),
        ).fetchone()
        self.assertEqual(
            (outbound["direction"], outbound["content"], outbound["classification"],
             outbound["reason_code"]),
            ("outbound", self.REPLY_TEXT, "new_outbound_verified",
             "unread_hr_reply_verified"),
        )
        transitions_before = len(rows["reply"][2]["transitions"])
        self.assertTrue(records.reconcile_unknown_unread_reply_send(
            ctx, conversation_key=self.CONVERSATION, message_key=self.MESSAGE,
            followup_id=ids[4], result="performed",
            verification=self._verification("performed", keys=(self.OUTBOUND_KEY,)),
            outbound_message_key=self.OUTBOUND_KEY, outbound_text=self.REPLY_TEXT,
            note="unknown_send_verified_sent",
        ))
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE message_key = ?", (self.OUTBOUND_KEY,),
        ).fetchone()[0], 1)
        self.assertEqual(len(self._rows(connection, ids)["reply"][2]["transitions"]),
                         transitions_before)

    def test_invalid_or_mismatched_evidence_keeps_all_records_unknown(self):
        """文案不一致、发现出站或身份不符时拒绝收敛且不留下部分更新。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ids = self._seed(connection)
        ctx = self._ctx(connection)
        cases = (
            ("not_performed_with_outbound",
             dict(result="not_performed",
                  verification=self._verification("not_performed", keys=(self.OUTBOUND_KEY,))),
             "unread_reply_send_evidence_invalid"),
            ("performed_text_mismatch",
             dict(result="performed",
                  verification=self._verification("performed", keys=(self.OUTBOUND_KEY,)),
                  outbound_message_key=self.OUTBOUND_KEY, outbound_text="不同文案"),
             "unread_reply_send_evidence_invalid"),
            ("performed_missing_key",
             dict(result="performed",
                  verification=self._verification("performed", keys=()),
                  outbound_message_key=None, outbound_text=self.REPLY_TEXT),
             "unread_reply_send_evidence_invalid"),
            ("performed_multiple_keys",
             dict(result="performed",
                  verification=self._verification(
                      "performed", keys=(self.OUTBOUND_KEY, "boss:unread:outbound:second"),
                  ),
                  outbound_message_key=self.OUTBOUND_KEY, outbound_text=self.REPLY_TEXT),
             "unread_reply_send_evidence_invalid"),
            ("performed_budget_exhausted",
             dict(result="performed",
                  verification={
                      **self._verification("performed", keys=(self.OUTBOUND_KEY,)),
                      "budget_exhausted": True,
                  },
                  outbound_message_key=self.OUTBOUND_KEY, outbound_text=self.REPLY_TEXT),
             "unread_reply_send_evidence_invalid"),
            ("performed_wrong_reason_code",
             dict(result="performed",
                  verification={
                      **self._verification("performed", keys=(self.OUTBOUND_KEY,)),
                      "reason_code": "outbound_matches_zero",
                  },
                  outbound_message_key=self.OUTBOUND_KEY, outbound_text=self.REPLY_TEXT),
             "unread_reply_send_evidence_invalid"),
            ("performed_missing_text",
             dict(result="performed",
                  verification=self._verification("performed", keys=(self.OUTBOUND_KEY,)),
                  outbound_message_key=self.OUTBOUND_KEY, outbound_text=None),
             "unread_reply_send_evidence_invalid"),
            ("result_invalid",
             dict(result="unknown",
                  verification=self._verification("not_performed")),
             "unread_reconcile_result_invalid"),
        )
        for name, kwargs, expected_reason in cases:
            with self.subTest(case=name):
                with self.assertRaises(records.RecordError) as rejected:
                    records.reconcile_unknown_unread_reply_send(
                        ctx, conversation_key=self.CONVERSATION, message_key=self.MESSAGE,
                        followup_id=ids[4],
                        note="unknown_send_verified",
                        **kwargs,
                    )
                self.assertEqual(rejected.exception.reason, expected_reason)
                rows = self._rows(connection, ids)
                self.assertEqual(rows["reply"][0], "unknown")
                self.assertEqual(rows["send"][0], "unknown")
                self.assertEqual(rows["input"][0], "pending")
                self.assertEqual(rows["followup"][0], "pending")
                self.assertEqual(rows["discovery"][0], "unknown")
                self.assertEqual(len(records.unresolved_unread_discoveries(connection)), 1)
        with self.assertRaises(records.RecordError) as mismatch:
            records.reconcile_unknown_unread_reply_send(
                ctx, conversation_key="boss:contact:other", message_key=self.MESSAGE,
                followup_id=ids[4], result="not_performed",
                verification=self._verification("not_performed"),
                note="unknown_send_verified_not_sent",
            )
        self.assertEqual(mismatch.exception.reason, "hr_evidence_conversation_mismatch")


class UnreadReviewRecordTests(unittest.TestCase):
    """持久未读审核项的幂等创建、脱敏与人工关闭合同。"""

    def test_save_is_idempotent_and_resolve_closes_once(self) -> None:
        """相同 kind/reason/scope 复用同一 pending 项；关闭后不反转、不含明文身份。"""

        from workflows.unread_review import (
            count_pending_unread_reviews,
            list_pending_unread_reviews,
            resolve_unread_review,
            save_unread_review,
        )

        connection = open_db(":memory:")
        ctx = RunContext(connection=connection, operation_id="op-review", max_seconds=60)
        try:
            with transaction(connection):
                insert_model(connection, OperationRecord(
                    operation_id="op-review", platform="boss", workflow_id="unread_hr",
                    started_at="2026-12-22T10:00:00+08:00",
                ))
            first, created = save_unread_review(
                ctx, kind="capture_needs_review", reason="no_inbound_evidence",
                category="B", conversation_key="synthetic-contact-key",
            )
            second, created_again = save_unread_review(
                ctx, kind="capture_needs_review", reason="no_inbound_evidence",
                category="B", conversation_key="synthetic-contact-key",
            )
            other, created_other = save_unread_review(
                ctx, kind="capture_needs_review", reason="no_inbound_evidence",
                category="B", conversation_key="synthetic-other-key",
            )
            self.assertEqual((first, created), (second, True))
            self.assertFalse(created_again)
            self.assertTrue(created_other)
            self.assertNotEqual(first, other)
            self.assertEqual(count_pending_unread_reviews(connection), 2)
            pending = list_pending_unread_reviews(connection)
            self.assertEqual(len(pending), 2)
            row = connection.execute(
                "SELECT subject_key, decision_value FROM workflow_decisions WHERE id = ?",
                (first,),
            ).fetchone()
            self.assertNotIn("synthetic-contact-key", row["subject_key"])
            self.assertNotIn("synthetic-contact-key", row["decision_value"])
            self.assertTrue(resolve_unread_review(
                ctx, first, resolution="dismissed", note="用户已确认",
            ))
            self.assertFalse(resolve_unread_review(
                ctx, first, resolution="dismissed", note="重复关闭",
            ))
            self.assertEqual(count_pending_unread_reviews(connection), 1)
        finally:
            connection.close()

    def test_record_run_review_writes_local_iso_operation_timestamps(self) -> None:
        """旧默认值库上多轮记录运行审核仍写本地 ISO，重复审核幂等且 schema 校验通过。"""

        from workflows.unread_review import record_run_review

        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        legacy_created_at = (
            "    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n"
            ");\n"
            "CREATE INDEX IF NOT EXISTS idx_operation_records_started_at"
        )
        current_created_at = (
            "    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+08:00', 'now', '+8 hours'))\n"
            ");\n"
            "CREATE INDEX IF NOT EXISTS idx_operation_records_started_at"
        )
        legacy_schema = schema.replace(current_created_at, legacy_created_at)
        self.assertNotEqual(legacy_schema, schema)
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "legacy-review.sqlite3"
            existing = "2026-12-24T10:00:00+08:00"
            seed = sqlite3.connect(db_path)
            try:
                seed.executescript(legacy_schema)
                seed.execute(
                    "INSERT INTO operation_records(operation_id, platform, workflow_id,"
                    " started_at, ended_at, final_status, final_reason, created_at)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    ("op-existing", "boss", "unread_hr", existing, existing,
                     "completed", "existing", existing),
                )
                seed.commit()
            finally:
                seed.close()

            first = record_run_review(
                db_path, kind="review_required", reason="identity_mismatch", category="B",
            )
            repeated = record_run_review(
                db_path, kind="review_required", reason="identity_mismatch", category="B",
            )
            second = record_run_review(
                db_path, kind="unknown_quarantine", reason="unread_messages_unknown",
                category="unknown",
            )
            self.assertTrue(first["created"])
            self.assertFalse(repeated["created"])
            self.assertEqual(repeated["decision_id"], first["decision_id"])
            self.assertTrue(second["created"])
            self.assertNotEqual(second["decision_id"], first["decision_id"])

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            try:
                operations = conn.execute(
                    "SELECT operation_id, workflow_id, started_at, ended_at, final_status,"
                    " final_reason, created_at FROM operation_records ORDER BY rowid"
                ).fetchall()
                decisions = conn.execute(
                    "SELECT operation_id, decision_value, created_at, updated_at"
                    " FROM workflow_decisions WHERE decision_type = 'unread_review'"
                    " ORDER BY id"
                ).fetchall()
            finally:
                conn.close()
            report = validate_schema_report(db_path)

        self.assertEqual(len(operations), 3)
        self.assertEqual(operations[0]["operation_id"], "op-existing")
        self.assertEqual(operations[0]["created_at"], existing)
        timestamp = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$"
        for row in operations[1:]:
            self.assertEqual(row["workflow_id"], "auto_supervisor")
            self.assertEqual(row["final_status"], "completed")
            self.assertEqual(row["final_reason"], "review_recorded")
            self.assertEqual(row["started_at"], row["ended_at"])
            self.assertEqual(row["started_at"], row["created_at"])
            for key in ("started_at", "ended_at", "created_at"):
                self.assertRegex(row[key], timestamp)
        self.assertEqual(len(decisions), 2)
        self.assertEqual(len({row["operation_id"] for row in decisions}), 2)
        for row in decisions:
            self.assertRegex(row["created_at"], timestamp)
            self.assertRegex(row["updated_at"], timestamp)
            self.assertEqual(
                json.loads(row["decision_value"])["created_at"], row["created_at"]
            )
        self.assertTrue(report["valid"], report["reason_codes"])
        self.assertNotIn("timestamp_format_mixed", report["reason_codes"])
        for column in ("started_at", "ended_at", "created_at"):
            formats = report["timestamp_formats"][f"operation_records.{column}"]
            self.assertEqual(formats["legacy_space_count"], 0)
            self.assertEqual(formats["local_iso_0800_count"], 3)
