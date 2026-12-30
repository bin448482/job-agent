"""Inbox 回复、草稿与 unknown 现状合同测试：校验、分支结果、记录与确认收敛边界。"""

import json
import unittest
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import patch

from actions.boss.messages import chat_input_draft_sha256
from database.models import (
    HRConversation, HRMessage, OperationRecord, WorkflowDecision as WorkflowDecisionRecord,
)
from database.queries import insert_model, transaction
from tests.test_workflows.workflow_test_helpers import make_unread_identity_context
from workflows import records
from workflows.boss.inbox_reply import (
    InboxReconcileReplyInput,
    InboxReplyInput,
    run_inbox_reconcile_reply,
    run_inbox_reply,
)
from workflows.boss.inbox_verify import InboxVerifyResult
from workflows.context import RunContext


CONVERSATION = "boss:contact:contract-inbox"
MESSAGE = "boss:unread:contract-inbox-message"
CONTACT = "合成联系人"
COMPANY = "合成公司"
SERIAL = "synthetic-serial"
OPERATION = "op-contract-inbox"
OBSERVED_AT = "2026-12-20T10:00:00+08:00"


class InboxReplyContractTests(unittest.TestCase):
    """表驱动断言 Inbox 回复与 unknown 收敛的当前允许/拒绝分支。"""

    def _seed_inbox(self) -> RunContext:
        """建立带一条未读 HR 入站证据的独立内存库与 operation。"""

        ctx = make_unread_identity_context(self, operation_id=OPERATION, max_seconds=90)
        with transaction(ctx.connection):
            insert_model(ctx.connection, HRConversation(
                conversation_key=CONVERSATION, platform="boss",
                contact_name=CONTACT, company=COMPANY, position="合成职位",
            ))
            insert_model(ctx.connection, HRMessage(
                message_key=MESSAGE, conversation_key=CONVERSATION, platform="boss",
                direction="inbound", message_type="text", content="合成问题",
                classification="unread_hr_evidence_v1", observed_at=OBSERVED_AT,
            ))
        return ctx

    def _reply_request(self, **overrides) -> InboxReplyInput:
        """构造合法回复输入后按场景覆盖单个字段。"""

        values = {
            "item_id": CONVERSATION,
            "conversation_key": CONVERSATION,
            "message_key": MESSAGE,
            "followup_ids": (),
            "contact_name": CONTACT,
            "company": COMPANY,
            "preview_hash": None,
            "serial": SERIAL,
            "operation_id": OPERATION,
            "text": "合成回复",
            "job": "合成职位",
            "confirmed_replace_draft": False,
        }
        values.update(overrides)
        return InboxReplyInput(**values)

    def _reconcile_request(self, **overrides) -> InboxReconcileReplyInput:
        """构造合法确认未发出输入后按场景覆盖单个字段。"""

        values = {
            "item_id": CONVERSATION,
            "conversation_key": CONVERSATION,
            "decision_id": 1,
            "contact_name": CONTACT,
            "company": COMPANY,
            "preview_hash": None,
            "serial": SERIAL,
            "operation_id": OPERATION,
            "confirmed_not_sent": True,
            "job": "合成职位",
        }
        values.update(overrides)
        return InboxReconcileReplyInput(**values)

    def _actions(self, serial: str = SERIAL):
        """只提供前置 serial 核对所需的设备替身，不派发任何设备动作。"""

        return SimpleNamespace(device=SimpleNamespace(serial=serial))

    def _insert_reply_decision(self, ctx, *, action_result, state,
                               extra=None, decision_type="hr_followup_reply",
                               workflow_id=records.HR_WORKFLOW_ID,
                               subject_type="message", subject_key=MESSAGE,
                               payload_text=None):
        """插入一条指定状态的人工回复决定并返回主键。"""

        payload = {
            "version": 1,
            "message_key": MESSAGE,
            "conversation_key": CONVERSATION,
            "state": state,
        }
        payload.update(extra or {})
        with transaction(ctx.connection):
            return insert_model(ctx.connection, WorkflowDecisionRecord(
                operation_id=ctx.operation_id, workflow_id=workflow_id,
                decision_type=decision_type, subject_type=subject_type,
                subject_key=subject_key,
                decision_value=(
                    payload_text if payload_text is not None
                    else json.dumps(payload, sort_keys=True)
                ),
                authorized=True, authorization_source="user_explicit",
                authorization_note="synthetic", action_taken=state in {"sent", "unknown"},
                action_result=action_result, created_at=OBSERVED_AT, updated_at=OBSERVED_AT,
            ))

    def _not_sent_verification(self, **overrides):
        """构造通过只读核对且未发现未记录出站的确认证据。"""

        value = {
            "status": "verified",
            "reason_code": None,
            "observed_at": OBSERVED_AT,
            "evidence_ref": "synthetic-evidence",
            "scan_complete": True,
            "budget_exhausted": False,
            "unmatched_outbound_message_keys": [],
        }
        value.update(overrides)
        return value

    def _sent_verification(self, outbound_message_key="synthetic-out", **overrides):
        """构造唯一匹配未记录文本出站的确认已发送证据。"""

        value = {
            "status": "verified",
            "reason_code": "outbound_unique_match",
            "observed_at": OBSERVED_AT,
            "evidence_ref": "synthetic-evidence",
            "scan_complete": True,
            "budget_exhausted": False,
            "target_inbound_visible": True,
            "outbound_message_key": outbound_message_key,
        }
        value.update(overrides)
        return value

    def _verified_result(self, *, status="verified", reason_code=None,
                         unmatched=(), evidence_ref="synthetic-evidence",
                         input_draft_sha256=None):
        """构造只读核对结果替身。"""

        return InboxVerifyResult(
            status=status, reason_code=reason_code,
            conversation_key=CONVERSATION, target_message_key=MESSAGE,
            latest_inbound_message_key=MESSAGE, unmatched_outbound_message_keys=list(unmatched),
            unmatched_outbound_texts=[], read_scope="current_viewport",
            scan_complete=True, budget_exhausted=False, filter_restore="not_needed",
            evidence_ref=evidence_ref, input_draft_sha256=input_draft_sha256,
        )

    def test_reply_and_reconcile_input_validation_codes(self) -> None:
        """输入校验拒绝分支覆盖各稳定 ValueError 码，合法输入允许默认值。"""

        reply_cases = (
            ("item_id_blank", {"item_id": "  "}, "inbox_reply_input_invalid"),
            ("conversation_key_blank", {"conversation_key": ""}, "inbox_reply_input_invalid"),
            ("message_key_blank", {"message_key": ""}, "inbox_reply_input_invalid"),
            ("contact_blank", {"contact_name": ""}, "inbox_reply_input_invalid"),
            ("serial_blank", {"serial": " "}, "inbox_reply_input_invalid"),
            ("operation_blank", {"operation_id": ""}, "inbox_reply_input_invalid"),
            ("text_blank", {"text": "   "}, "inbox_reply_text_invalid"),
            ("text_non_str", {"text": 123}, "inbox_reply_text_invalid"),
            ("company_non_str", {"company": 123}, "inbox_reply_company_invalid"),
            ("preview_non_str", {"preview_hash": 123}, "inbox_reply_preview_hash_invalid"),
            ("job_non_str", {"job": 123}, "inbox_reply_job_invalid"),
            ("confirmed_replace_draft_int", {"confirmed_replace_draft": 1},
             "inbox_reply_confirmed_replace_draft_invalid"),
            ("confirmed_replace_draft_str", {"confirmed_replace_draft": "true"},
             "inbox_reply_confirmed_replace_draft_invalid"),
            ("followup_ids_not_tuple", {"followup_ids": [1]},
             "inbox_reply_followup_ids_invalid"),
            ("followup_ids_bool", {"followup_ids": (True,)},
             "inbox_reply_followup_ids_invalid"),
            ("followup_ids_zero", {"followup_ids": (0,)},
             "inbox_reply_followup_ids_invalid"),
            ("followup_ids_duplicate", {"followup_ids": (1, 1)},
             "inbox_reply_followup_ids_invalid"),
        )
        for name, overrides, code in reply_cases:
            with self.subTest(case=name):
                with self.assertRaises(ValueError) as caught:
                    self._reply_request(**overrides)
                self.assertEqual(str(caught.exception), code)
        self.assertFalse(self._reply_request().confirmed_replace_draft)

        reconcile_cases = (
            ("item_id_blank", {"item_id": ""}, "inbox_reconcile_reply_input_invalid"),
            ("conversation_key_blank", {"conversation_key": ""},
             "inbox_reconcile_reply_input_invalid"),
            ("contact_blank", {"contact_name": ""}, "inbox_reconcile_reply_input_invalid"),
            ("serial_blank", {"serial": ""}, "inbox_reconcile_reply_input_invalid"),
            ("operation_blank", {"operation_id": ""}, "inbox_reconcile_reply_input_invalid"),
            ("decision_id_bool", {"decision_id": True},
             "inbox_reconcile_reply_decision_id_invalid"),
            ("decision_id_zero", {"decision_id": 0},
             "inbox_reconcile_reply_decision_id_invalid"),
            ("decision_id_negative", {"decision_id": -1},
             "inbox_reconcile_reply_decision_id_invalid"),
            ("decision_id_str", {"decision_id": "1"},
             "inbox_reconcile_reply_decision_id_invalid"),
            ("company_non_str", {"company": 1}, "inbox_reconcile_reply_company_invalid"),
            ("preview_non_str", {"preview_hash": 1},
             "inbox_reconcile_reply_preview_hash_invalid"),
            ("job_non_str", {"job": 1}, "inbox_reconcile_reply_job_invalid"),
            ("confirmation_false", {"confirmed_not_sent": False},
             "inbox_reconcile_reply_confirmation_required"),
            ("confirmation_int", {"confirmed_not_sent": 1},
             "inbox_reconcile_reply_confirmation_required"),
            ("confirmation_str", {"confirmed_not_sent": "true"},
             "inbox_reconcile_reply_confirmation_required"),
            ("confirmation_conflict", {
                "confirmed_not_sent": True, "confirmed_sent": True,
            }, "inbox_reconcile_reply_confirmation_conflict"),
            ("sent_confirmation_int", {
                "confirmed_not_sent": False, "confirmed_sent": 1,
            }, "inbox_reconcile_reply_confirmation_required"),
        )
        for name, overrides, code in reconcile_cases:
            with self.subTest(case=f"reconcile-{name}"):
                with self.assertRaises(ValueError) as caught:
                    self._reconcile_request(**overrides)
                self.assertEqual(str(caught.exception), code)
        self.assertTrue(self._reconcile_request(
            confirmed_not_sent=False, confirmed_sent=True,
        ).confirmed_sent)

    def test_run_entry_guard_errors_and_pre_device_branches(self) -> None:
        """入口参数校验拒绝，以及发设备前的 item 变化与未决发送分支。"""

        ctx = self._seed_inbox()
        base_request = self._reply_request()
        cases = (
            ("request_type", {"request": SimpleNamespace()},
             "inbox_reply_input_invalid"),
            ("context_type", {"ctx": object()}, "inbox_reply_context_invalid"),
            ("context_operation", {"ctx": RunContext(
                connection=ctx.connection, operation_id="op-other", max_seconds=90)},
             "inbox_reply_context_invalid"),
            ("serial_mismatch", {"actions": self._actions("other-serial")},
             "inbox_reply_serial_mismatch"),
            ("keyboard_blank", {"keyboard_package": "  "},
             "inbox_reply_keyboard_package_invalid"),
            ("timeout_zero", {"timeout_s": 0}, "inbox_reply_timeout_invalid"),
            ("timeout_negative", {"timeout_s": -1}, "inbox_reply_timeout_invalid"),
            ("timeout_bool", {"timeout_s": True}, "inbox_reply_timeout_invalid"),
            ("timeout_str", {"timeout_s": "90"}, "inbox_reply_timeout_invalid"),
        )
        for name, overrides, code in cases:
            with self.subTest(case=name):
                kwargs = {
                    "request": base_request, "ctx": ctx, "actions": self._actions(),
                    "keyboard_package": "synthetic.ime", "timeout_s": 90,
                }
                kwargs.update(overrides)
                with self.assertRaises(ValueError) as caught:
                    run_inbox_reply(**kwargs)
                self.assertEqual(str(caught.exception), code)

        changed_cases = (
            ("missing_item", {"item_id": "boss:contact:missing"}),
            ("conversation_changed", {"conversation_key": "boss:contact:other"}),
            ("contact_changed", {"contact_name": "另一联系人"}),
            ("company_changed", {"company": "另一公司"}),
        )
        for name, overrides in changed_cases:
            with self.subTest(case=name):
                result = run_inbox_reply(
                    self._reply_request(**overrides), ctx=ctx,
                    actions=self._actions(), keyboard_package="synthetic.ime",
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason_code, "inbox_item_changed")

        for state in ("pending", "unknown"):
            with self.subTest(case=f"unresolved-{state}"):
                state_ctx = self._seed_inbox()
                decision_id, created = records.reserve_hr_followup_reply(state_ctx, MESSAGE)
                self.assertTrue(created)
                if state == "unknown":
                    self.assertTrue(records.record_hr_followup_reply_result(
                        state_ctx, decision_id, "unknown",
                    ))
                result = run_inbox_reply(
                    self._reply_request(operation_id=OPERATION), ctx=state_ctx,
                    actions=self._actions(), keyboard_package="synthetic.ime",
                )
                self.assertEqual(result.status, "blocked")
                self.assertEqual(result.reason_code, "hr_followup_reply_unresolved")

    def test_reconcile_entry_guard_and_decision_state_branches(self) -> None:
        """确认收敛入口参数校验，以及设备前 item/决定身份/状态边界结果。"""

        ctx = self._seed_inbox()
        base_request = self._reconcile_request(decision_id=1)
        cases = (
            ("request_type", {"request": SimpleNamespace()},
             "inbox_reconcile_reply_input_invalid"),
            ("context_type", {"ctx": object()}, "inbox_reconcile_reply_context_invalid"),
            ("context_operation", {"ctx": RunContext(
                connection=ctx.connection, operation_id="op-other", max_seconds=90)},
             "inbox_reconcile_reply_context_invalid"),
            ("serial_mismatch", {"actions": self._actions("other-serial")},
             "inbox_reconcile_reply_serial_mismatch"),
            ("timeout_zero", {"timeout_s": 0}, "inbox_reconcile_reply_timeout_invalid"),
            ("timeout_bool", {"timeout_s": True}, "inbox_reconcile_reply_timeout_invalid"),
        )
        for name, overrides, code in cases:
            with self.subTest(case=name):
                kwargs = {
                    "request": base_request, "ctx": ctx,
                    "actions": self._actions(), "timeout_s": 90,
                }
                kwargs.update(overrides)
                with self.assertRaises(ValueError) as caught:
                    run_inbox_reconcile_reply(**kwargs)
                self.assertEqual(str(caught.exception), code)

        changed = run_inbox_reconcile_reply(
            self._reconcile_request(decision_id=1, item_id="boss:contact:missing"),
            ctx=ctx, actions=self._actions(),
        )
        self.assertEqual(changed.status, "not_performed")
        self.assertEqual(changed.reason_code, "inbox_item_changed")

        unavailable_cases = (
            ("missing_decision", {"extra": None}),
            ("wrong_decision_type", {
                "decision_type": "hr_reply", "action_result": "unknown", "state": "unknown",
            }),
            ("wrong_workflow", {
                "workflow_id": "boss_new_jobs", "action_result": "unknown", "state": "unknown",
            }),
            ("wrong_subject_type", {
                "subject_type": "conversation", "action_result": "unknown", "state": "unknown",
            }),
            ("bad_json", {
                "action_result": "unknown", "state": "unknown", "payload_text": "not-json",
            }),
            ("non_dict_json", {
                "action_result": "unknown", "state": "unknown", "payload_text": "[]",
            }),
        )
        for name, spec in unavailable_cases:
            with self.subTest(case=name):
                case_ctx = self._seed_inbox()
                if name == "missing_decision":
                    decision_id = 1
                else:
                    decision_id = self._insert_reply_decision(
                        case_ctx,
                        action_result=spec.get("action_result", "unknown"),
                        state=spec.get("state", "unknown"),
                        decision_type=spec.get("decision_type", "hr_followup_reply"),
                        workflow_id=spec.get("workflow_id", records.HR_WORKFLOW_ID),
                        subject_type=spec.get("subject_type", "message"),
                        payload_text=spec.get("payload_text"),
                    )
                result = run_inbox_reconcile_reply(
                    self._reconcile_request(decision_id=decision_id),
                    ctx=case_ctx, actions=self._actions(),
                )
                self.assertEqual(result.status, "blocked")
                self.assertEqual(result.reason_code, "hr_followup_reply_decision_unavailable")

        mismatch_cases = (
            ("payload_conversation", {
                "extra": {"conversation_key": "boss:contact:other"}}),
            ("payload_message", {"extra": {"message_key": "other-message"}}),
            ("subject_message_missing", {"subject_key": "missing-message"}),
        )
        for name, spec in mismatch_cases:
            with self.subTest(case=name):
                case_ctx = self._seed_inbox()
                decision_id = self._insert_reply_decision(
                    case_ctx, action_result="unknown", state="unknown",
                    extra=spec.get("extra"), subject_key=spec.get("subject_key", MESSAGE),
                )
                result = run_inbox_reconcile_reply(
                    self._reconcile_request(decision_id=decision_id),
                    ctx=case_ctx, actions=self._actions(),
                )
                self.assertEqual(result.status, "blocked")
                self.assertEqual(result.reason_code, "hr_followup_reply_target_mismatch")

        state_cases = (
            ("reserved_pending", "pending", "reserved", None, "blocked",
             "hr_followup_reply_not_unknown", None),
            ("sent_performed", "performed", "sent", None, "blocked",
             "hr_followup_reply_not_unknown", None),
            ("not_performed_unconfirmed", "not_performed", "not_performed", None,
             "blocked", "hr_followup_reply_not_unknown", None),
            ("confirmed_idempotent", "not_performed", "not_performed",
             "confirmed_not_sent", "confirmed_not_sent", None, False),
        )
        for name, action_result, state, resolution, status, reason, changed in state_cases:
            with self.subTest(case=name):
                case_ctx = self._seed_inbox()
                extra = {"resolution": resolution} if resolution else None
                decision_id = self._insert_reply_decision(
                    case_ctx, action_result=action_result, state=state, extra=extra,
                )
                result = run_inbox_reconcile_reply(
                    self._reconcile_request(decision_id=decision_id),
                    ctx=case_ctx, actions=self._actions(),
                )
                self.assertEqual(result.status, status)
                self.assertEqual(result.reason_code, reason)
                if changed is not None:
                    self.assertFalse(result.changed)

    def test_reconcile_verified_outcome_table(self) -> None:
        """只读核对结果决定确认收敛允许/拒绝结果且不改变非 verified 记录。"""

        cases = (
            ("verified_allow", {}, "confirmed_not_sent", None),
            ("outbound_present", {"unmatched": ("outbound-key",)},
             "blocked", "outbound_evidence_present"),
            ("evidence_missing", {"evidence_ref": None},
             "not_performed", "verification_evidence_unavailable"),
            ("unverified_status", {"status": "unverified", "reason_code": "latest_tail_not_visible"},
             "not_performed", "latest_tail_not_visible"),
            ("blocked_status", {"status": "blocked", "reason_code": "identity_mismatch"},
             "blocked", "identity_mismatch"),
        )
        for name, verify_kwargs, status, reason in cases:
            with self.subTest(case=name):
                ctx = self._seed_inbox()
                decision_id = self._insert_reply_decision(
                    ctx, action_result="unknown", state="unknown",
                )
                verified = self._verified_result(**verify_kwargs)
                with patch("workflows.boss.inbox_reply.run_inbox_verify", return_value=verified):
                    result = run_inbox_reconcile_reply(
                        self._reconcile_request(decision_id=decision_id),
                        ctx=ctx, actions=self._actions(),
                    )
                self.assertEqual(result.status, status)
                self.assertEqual(result.reason_code, reason)
                row = ctx.connection.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()
                payload = json.loads(row["decision_value"])
                if status == "confirmed_not_sent":
                    self.assertTrue(result.changed)
                    self.assertEqual(row["action_result"], "not_performed")
                    self.assertEqual(payload["state"], "not_performed")
                    self.assertEqual(payload["resolution"], "confirmed_not_sent")
                else:
                    self.assertFalse(result.changed)
                    self.assertEqual(row["action_result"], "unknown")
                    self.assertEqual(payload["state"], "unknown")

        with self.subTest(case="residual_draft_hash_and_idempotent"):
            ctx = self._seed_inbox()
            decision_id = self._insert_reply_decision(
                ctx, action_result="unknown", state="unknown",
            )
            residual = sha256("手机残留草稿".encode("utf-8")).hexdigest()
            verified = self._verified_result(input_draft_sha256=residual)
            with patch("workflows.boss.inbox_reply.run_inbox_verify", return_value=verified):
                first = run_inbox_reconcile_reply(
                    self._reconcile_request(decision_id=decision_id),
                    ctx=ctx, actions=self._actions(),
                )
                second = run_inbox_reconcile_reply(
                    self._reconcile_request(decision_id=decision_id),
                    ctx=ctx, actions=self._actions(),
                )
            self.assertTrue(first.changed)
            self.assertEqual(first.status, "confirmed_not_sent")
            self.assertFalse(second.changed)
            self.assertEqual(second.status, "confirmed_not_sent")
            payload = json.loads(ctx.connection.execute(
                "SELECT decision_value FROM workflow_decisions WHERE id = ?", (decision_id,),
            ).fetchone()["decision_value"])
            self.assertEqual(payload["residual_draft_sha256"], residual)
            self.assertNotIn("手机残留草稿", json.dumps(payload, ensure_ascii=False))

    def test_draft_hash_observation_and_known_auto_draft_boundaries(self) -> None:
        """草稿检测只返回非空唯一输入 SHA-256；可替换草稿来源与移除边界。"""

        draft_xml = (
            '<hierarchy><node class="android.widget.EditText" '
            'resource-id="com.example/editText_with_scrollbar" text=" 合成草稿 " /></hierarchy>'
        )
        placeholder_xml = (
            '<hierarchy><node class="android.widget.EditText" '
            'resource-id="com.example/editText_with_scrollbar" text="回复消息" /></hierarchy>'
        )
        ambiguous_placeholder_xml = (
            '<hierarchy><node class="android.widget.EditText" '
            'resource-id="com.example/editText_with_scrollbar" text="请输入更多内容" /></hierarchy>'
        )
        hidden_xml = (
            '<hierarchy><node class="android.widget.EditText" visible-to-user="false" '
            'resource-id="com.example/editText_with_scrollbar" text="合成草稿" /></hierarchy>'
        )
        double_xml = (
            '<hierarchy>'
            '<node class="android.widget.EditText" resource-id="com.example/editText_with_scrollbar" text="草稿一" />'
            '<node class="android.widget.EditText" resource-id="com.example/editText_with_scrollbar" text="草稿二" />'
            '</hierarchy>'
        )
        cases = (
            ("non_empty_single_field", draft_xml, sha256(" 合成草稿 ".encode("utf-8")).hexdigest()),
            ("empty_text", '<hierarchy><node class="android.widget.EditText" text="" /></hierarchy>', None),
            ("placeholder", placeholder_xml, None),
            ("ambiguous_placeholder", ambiguous_placeholder_xml, None),
            ("hidden_field", hidden_xml, None),
            ("two_fields", double_xml, None),
            ("malformed", "<hierarchy>", None),
            ("none_input", None, None),
        )
        for name, xml, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(chat_input_draft_sha256(xml), expected)

        with self.subTest(case="known_auto_draft_sources"):
            ctx = self._seed_inbox()
            now = OBSERVED_AT
            failed = sha256("失败固定招呼".encode("utf-8")).hexdigest()
            succeeded = sha256("已发送招呼".encode("utf-8")).hexdigest()
            other = sha256("其他会话草稿".encode("utf-8")).hexdigest()
            reply_hash = sha256("人工回复原文".encode("utf-8")).hexdigest()
            replace_hash = sha256("确认替换的草稿".encode("utf-8")).hexdigest()
            residual = sha256("确认时残留草稿".encode("utf-8")).hexdigest()
            with transaction(ctx.connection):
                for subject_key, digest, result, taken, conversation in (
                    ("job-failed", failed, "failed", False, CONVERSATION),
                    ("job-succeeded", succeeded, "failed", True, CONVERSATION),
                    ("job-other", other, "failed", False, "boss:contact:other"),
                    ("job-unknown", sha256("未知".encode()).hexdigest(), "unknown", False,
                     CONVERSATION),
                    ("job-bad-hash", "bad", "failed", False, CONVERSATION),
                ):
                    payload = {"sha256": digest, "characters": 5, "conversation_key": conversation}
                    insert_model(ctx.connection, WorkflowDecisionRecord(
                        operation_id=ctx.operation_id, workflow_id="boss_new_jobs",
                        decision_type="send_text", subject_type="job", subject_key=subject_key,
                        decision_value=json.dumps(payload, sort_keys=True),
                        authorized=True, authorization_source="policy_default",
                        action_taken=taken, action_result=result,
                        created_at=now, updated_at=now,
                    ))
            self.assertEqual(
                records.known_auto_draft_hashes(ctx.connection, CONVERSATION),
                (failed,),
            )
            self.assertEqual(
                records.known_auto_draft_hashes(ctx.connection, ""),
                (),
            )
            decision_id, created = records.reserve_hr_followup_reply(
                ctx, MESSAGE, reply_sha256=reply_hash,
                confirmed_replace_draft_sha256=replace_hash,
            )
            self.assertTrue(created)
            self.assertTrue(records.record_hr_followup_reply_result(
                ctx, decision_id, "unknown",
            ))
            # unknown 未确认前不授权替换草稿。
            self.assertEqual(
                records.known_auto_draft_hashes(ctx.connection, CONVERSATION),
                (failed,),
            )
            self.assertTrue(records.confirm_hr_followup_reply_not_sent(
                ctx, decision_id, conversation_key=CONVERSATION,
                verification=self._not_sent_verification(), confirmed_not_sent=True,
                residual_draft_sha256=residual,
            ))
            self.assertEqual(
                records.known_auto_draft_hashes(ctx.connection, CONVERSATION),
                tuple(sorted((failed, reply_hash, residual))),
            )
            # 显式确认替换的哈希仅作审计证据，不单独作为后续可替换草稿来源。
            self.assertNotIn(
                replace_hash,
                records.known_auto_draft_hashes(ctx.connection, CONVERSATION),
            )
            # 后续 performed 回复会排除更早的确认未发出草稿。
            second = RunContext(connection=ctx.connection, operation_id="op-contract-inbox-2",
                                max_seconds=90)
            with transaction(ctx.connection):
                insert_model(ctx.connection, OperationRecord(
                    operation_id=second.operation_id, platform="boss",
                    workflow_id=records.HR_WORKFLOW_ID, started_at=now,
                ))
            sent_decision, created = records.reserve_hr_followup_reply(second, MESSAGE)
            self.assertTrue(created)
            evidence = records.VerifiedOutbound(
                message_key="boss:unread:contract-outbound", conversation_key=CONVERSATION,
                platform="boss", direction="outbound", message_type="text",
                content="后续已发送回复", observed_at="2026-12-20T10:10:00+08:00",
                classification="new_outbound_verified",
            )
            self.assertTrue(records.record_hr_followup_reply_result(
                second, sent_decision, "sent", evidence=evidence,
            ))
            self.assertEqual(
                records.known_auto_draft_hashes(ctx.connection, CONVERSATION),
                (failed,),
            )

    def test_reply_record_reservation_result_and_confirmation_error_codes(self) -> None:
        """人工回复记录层覆盖预留、unknown 不降级、确认证据与草稿哈希审计边界。"""

        ctx = self._seed_inbox()
        digest = sha256("合成回复".encode("utf-8")).hexdigest()
        reserve_cases = (
            ("blank_message", {"message_key": "  "}, "hr_followup_reply_message_invalid"),
            ("bad_reply_hash", {"reply_sha256": "bad"}, "hr_followup_reply_message_invalid"),
            ("bad_draft_hash", {"confirmed_replace_draft_sha256": "bad"},
             "hr_followup_reply_message_invalid"),
            ("bad_followup_id", {"followup_id": 0}, "hr_followup_id_invalid"),
            ("bool_followup_id", {"followup_id": True}, "hr_followup_id_invalid"),
            ("missing_message", {"message_key": "missing-message"},
             "hr_followup_reply_message_invalid"),
            ("missing_followup", {"followup_id": 999}, "hr_followup_not_found"),
        )
        for name, overrides, reason in reserve_cases:
            with self.subTest(case=f"reserve-{name}"):
                case_ctx = self._seed_inbox()
                kwargs = {"message_key": MESSAGE}
                kwargs.update(overrides)
                with self.assertRaises(records.RecordError) as caught:
                    records.reserve_hr_followup_reply(case_ctx, **kwargs)
                self.assertEqual(caught.exception.reason, reason)

        with self.subTest(case="reserve_payload_hashes_and_pending_reuse"):
            decision_id, created = records.reserve_hr_followup_reply(
                ctx, MESSAGE, followup_id=None, reply_sha256=digest,
                confirmed_replace_draft_sha256=digest,
            )
            self.assertTrue(created)
            self.assertEqual(
                records.reserve_hr_followup_reply(
                    ctx, MESSAGE, followup_id=None, reply_sha256=digest,
                ),
                (decision_id, False),
            )
            payload = json.loads(ctx.connection.execute(
                "SELECT decision_value FROM workflow_decisions WHERE id = ?", (decision_id,),
            ).fetchone()["decision_value"])
            self.assertEqual(payload["state"], "reserved")
            self.assertEqual(payload["reply_sha256"], digest)
            self.assertEqual(payload["confirmed_replace_draft_sha256"], digest)

        with self.subTest(case="result_contract"):
            decision_id, _ = records.reserve_hr_followup_reply(ctx, MESSAGE)
            result_cases = (
                ("bad_decision", {"decision_id": 0}, "hr_followup_id_invalid"),
                ("bool_decision", {"decision_id": True}, "hr_followup_id_invalid"),
                ("bad_result", {"result": "bogus"}, "hr_followup_reply_result_invalid"),
            )
            for name, overrides, reason in result_cases:
                with self.subTest(case=f"result-{name}"):
                    kwargs = {"decision_id": decision_id, "result": "unknown"}
                    kwargs.update(overrides)
                    with self.assertRaises(records.RecordError) as caught:
                        records.record_hr_followup_reply_result(ctx, **kwargs)
                    self.assertEqual(caught.exception.reason, reason)
            with self.assertRaises(records.RecordError) as caught:
                records.record_hr_followup_reply_result(ctx, decision_id, "sent")
            self.assertEqual(caught.exception.reason, "hr_followup_reply_evidence_required")
            bad_evidence = records.VerifiedOutbound(
                message_key="boss:unread:bad", conversation_key="boss:contact:other",
                platform="boss", direction="outbound", message_type="text",
                content="合成回复", observed_at="2026-12-20T10:05:00+08:00",
                classification="new_outbound_verified",
            )
            with self.assertRaises(records.RecordError) as caught:
                records.record_hr_followup_reply_result(
                    ctx, decision_id, "unknown", evidence=bad_evidence,
                )
            self.assertEqual(caught.exception.reason, "hr_followup_reply_evidence_mismatch")
            self.assertTrue(records.record_hr_followup_reply_result(ctx, decision_id, "unknown"))
            with self.assertRaises(records.RecordError) as caught:
                records.record_hr_followup_reply_result(ctx, decision_id, "not_performed")
            self.assertEqual(caught.exception.reason, "hr_followup_reply_update_conflict")
            good_evidence = records.VerifiedOutbound(
                message_key="boss:unread:contract-outbound", conversation_key=CONVERSATION,
                platform="boss", direction="outbound", message_type="text",
                content="合成回复", observed_at="2026-12-20T10:06:00+08:00",
                classification="new_outbound_verified",
            )
            self.assertTrue(records.record_hr_followup_reply_result(
                ctx, decision_id, "sent", evidence=good_evidence,
            ))
            self.assertFalse(records.record_hr_followup_reply_result(
                ctx, decision_id, "sent", evidence=good_evidence,
            ))

        with self.subTest(case="confirm_not_sent_contract"):
            confirm_ctx = self._seed_inbox()
            unknown_id = self._insert_reply_decision(
                confirm_ctx, action_result="unknown", state="unknown",
            )
            bad_cases = (
                ("not_confirmed", {"confirmed_not_sent": False},
                 "hr_followup_reply_confirmation_required"),
                ("bad_decision", {"decision_id": 0}, "hr_followup_id_invalid"),
                ("bad_residual_hash", {"residual_draft_sha256": "bad"},
                 "hr_followup_reply_confirmation_evidence_invalid"),
                ("bad_verification_shape", {"verification": {}},
                 "hr_followup_reply_confirmation_evidence_invalid"),
                ("outbound_present",
                 {"verification": self._not_sent_verification(unmatched_outbound_message_keys=["k"])},
                 "hr_followup_reply_confirmation_evidence_invalid"),
                ("budget_exhausted",
                 {"verification": self._not_sent_verification(budget_exhausted=True)},
                 "hr_followup_reply_confirmation_evidence_invalid"),
                ("bad_observed_at",
                 {"verification": self._not_sent_verification(observed_at="bad")},
                 "hr_followup_reply_confirmation_evidence_invalid"),
                ("absolute_ref",
                 {"verification": self._not_sent_verification(evidence_ref="/tmp/x")},
                 "hr_followup_reply_confirmation_evidence_invalid"),
                ("target_mismatch", {"conversation_key": "boss:contact:other"},
                 "hr_followup_reply_target_mismatch"),
            )
            for name, overrides, reason in bad_cases:
                with self.subTest(case=f"confirm-{name}"):
                    kwargs = {
                        "decision_id": unknown_id, "conversation_key": CONVERSATION,
                        "verification": self._not_sent_verification(),
                        "confirmed_not_sent": True,
                    }
                    kwargs.update(overrides)
                    with self.assertRaises(records.RecordError) as caught:
                        records.confirm_hr_followup_reply_not_sent(confirm_ctx, **kwargs)
                    self.assertEqual(caught.exception.reason, reason)
            self.assertTrue(records.confirm_hr_followup_reply_not_sent(
                confirm_ctx, unknown_id, conversation_key=CONVERSATION,
                verification=self._not_sent_verification(), confirmed_not_sent=True,
            ))
            self.assertFalse(records.confirm_hr_followup_reply_not_sent(
                confirm_ctx, unknown_id, conversation_key=CONVERSATION,
                verification=self._not_sent_verification(), confirmed_not_sent=True,
            ))
            row = confirm_ctx.connection.execute(
                "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                (unknown_id,),
            ).fetchone()
            self.assertEqual(row["action_result"], "not_performed")
            payload = json.loads(row["decision_value"])
            self.assertEqual(payload["state"], "not_performed")
            self.assertEqual(payload["resolution"], "confirmed_not_sent")
            self.assertEqual(payload["not_sent_verification"]["status"], "verified")
            created_id, created = records.reserve_hr_followup_reply(confirm_ctx, MESSAGE)
            self.assertTrue(created)
            self.assertNotEqual(created_id, unknown_id)

        with self.subTest(case="confirm_non_unknown_rejected"):
            for action_result, state in (
                ("pending", "reserved"), ("performed", "sent"),
            ):
                case_ctx = self._seed_inbox()
                decision_id = self._insert_reply_decision(
                    case_ctx, action_result=action_result, state=state,
                )
                with self.assertRaises(records.RecordError) as caught:
                    records.confirm_hr_followup_reply_not_sent(
                        case_ctx, decision_id, conversation_key=CONVERSATION,
                        verification=self._not_sent_verification(), confirmed_not_sent=True,
                    )
                self.assertEqual(caught.exception.reason, "hr_followup_reply_not_unknown")

    def test_confirm_sent_record_contract_cross_operation_and_error_codes(self) -> None:
        """显式确认已送达须原文哈希匹配唯一出站，经单事务跨 operation 收敛并结清待办。"""

        reply_text = "合成回复\n第二行 "
        digest = sha256(reply_text.encode("utf-8")).hexdigest()
        ctx = self._seed_inbox()
        followup_id, created = records.save_hr_followup(ctx, MESSAGE, {
            "message_key": MESSAGE, "original_question": "合成问题",
            "evidence": [{"message_key": MESSAGE}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": reply_text,
        })
        self.assertTrue(created)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, MESSAGE, followup_id, reply_sha256=digest,
        )
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "unknown",
        ))
        reconcile = RunContext(
            connection=ctx.connection, operation_id="op-contract-inbox-reconcile",
            max_seconds=90,
        )
        with transaction(ctx.connection):
            insert_model(ctx.connection, OperationRecord(
                operation_id=reconcile.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at=OBSERVED_AT,
            ))
        key = "boss:unread:synthetic-sent-out"
        evidence = records.VerifiedOutbound(
            message_key=key, conversation_key=CONVERSATION, platform="boss",
            direction="outbound", message_type="text", content=reply_text,
            observed_at="2026-12-20T10:05:00+08:00",
            classification="new_outbound_verified",
        )
        bad_cases = (
            ("not_confirmed", {"confirmed_sent": False},
             "hr_followup_reply_confirmation_required"),
            ("bad_decision", {"decision_id": 0}, "hr_followup_id_invalid"),
            ("missing_evidence", {"evidence": None},
             "hr_followup_reply_evidence_required"),
            ("wrong_evidence_type", {"evidence": "not-outbound"},
             "hr_followup_reply_evidence_mismatch"),
            ("bad_verification_shape", {"verification": {}},
             "hr_followup_reply_confirmation_evidence_invalid"),
            ("wrong_verification_reason", {
                "verification": self._sent_verification(
                    reason_code="outbound_matches_zero",
                ),
            }, "hr_followup_reply_confirmation_evidence_invalid"),
            ("target_not_visible", {
                "verification": self._sent_verification(target_inbound_visible=False),
            }, "hr_followup_reply_confirmation_evidence_invalid"),
            ("budget_exhausted", {
                "verification": self._sent_verification(budget_exhausted=True),
            }, "hr_followup_reply_confirmation_evidence_invalid"),
            ("verification_key_mismatch", {
                "verification": self._sent_verification("other-out"),
            }, "hr_followup_reply_confirmation_evidence_invalid"),
            ("target_mismatch", {"conversation_key": "boss:contact:other"},
             "hr_followup_reply_target_mismatch"),
            ("hash_mismatch", {"content": "合成的另一条回复"},
             "hr_followup_reply_evidence_mismatch"),
        )
        for name, overrides, reason in bad_cases:
            with self.subTest(case=name):
                kwargs = {
                    "decision_id": decision_id,
                    "conversation_key": CONVERSATION,
                    "evidence": evidence,
                    "verification": self._sent_verification(key),
                    "confirmed_sent": True,
                }
                kwargs.update(overrides)
                case_evidence = kwargs["evidence"]
                if "content" in overrides:
                    kwargs.pop("content")
                    kwargs["evidence"] = records.VerifiedOutbound(
                        message_key=case_evidence.message_key,
                        conversation_key=case_evidence.conversation_key,
                        platform=case_evidence.platform,
                        direction=case_evidence.direction,
                        message_type=case_evidence.message_type,
                        content=overrides["content"],
                        observed_at=case_evidence.observed_at,
                        classification=case_evidence.classification,
                    )
                with self.assertRaises(records.RecordError) as caught:
                    records.confirm_hr_followup_reply_sent(reconcile, **kwargs)
                self.assertEqual(caught.exception.reason, reason)
        self.assertEqual(ctx.connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?", (decision_id,),
        ).fetchone()["action_result"], "unknown")
        self.assertEqual(ctx.connection.execute(
            """SELECT COUNT(*) FROM hr_messages
               WHERE conversation_key = ? AND direction = 'outbound'""",
            (CONVERSATION,),
        ).fetchone()[0], 0)

        self.assertTrue(records.confirm_hr_followup_reply_sent(
            reconcile, decision_id, conversation_key=CONVERSATION,
            evidence=evidence, verification=self._sent_verification(key),
            confirmed_sent=True,
        ))
        self.assertFalse(records.confirm_hr_followup_reply_sent(
            reconcile, decision_id, conversation_key=CONVERSATION,
            evidence=evidence, verification=self._sent_verification(key),
            confirmed_sent=True,
        ))
        row = ctx.connection.execute(
            """SELECT action_result, action_taken, decision_value
                 FROM workflow_decisions WHERE id = ?""",
            (decision_id,),
        ).fetchone()
        self.assertEqual((row["action_result"], row["action_taken"]), ("performed", 1))
        payload = json.loads(row["decision_value"])
        self.assertEqual(payload["state"], "sent")
        self.assertEqual(payload["resolution"], "confirmed_sent")
        self.assertEqual(payload["outbound_message_key"], key)
        self.assertEqual(payload["sent_verification"]["reason_code"], "outbound_unique_match")
        self.assertEqual(payload["transitions"][-1]["from"], "unknown")
        self.assertEqual(payload["transitions"][-1]["to"], "sent")
        self.assertEqual(payload["transitions"][-1]["reason"], "user_confirmed_sent")
        self.assertTrue(payload["transitions"][-1]["confirmed_sent"])
        outbound = ctx.connection.execute(
            """SELECT content, classification FROM hr_messages
               WHERE conversation_key = ? AND direction = 'outbound'""",
            (CONVERSATION,),
        ).fetchall()
        self.assertEqual(
            [(item["content"], item["classification"]) for item in outbound],
            [(reply_text, "new_outbound_verified")],
        )
        self.assertEqual(ctx.connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?", (followup_id,),
        ).fetchone()["action_result"], "answered")

        for action_result, state in (("pending", "reserved"), ("not_performed", "not_performed")):
            with self.subTest(case=f"non_unknown_{action_result}"):
                case_ctx = self._seed_inbox()
                case_id = self._insert_reply_decision(
                    case_ctx, action_result=action_result, state=state,
                    extra={"reply_sha256": digest, "followup_id": None},
                )
                with self.assertRaises(records.RecordError) as caught:
                    records.confirm_hr_followup_reply_sent(
                        case_ctx, case_id, conversation_key=CONVERSATION,
                        evidence=evidence, verification=self._sent_verification(key),
                        confirmed_sent=True,
                    )
                self.assertEqual(caught.exception.reason, "hr_followup_reply_not_unknown")

        with self.subTest(case="reply_sha256_unavailable"):
            case_ctx = self._seed_inbox()
            case_id = self._insert_reply_decision(
                case_ctx, action_result="unknown", state="unknown",
                extra={"followup_id": None},
            )
            with self.assertRaises(records.RecordError) as caught:
                records.confirm_hr_followup_reply_sent(
                    case_ctx, case_id, conversation_key=CONVERSATION,
                    evidence=evidence, verification=self._sent_verification(key),
                    confirmed_sent=True,
                )
            self.assertEqual(caught.exception.reason, "hr_followup_reply_sha256_unavailable")


    def test_auto_verified_sent_record_contract_and_source_audit(self) -> None:
        """自动只读已送达收敛复用单事务合同，并与用户显式确认来源区分、可幂等重放。"""

        reply_text = "合成的自动送达记录回复\n第二行 "
        digest = sha256(reply_text.encode("utf-8")).hexdigest()
        ctx = self._seed_inbox()
        followup_id, created = records.save_hr_followup(ctx, MESSAGE, {
            "message_key": MESSAGE, "original_question": "合成问题",
            "evidence": [{"message_key": MESSAGE}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": reply_text,
        })
        self.assertTrue(created)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, MESSAGE, followup_id, reply_sha256=digest,
        )
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "unknown",
        ))
        reconcile = RunContext(
            connection=ctx.connection, operation_id="op-contract-auto-reconcile",
            max_seconds=90,
        )
        with transaction(ctx.connection):
            insert_model(ctx.connection, OperationRecord(
                operation_id=reconcile.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at=OBSERVED_AT,
            ))
        key = "boss:unread:synthetic-auto-sent-out"
        evidence = records.VerifiedOutbound(
            message_key=key, conversation_key=CONVERSATION, platform="boss",
            direction="outbound", message_type="text", content=reply_text,
            observed_at="2026-12-20T10:05:00+08:00",
            classification="new_outbound_verified",
        )

        def auto_verification(**overrides):
            """构造自动只读已送达核对证据。"""

            value = self._sent_verification(key, reason_code="auto_verified_delivered_match")
            value.update(overrides)
            return value

        bad_cases = (
            ("missing_mode", {"auto_verified": False},
             "hr_followup_reply_confirmation_required"),
            ("both_modes", {"confirmed_sent": True, "auto_verified": True},
             "hr_followup_reply_confirmation_conflict"),
            ("explicit_reason_for_auto", {"verification": self._sent_verification(key)},
             "hr_followup_reply_confirmation_evidence_invalid"),
        )
        for name, overrides, reason in bad_cases:
            with self.subTest(case=name):
                kwargs = {
                    "decision_id": decision_id, "conversation_key": CONVERSATION,
                    "evidence": evidence, "verification": auto_verification(),
                    "auto_verified": True,
                }
                kwargs.update(overrides)
                with self.assertRaises(records.RecordError) as caught:
                    records.confirm_hr_followup_reply_sent(reconcile, **kwargs)
                self.assertEqual(caught.exception.reason, reason)
        self.assertEqual(ctx.connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?", (decision_id,),
        ).fetchone()["action_result"], "unknown")
        self.assertTrue(records.confirm_hr_followup_reply_sent(
            reconcile, decision_id, conversation_key=CONVERSATION,
            evidence=evidence, verification=auto_verification(),
            auto_verified=True,
        ))
        self.assertFalse(records.confirm_hr_followup_reply_sent(
            reconcile, decision_id, conversation_key=CONVERSATION,
            evidence=evidence, verification=auto_verification(),
            auto_verified=True,
        ))
        row = ctx.connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()
        self.assertEqual(row["action_result"], "performed")
        payload = json.loads(row["decision_value"])
        self.assertEqual(payload["state"], "sent")
        self.assertEqual(payload["resolution"], "auto_verified_sent")
        self.assertEqual(payload["sent_verification_source"], "auto_readonly")
        self.assertEqual(payload["sent_verification"]["reason_code"],
                         "auto_verified_delivered_match")
        self.assertEqual(payload["transitions"][-1]["reason"], "auto_verified_sent")
        self.assertTrue(payload["transitions"][-1]["auto_verified_sent"])
        self.assertFalse(payload["transitions"][-1]["confirmed_sent"])
        self.assertEqual(ctx.connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?", (followup_id,),
        ).fetchone()["action_result"], "answered")
        self.assertEqual(ctx.connection.execute(
            """SELECT content, classification FROM hr_messages
               WHERE conversation_key = ? AND direction = 'outbound'""",
            (CONVERSATION,),
        ).fetchall()[0]["content"], reply_text)


if __name__ == "__main__":
    unittest.main()
