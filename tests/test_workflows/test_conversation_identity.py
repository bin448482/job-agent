"""验证会话键派生、身份披露措辞与职位列表别名身份边界。"""

import json
import unittest
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
from pydantic import ValidationError
from actions.boss.messages import (
    ConversationRef,
    ConversationView,
    Message,
    MessageDirection,
    MessageType,
)
from config.settings import Settings
from database.models import (
    HRConversation,
    HRMessage,
    Job,
    JobListingAlias,
    OperationRecord,
    WorkflowDecision as WorkflowDecisionRecord,
)
from database.queries import get_inbox_item, insert_model, open_db, transaction
from llm.schemas import Profile, ProfileIdentity, ProfileSource
from workflows import records
from workflows.boss import unread_capture
from workflows.context import RunContext
from tests.test_workflows.workflow_test_helpers import (
    DEFAULT_DISCLOSURE_TEXT,
    DEFAULT_GREETING_TEXT,
    _message,
    _system_notice,
    _view,
    make_unread_identity_context,
)


class ConversationKeyTests(unittest.TestCase):
    """覆盖无稳定 ID 时的会话键派生与二次采集证据幂等。"""

    def _ctx(self) -> RunContext:
        """建立内存业务库与 unread_hr operation 记录，返回运行上下文。"""

        return make_unread_identity_context(self)

    def test_checkpoint_and_visual_review_use_business_subject_keys(self) -> None:
        """断点随身份信息更新主体键，视觉审核以首帧证据引用关联。"""

        ctx = self._ctx()
        checkpoint_id = records.save_unread_checkpoint(ctx, {"stage": "start"})
        row = ctx.connection.execute(
            "SELECT subject_type, subject_key FROM workflow_decisions WHERE id = ?",
            (checkpoint_id,),
        ).fetchone()
        self.assertEqual(tuple(row), ("operation", ctx.operation_id))

        observation_key = "boss:observation:synthetic"
        self.assertEqual(records.save_unread_checkpoint(
            ctx, {"stage": "scan", "observation_key": observation_key},
        ), checkpoint_id)
        conversation_key = "boss:contact:synthetic"
        self.assertEqual(records.save_unread_checkpoint(
            ctx, {"stage": "capture", "observation_key": observation_key,
                  "conversation_key": conversation_key},
        ), checkpoint_id)
        row = ctx.connection.execute(
            "SELECT subject_type, subject_key FROM workflow_decisions WHERE id = ?",
            (checkpoint_id,),
        ).fetchone()
        self.assertEqual(tuple(row), ("conversation", conversation_key))
        records.resolve_unread_checkpoint(ctx)
        self.assertEqual(ctx.connection.execute(
            "SELECT action_result FROM workflow_decisions WHERE id = ?", (checkpoint_id,),
        ).fetchone()[0], "resolved")

        review_id = records.save_visual_review(ctx, "logical-review-ref", {
            "route": "proceed", "frames": [["frame-id", "evidence/frame-1.png"]],
        })
        row = ctx.connection.execute(
            "SELECT subject_type, subject_key FROM workflow_decisions WHERE id = ?",
            (review_id,),
        ).fetchone()
        self.assertEqual(tuple(row), ("capture", "evidence/frame-1.png"))
        review = ctx.connection.execute(
            """SELECT decision_value FROM workflow_decisions
               WHERE operation_id = ? AND workflow_id = ? AND decision_type = 'visual_review'
               ORDER BY id""",
            (ctx.operation_id, records.HR_WORKFLOW_ID),
        ).fetchone()
        self.assertEqual(json.loads(review["decision_value"])["capture_ref"],
                         "logical-review-ref")

    def _conversation_count(self, ctx: RunContext) -> int:
        """统计已登记的 BOSS 会话行数。"""

        return int(ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_conversations WHERE platform = 'boss'"
        ).fetchone()[0])

    def _message_count(self, ctx: RunContext) -> int:
        """统计已写入的 HR 消息行数。"""

        return int(ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_messages"
        ).fetchone()[0])

    def test_company_contact_observation_reuses_single_key(self):
        """同公司+联系人的重复观察得到同一个相对稳定键，且只建一行会话。"""

        ctx = self._ctx()
        first = records.register_boss_hr(
            ctx, ConversationRef(contact="  张 三  ", company="示例 公司", job="后端"),
        )
        second = records.register_boss_hr(
            ctx, ConversationRef(contact="张 三", company="示例 公司", job="不同职位"),
        )

        self.assertTrue(first.startswith("boss:contact:"))
        self.assertEqual(first, second)
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_legacy_observed_key_is_reused_by_company_contact(self):
        """旧版随机 observed 键已存在时按公司+联系人复用，不再新建第二条会话。"""

        ctx = self._ctx()
        with transaction(ctx.connection):
            insert_model(ctx.connection, HRConversation(
                conversation_key="boss:observed:legacy",
                platform="boss",
                contact_name="周八",
                company="示例 公司",
                position="旧职位",
                created_at="2026-12-01T00:00:00+08:00",
                updated_at="2026-12-01T00:00:00+08:00",
            ))
        key = records.register_boss_hr(
            ctx, ConversationRef(contact="周八", company="示例 公司", job="新职位"),
        )

        self.assertEqual(key, "boss:observed:legacy")
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_new_job_start_and_verified_greeting_do_not_save_hr_messages(self):
        """新职位开聊只登记会话，核验招呼仍完成审计但不写 HR 消息。"""

        ctx = self._ctx()
        with transaction(ctx.connection):
            job_id = insert_model(ctx.connection, Job(
                dedupe_key="boss:identity:test-start",
                platform="boss",
                title="后端",
                company="示例 公司",
            ))
        start = SimpleNamespace(
            ref=ConversationRef(contact="吴九", company="示例 公司", job="后端"),
            mode="new_job_contact",
            initial_messages=[
                SimpleNamespace(
                    message_id=None,
                    direction=MessageDirection.INBOUND,
                    type=MessageType.TEXT,
                    content="您好",
                    order=0,
                ),
            ],
        )

        records.save_conversation_start(ctx, job_id, start)

        conversation = ctx.connection.execute(
            "SELECT conversation_key, job_id, company, position FROM hr_conversations"
        ).fetchone()
        self.assertIsNotNone(conversation)
        conversation_key = conversation["conversation_key"]
        self.assertEqual(conversation["job_id"], job_id)
        self.assertEqual(conversation["company"], "示例 公司")
        self.assertEqual(conversation["position"], "后端")
        self.assertEqual(self._message_count(ctx), 0)

        send_decision_id = insert_model(ctx.connection, WorkflowDecisionRecord(
            operation_id=ctx.operation_id,
            workflow_id=records.WORKFLOW_ID,
            decision_type="send_text",
            subject_type="job",
            subject_key=str(job_id),
            decision_value="synthetic greeting",
            authorized=True,
            action_result="pending",
        ))
        records.save_sent_greeting(
            ctx, job_id, conversation_key, "合成招呼", int(send_decision_id),
        )

        self.assertEqual(self._message_count(ctx), 0)
        send_decision = ctx.connection.execute(
            "SELECT action_taken, action_result FROM workflow_decisions WHERE id = ?",
            (send_decision_id,),
        ).fetchone()
        self.assertEqual((send_decision["action_taken"], send_decision["action_result"]), (1, "performed"))
        job = ctx.connection.execute(
            "SELECT continue_clicked_at, communication_note FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        self.assertIsNotNone(job["continue_clicked_at"])
        self.assertEqual(job["communication_note"], "conversation_and_greeting_verified")
        completed = ctx.connection.execute(
            """SELECT action_taken, action_result FROM workflow_decisions
               WHERE operation_id = ? AND decision_type = 'job_completed' AND subject_key = ?""",
            (ctx.operation_id, str(job_id)),
        ).fetchone()
        self.assertEqual((completed["action_taken"], completed["action_result"]), (1, "performed"))

    def test_missing_company_observations_reuse_job_key_then_preview_fallback(self):
        """缺公司有职位时按联系人+职位复用（预览变化不分裂），无职位时才按预览哈希区分。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="李四", company=None, message_id=sha256("合成预览".encode()).hexdigest())
        first = records.register_boss_hr(ctx, ref)
        second = records.register_boss_hr(ctx, ref)

        self.assertTrue(first.startswith("boss:message:"))
        self.assertTrue(second.startswith("boss:message:"))
        self.assertEqual(first, second)
        self.assertEqual(self._conversation_count(ctx), 1)
        changed = records.register_boss_hr(ctx, ConversationRef(
            contact="李四", message_id=sha256("新的预览".encode()).hexdigest()))
        other = records.register_boss_hr(ctx, ConversationRef(
            contact="另一联系人", message_id=ref.message_id))
        self.assertNotEqual(first, changed)
        self.assertNotEqual(first, other)
        self.assertEqual(self._conversation_count(ctx), 3)

        job_first = records.register_boss_hr(ctx, ConversationRef(
            contact="李四", job="后端工程师",
            message_id=sha256("合成预览".encode()).hexdigest()))
        job_second = records.register_boss_hr(ctx, ConversationRef(
            contact="李四", job="后端工程师",
            message_id=sha256("对方的新消息".encode()).hexdigest()))
        job_other = records.register_boss_hr(ctx, ConversationRef(
            contact="李四", job="前端工程师",
            message_id=sha256("合成预览".encode()).hexdigest()))
        self.assertTrue(job_first.startswith("boss:jobcontact:"))
        self.assertEqual(job_first, job_second)
        self.assertNotEqual(job_first, job_other)
        self.assertNotEqual(job_first, first)
        self.assertEqual(self._conversation_count(ctx), 5)

        with transaction(ctx.connection):
            insert_model(ctx.connection, HRConversation(
                conversation_key="boss:observed:legacy-job",
                platform="boss",
                contact_name="钱七",
                company=None,
                position="运营专员",
                created_at="2026-12-01T00:00:00+08:00",
                updated_at="2026-12-01T00:00:00+08:00",
            ))
        legacy = records.register_boss_hr(ctx, ConversationRef(
            contact="钱七", job="运营专员",
            message_id=sha256("运营预览".encode()).hexdigest()))
        self.assertEqual(legacy, "boss:observed:legacy-job")
        self.assertEqual(self._conversation_count(ctx), 6)

    def test_saved_key_with_missing_company_is_reused_without_new_row(self):
        """缺公司但传入已保存键时复用该会话，不新增会话行。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="王五", company=None, message_id=sha256("合成预览".encode()).hexdigest())
        saved = records.register_boss_hr(ctx, ref)
        reused = records.register_boss_hr(ctx, ref, conversation_key=saved)

        self.assertEqual(reused, saved)
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_unknown_saved_key_with_missing_company_uses_preview_hash(self):
        """传入的键不存在时仍按联系人与预览哈希生成可复用键。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="赵六", company=None, message_id=sha256("合成预览".encode()).hexdigest())
        key = records.register_boss_hr(
            ctx, ref, conversation_key="boss:observed:missing",
        )

        self.assertNotEqual(key, "boss:observed:missing")
        self.assertTrue(key.startswith("boss:message:"))
        self.assertEqual(self._conversation_count(ctx), 1)

    def test_saved_key_recapture_reuses_inbound_evidence(self):
        """重采集保留入站身份，并按视口顺序幂等保存人工出站及对齐已核验出站。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="孙七", company=None, message_id=sha256("合成预览".encode()).hexdigest())
        saved = records.register_boss_hr(ctx, ref)
        message_key = "boss:unread:synthetic-evidence"
        first_id = records._save_hr_message(
            ctx, saved, message_key, "请问岗位还在招吗",
            direction="inbound", message_type="text",
        )

        recaptured = records.register_boss_hr(ctx, ref, conversation_key=saved)
        second_id = records._save_hr_message(
            ctx, recaptured, message_key, "请问岗位还在招吗",
            direction="inbound", message_type="text",
        )

        self.assertEqual(recaptured, saved)
        self.assertEqual(second_id, first_id)
        self.assertEqual(self._conversation_count(ctx), 1)
        self.assertEqual(self._message_count(ctx), 1)

        scenarios = [
            (0, 1, MessageType.TEXT, True),
            (1, 1, MessageType.TEXT, True),
            (1, 2, MessageType.TEXT, False),
            (1, 2, MessageType.TEXT, True),
            (0, 2, MessageType.TEXT, False),
            *[(0, 1, kind, False) for kind in (
                MessageType.CARD, MessageType.IMAGE, MessageType.VOICE, MessageType.UNKNOWN,
            )],
        ]
        for verified_count, visible_count, kind, has_id in scenarios:
            with self.subTest(verified=verified_count, visible=visible_count,
                              kind=kind.value, has_id=has_id):
                capture_ctx = self._ctx()
                capture_ref = ConversationRef(contact="合成联系人", company="合成公司")
                conversation_key = records.register_boss_hr(capture_ctx, capture_ref)
                inbound = _message("incoming", MessageDirection.INBOUND, "合成问题")
                outgoing = [
                    replace(_message(f"out-{index}" if has_id else None,
                                     MessageDirection.OUTBOUND, "合成人工回复"), type=kind)
                    for index in range(visible_count)
                ]
                messages = [inbound, _system_notice("合成系统提示"), *outgoing,
                            _message(None, MessageDirection.UNKNOWN, "未知方向"),
                            _message(None, MessageDirection.OUTBOUND, ""),
                            _message(None, MessageDirection.OUTBOUND, None),
                            _message(None, MessageDirection.INBOUND, "")]
                history = [_message("old-in", MessageDirection.INBOUND, "旧问题"),
                           _message("old-out", MessageDirection.OUTBOUND, "旧回答")]
                if verified_count:
                    with transaction(capture_ctx.connection):
                        insert_model(capture_ctx.connection, HRMessage(
                            message_key="boss:unread:outbound:synthetic-verified",
                            conversation_key=conversation_key, platform="boss",
                            direction="outbound", message_type=kind.value,
                            content="合成人工回复", classification="new_outbound_verified",
                            observed_at="2026-12-01T00:00:00+08:00",
                        ))
                decision_id, observation_key, _ = records.save_unread_observation(
                    capture_ctx, {"ref": {}}, observation_key="boss:observation:synthetic",
                )
                prepared = unread_capture.prepare_capture({
                    "ctx": capture_ctx, "ref": capture_ref,
                    "conversation_key": conversation_key,
                    "observation_key": observation_key,
                    "capture_key": unread_capture._capture_key(observation_key),
                    "decision_id": decision_id,
                    "view": _view(messages, top=True, tail=True),
                    "history": {"messages": history, "reached_top": True},
                })
                capture, entries = prepared["capture"], prepared["entries"]
                _, _, segment, identities = unread_capture._analyze_snapshot(
                    messages, history_start=True, conversation_key=conversation_key,
                )
                expected_keys = [unread_capture._message_key(conversation_key, identity)
                                 for identity in identities]
                self.assertEqual(segment, [0])
                self.assertEqual(capture["inbound_keys"], expected_keys)
                self.assertEqual(capture["target_message_key"], expected_keys[-1])
                self.assertEqual(
                    [entry["direction"] for entry in entries],
                    ["inbound", "outbound", "inbound"]
                    + ["outbound"] * visible_count,
                )
                self.assertEqual(capture["history_message_count"], 2)
                self.assertEqual(self._message_count(capture_ctx), verified_count)

                with patch.object(RunContext, "now_local", return_value="2026-12-12T12:00:00+08:00"):
                    unread_capture.commit_capture(capture_ctx, decision_id, capture, entries)
                rows = capture_ctx.connection.execute(
                    "SELECT * FROM hr_messages ORDER BY observed_at, id"
                ).fetchall()
                self.assertEqual(len(rows), 3 + visible_count)
                new_rows = [row for row in rows if row["observed_at"] == "2026-12-12T12:00:00+08:00"]
                self.assertEqual(
                    [row["direction"] for row in new_rows],
                    ["inbound", "outbound", "inbound"]
                    + ["outbound"] * (visible_count - verified_count),
                )
                self.assertEqual(
                    [(row["direction"], row["message_type"], row["content"],
                      row["classification"]) for row in new_rows[:2]],
                    [
                        ("inbound", "text", "旧问题", "unread_hr_evidence_v1"),
                        ("outbound", "text", "旧回答", "unread_capture_outbound_v1"),
                    ],
                )
                self.assertEqual((new_rows[2]["message_type"], new_rows[2]["classification"],
                                  new_rows[2]["reason_code"]),
                                 ("text", "unread_hr_evidence_v1", "unread_inbound_message_evidence"))
                for row in new_rows[3:]:
                    self.assertEqual((row["platform"], row["message_type"], row["content"],
                                      row["classification"], row["reason_code"]),
                                     ("boss", kind.value, "合成人工回复", "unread_capture_outbound_v1",
                                      "unread_visible_outbound_message"))
                self.assertEqual(capture["evidence_saved_count"], 2)
                if visible_count > verified_count:
                    self.assertTrue(records.conversation_last_message_answered(
                        capture_ctx.connection, conversation_key,
                    ))
                    inbox = get_inbox_item(capture_ctx.connection, conversation_key)
                    self.assertEqual(inbox["context"][-1]["direction"], "outbound")
                    self.assertEqual(inbox["context"][-1]["content"], "合成人工回复")

                with patch.object(RunContext, "now_local", return_value="2026-12-13T12:00:00+08:00"):
                    unread_capture.commit_capture(capture_ctx, decision_id, capture, entries)
                replay_rows = capture_ctx.connection.execute(
                    "SELECT * FROM hr_messages ORDER BY observed_at, id"
                ).fetchall()
                self.assertEqual([tuple(row) for row in replay_rows], [tuple(row) for row in rows])
                self.assertEqual(capture["evidence_saved_count"], 0)
                unread_capture.commit_capture(capture_ctx, decision_id, capture, entries, finalize=True)
                result = capture_ctx.connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?", (decision_id,),
                ).fetchone()[0]
                self.assertEqual(result, "performed")

                # 已存采集键的正文变化仍须报冲突，不能被同文次数对齐吞掉。
                conflicting = [dict(entry) for entry in entries]
                conflicting[-1 if visible_count > verified_count else 0]["content"] = "变化后的正文"
                with self.assertRaises(records.RecordError) as caught:
                    unread_capture.commit_capture(capture_ctx, decision_id, capture, conflicting)
                self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")
                self.assertEqual(self._message_count(capture_ctx), len(rows))

    def test_capture_reuses_confirmed_sent_outbound_same_key_without_rewrite(self):
        """confirmed-sent 已核实出站同键重采复用原行，不改写分类/原因/观察时间。"""

        ctx = self._ctx()
        conversation_key = records.register_boss_hr(
            ctx, ConversationRef(contact="合成联系人", company="合成公司"),
        )
        message_key = "boss:unread:synthetic-confirmed-sent"
        content = "合成已核实回复"
        with transaction(ctx.connection):
            insert_model(ctx.connection, HRMessage(
                message_key=message_key, conversation_key=conversation_key,
                platform="boss", direction="outbound", message_type="text",
                content=content, classification="new_outbound_verified",
                reason_code=None, observed_at="2026-12-26T08:49:00+08:00",
            ))
        stored = ctx.connection.execute(
            "SELECT * FROM hr_messages WHERE message_key = ?", (message_key,),
        ).fetchone()
        original_id = int(stored["id"])
        original = tuple(stored)

        for now in ("2026-12-26T09:00:00+08:00", "2026-12-26T09:05:00+08:00"):
            with self.subTest(now=now), patch.object(RunContext, "now_local", return_value=now):
                reused = records._save_hr_message(
                    ctx, conversation_key, message_key, content,
                    direction="outbound", message_type="text",
                )
                self.assertEqual(reused, original_id)
        after = ctx.connection.execute(
            "SELECT * FROM hr_messages WHERE message_key = ?", (message_key,),
        ).fetchone()
        self.assertEqual(tuple(after), original)
        self.assertEqual(self._message_count(ctx), 1)

    def test_verified_outbound_comparison_uses_only_live_message_fields(self):
        """已删列不阻断同键已核验出站比较，其他字段冲突仍可识别。"""

        ctx = self._ctx()
        conversation_key = records.register_boss_hr(
            ctx, ConversationRef(contact="合成联系人", company="合成公司"),
        )
        message = HRMessage(
            message_key="boss:unread:outbound:synthetic-verified",
            conversation_key=conversation_key, platform="boss",
            direction="outbound", message_type="text", content="合成回复",
            classification="new_outbound_verified",
            reason_code="verified_reply_send", observed_at="2026-12-12T12:00:00+08:00",
        )
        with transaction(ctx.connection):
            insert_model(ctx.connection, message)
        stored = ctx.connection.execute(
            "SELECT * FROM hr_messages WHERE message_key = ?", (message.message_key,),
        ).fetchone()

        self.assertTrue(records._same_verified_outbound(stored, message))
        self.assertFalse(records._same_verified_outbound(stored, replace(message, content="别的回复")))

    def test_old_visible_outbound_does_not_suppress_new_same_text_capture(self):
        """视口外旧采集出站不再吞掉当前视口出现的新同文出站。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="合成联系人", company="合成公司")
        conversation_key = records.register_boss_hr(ctx, ref)
        with transaction(ctx.connection):
            insert_model(ctx.connection, HRMessage(
                message_key="boss:unread:outbound:synthetic-old",
                conversation_key=conversation_key, platform="boss",
                direction="outbound", message_type="text", content="合成相同回复",
                classification="unread_capture_outbound_v1",
                reason_code="unread_visible_outbound_message",
                observed_at="2026-12-01T00:00:00+08:00",
            ))
        decision_id, observation_key, _ = records.save_unread_observation(
            ctx, {"ref": {}}, observation_key="boss:observation:synthetic-new-outbound",
        )
        messages = [
            _message("synthetic-in", MessageDirection.INBOUND, "合成问题"),
            _message("synthetic-new-out", MessageDirection.OUTBOUND, "合成相同回复"),
        ]
        prepared = unread_capture.prepare_capture({
            "ctx": ctx, "ref": ref, "conversation_key": conversation_key,
            "observation_key": observation_key,
            "capture_key": unread_capture._capture_key(observation_key),
            "decision_id": decision_id,
            "view": _view(messages, top=True, tail=True),
            "history": {"messages": [], "reached_top": True},
        })
        capture, entries = prepared["capture"], prepared["entries"]

        unread_capture.commit_capture(ctx, decision_id, capture, entries)
        outbound = ctx.connection.execute(
            """SELECT message_key, classification FROM hr_messages
               WHERE conversation_key = ? AND direction = 'outbound'
               ORDER BY id""", (conversation_key,),
        ).fetchall()
        self.assertEqual(len(outbound), 2)
        self.assertEqual(outbound[-1]["message_key"], entries[-1]["message_key"])
        self.assertEqual(outbound[-1]["classification"], "unread_capture_outbound_v1")

        unread_capture.commit_capture(ctx, decision_id, capture, entries)
        self.assertEqual(ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE conversation_key = ? AND direction = 'outbound'",
            (conversation_key,),
        ).fetchone()[0], 2)

    def test_unknown_action_followup_is_idempotent_by_action_type(self):
        """同一入站的同类 unknown 动作重复登记复用单条 Inbox 待办。"""

        ctx = self._ctx()
        ref = ConversationRef(contact="合成联系人", company="合成公司")
        conversation_key = records.register_boss_hr(ctx, ref)
        message_key = "boss:unread:unknown-followup-test"
        records._save_hr_message(
            ctx, conversation_key, message_key, "合成入站问题",
            direction="inbound", message_type="text",
        )
        first_id, first_created = records.save_unknown_action_followup(
            ctx, conversation_key=conversation_key, message_key=message_key,
            action_type="unread_resume", reason_code="unknown_action",
            evidence_ref="synthetic-op/001-after",
        )
        second_id, second_created = records.save_unknown_action_followup(
            ctx, conversation_key=conversation_key, message_key=message_key,
            action_type="unread_resume", reason_code="unknown_action",
            evidence_ref="synthetic-op/001-after",
        )

        self.assertTrue(first_created)
        self.assertFalse(second_created)
        self.assertEqual(first_id, second_id)

    def test_conflicting_evidence_identity_still_raises(self):
        """内容/方向/类型/会话/平台/分类任一不一致仍抛冲突，不静默合并。"""

        ctx = self._ctx()
        message_key = "boss:unread:synthetic-conflict"
        first = records.register_boss_hr(
            ctx, ConversationRef(contact="周八", company="示例公司"),
        )
        second = records.register_boss_hr(
            ctx, ConversationRef(contact="周八", company="另一公司"),
        )
        records._save_hr_message(
            ctx, first, message_key, "原始内容",
            direction="inbound", message_type="text",
        )

        with self.subTest(field="inbound_content"):
            with self.assertRaises(records.RecordError) as caught:
                records._save_hr_message(
                    ctx, first, message_key, "不同内容",
                    direction="inbound", message_type="text",
                )
            self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")

        with self.subTest(field="inbound_conversation_key"):
            with self.assertRaises(records.RecordError) as caught:
                records._save_hr_message(
                    ctx, second, message_key, "原始内容",
                    direction="inbound", message_type="text",
                )
            self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")

        with self.subTest(field="inbound_direction"):
            with self.assertRaises(records.RecordError) as caught:
                records._save_hr_message(
                    ctx, first, message_key, "原始内容",
                    direction="outbound", message_type="text",
                )
            self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")

        inbound_conflict_key = "boss:unread:synthetic-conflict-inbound-class"
        with transaction(ctx.connection):
            insert_model(ctx.connection, HRMessage(
                message_key=inbound_conflict_key, conversation_key=first,
                platform="boss", direction="inbound", message_type="text",
                content="原始内容", classification="manual_unverified_v1",
                reason_code=None, observed_at="2026-12-26T08:49:00+08:00",
            ))
        with self.subTest(field="inbound_classification"):
            with self.assertRaises(records.RecordError) as caught:
                records._save_hr_message(
                    ctx, first, inbound_conflict_key, "原始内容",
                    direction="inbound", message_type="text",
                )
            self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")

        outbound_key = "boss:unread:synthetic-conflict-outbound"
        with transaction(ctx.connection):
            insert_model(ctx.connection, HRMessage(
                message_key=outbound_key, conversation_key=first, platform="boss",
                direction="outbound", message_type="text", content="原始出站",
                classification="new_outbound_verified", reason_code=None,
                observed_at="2026-12-26T08:49:00+08:00",
            ))
        for field, call in (
            ("outbound_content", lambda: records._save_hr_message(
                ctx, first, outbound_key, "不同出站", direction="outbound", message_type="text",
            )),
            ("outbound_direction", lambda: records._save_hr_message(
                ctx, first, outbound_key, "原始出站", direction="inbound", message_type="text",
            )),
            ("outbound_message_type", lambda: records._save_hr_message(
                ctx, first, outbound_key, "原始出站", direction="outbound", message_type="image",
            )),
            ("outbound_conversation_key", lambda: records._save_hr_message(
                ctx, second, outbound_key, "原始出站", direction="outbound", message_type="text",
            )),
        ):
            with self.subTest(field=field):
                with self.assertRaises(records.RecordError) as caught:
                    call()
                self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")

        platform_key = "boss:unread:synthetic-conflict-platform"
        with transaction(ctx.connection):
            insert_model(ctx.connection, HRMessage(
                message_key=platform_key, conversation_key=first, platform="liepin",
                direction="outbound", message_type="text", content="原始出站",
                classification="new_outbound_verified", reason_code=None,
                observed_at="2026-12-26T08:49:00+08:00",
            ))
        with self.subTest(field="platform"):
            with self.assertRaises(records.RecordError) as caught:
                records._save_hr_message(
                    ctx, first, platform_key, "原始出站",
                    direction="outbound", message_type="text",
                )
            self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")

        for index, (classification, message_type) in enumerate((
            ("unread_hr_evidence_v1", "text"),
            ("manual_unverified_v1", "text"),
            ("new_outbound_verified", "card"),
        )):
            conflict_key = f"boss:unread:synthetic-conflict-class-{index}"
            with transaction(ctx.connection):
                insert_model(ctx.connection, HRMessage(
                    message_key=conflict_key, conversation_key=first, platform="boss",
                    direction="outbound", message_type=message_type, content="原始出站",
                    classification=classification, reason_code=None,
                    observed_at="2026-12-26T08:49:00+08:00",
                ))
            with self.subTest(field=f"classification_{classification}_{message_type}"):
                with self.assertRaises(records.RecordError) as caught:
                    records._save_hr_message(
                        ctx, first, conflict_key, "原始出站",
                        direction="outbound", message_type=message_type,
                    )
                self.assertEqual(caught.exception.reason, "hr_evidence_message_key_conflict")


class IdentityDisclosureWordingTests(unittest.TestCase):
    """验证默认披露含项目实现链接、新职位默认招呼用个人主页并保留自定义覆盖及单次拼接。"""

    def _settings(self) -> Settings:
        """构造带合成模型配置的设置，不读取 .env 或真实模型。"""

        return Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )

    def _profile(
        self,
        disclosure: str = DEFAULT_DISCLOSURE_TEXT,
        greeting: str | None = None,
    ) -> Profile:
        """构造只含合成配置的最小画像。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure=disclosure,
                first_reply_order="answer_then_disclose",
            ),
            new_job_greeting=greeting,
            keeps_contact=False,
            facts=[],
        )

    def test_default_greeting_template_and_composition_state_independent_developer(self):
        """默认披露保留 GitHub 项目链接，新职位招呼与画像模板使用个人主页版；自定义招呼仍原样覆盖。"""

        from llm.preflight import load_profile
        from workflows.llm import DEFAULT_GREETING, compose_greeting

        old_disclosure = "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通"
        self.assertEqual(
            DEFAULT_DISCLOSURE_TEXT,
            "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent",
        )
        self.assertEqual(
            DEFAULT_GREETING_TEXT,
            "您好，我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通，更多信息见 www.miidea.top",
        )
        self.assertNotEqual(DEFAULT_DISCLOSURE_TEXT, old_disclosure)
        self.assertEqual(DEFAULT_GREETING, DEFAULT_GREETING_TEXT)
        self.assertIn("独立开发", DEFAULT_GREETING)
        self.assertIn("非 BOSS 直聘官方功能", DEFAULT_GREETING)
        self.assertIn("www.miidea.top", DEFAULT_GREETING)
        self.assertEqual(DEFAULT_GREETING.count("www.miidea.top"), 1)
        self.assertNotIn("github.com", DEFAULT_GREETING)
        self.assertNotIn("项目实现", DEFAULT_GREETING)
        self.assertNotIn("个人求职智能体", DEFAULT_GREETING)
        self.assertEqual(compose_greeting(), DEFAULT_GREETING)
        self.assertEqual(compose_greeting(self._profile()), DEFAULT_GREETING)

        root = Path(__file__).resolve().parents[2]
        loaded = load_profile(root / "llm" / "profile" / "profile.example.json")
        self.assertTrue(loaded.valid, loaded.error_code)
        template = loaded.profile
        self.assertEqual(template.identity.disclosure, DEFAULT_DISCLOSURE_TEXT)
        self.assertIn("独立开发", template.identity.disclosure)
        self.assertIn("非 BOSS 直聘官方功能", template.identity.disclosure)
        self.assertIn("项目实现：https://github.com/bin448482/job-agent", template.identity.disclosure)
        self.assertNotIn("www.miidea.top", template.identity.disclosure)
        self.assertTrue(template.new_job_greeting.startswith(DEFAULT_GREETING_TEXT))
        self.assertIn("虚构示例", template.new_job_greeting)
        self.assertIn("独立开发", template.new_job_greeting)
        self.assertIn("非 BOSS 直聘官方功能", template.new_job_greeting)
        self.assertIn("www.miidea.top", template.new_job_greeting)
        self.assertEqual(template.new_job_greeting.count("www.miidea.top"), 1)
        self.assertNotIn("github.com", template.new_job_greeting)
        self.assertNotIn("项目实现", template.new_job_greeting)
        self.assertEqual(compose_greeting(template), template.new_job_greeting)

        self.assertEqual(
            compose_greeting(self._profile(greeting="合成自定义招呼")),
            "合成自定义招呼",
        )

    def test_conversation_disclosure_status_uses_history_links_not_homepage_greeting(self):
        """披露判定同时看采集与已记录出站：仅首页招呼不算已披露，项目链接只算一次。"""

        from workflows.boss.unread_messages import (
            _disclosure_status,
            _outbound_has_disclosure,
            _recorded_outbound_contents,
        )

        profile = self._profile()
        self.assertTrue(_outbound_has_disclosure(DEFAULT_DISCLOSURE_TEXT, profile.identity.disclosure))
        self.assertFalse(_outbound_has_disclosure(DEFAULT_GREETING_TEXT, profile.identity.disclosure))
        self.assertEqual(_disclosure_status({
            "messages": [{"direction": "inbound", "content": "合成问题"}],
            "history_start_visible": False,
        }, profile), "unknown")
        self.assertEqual(_disclosure_status({
            "messages": [{"direction": "inbound", "content": "合成问题"}],
            "history_start_visible": True,
        }, profile), "not_disclosed")

        greeting_capture = {
            "messages": [{"direction": "outbound", "content": DEFAULT_GREETING_TEXT}],
            "history_start_visible": True,
        }
        self.assertEqual(_disclosure_status(greeting_capture, profile), "not_disclosed")
        self.assertEqual(_disclosure_status(
            {**greeting_capture, "history_start_visible": False}, profile,
        ), "unknown")
        self.assertEqual(_disclosure_status(
            {"messages": [], "history_start_visible": False}, profile,
            recorded_outbound=(DEFAULT_GREETING_TEXT,),
        ), "unknown")

        self.assertEqual(_disclosure_status({
            "messages": [{
                "direction": "outbound",
                "content": f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",
            }],
        }, profile), "disclosed")
        self.assertEqual(_disclosure_status(
            {"messages": [], "history_start_visible": False}, profile,
            recorded_outbound=(f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",),
        ), "disclosed")
        custom = self._profile(disclosure="合成自定义披露句")
        self.assertEqual(_disclosure_status(
            {"messages": [], "history_start_visible": False}, custom,
            recorded_outbound=("首次回复。合成自定义披露句",),
        ), "disclosed")
        material = {"messages": [
            {"direction": "inbound", "content": DEFAULT_DISCLOSURE_TEXT},
            {"direction": "outbound", "content": DEFAULT_GREETING_TEXT},
            {"direction": "outbound", "content": f"首次回复。{DEFAULT_DISCLOSURE_TEXT}"},
        ]}
        self.assertEqual(_recorded_outbound_contents(material), (
            DEFAULT_GREETING_TEXT,
            f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",
        ))

    def test_disclosed_history_strips_draft_disclosure_and_unknown_appends_once(self):
        """已披露会话草稿再含披露句时移除重复；未披露时含多份披露也只保留一份。"""

        from workflows.boss.hr_decision import decide_hr_intent

        target = "方便介绍一下相关经历吗？"
        view = ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )

        def decide(reply: str, status: str):
            """用固定合成草稿响应一次 HR 决策。"""

            output = {
                "intent": "interested",
                "response_mode": "draft",
                "sub_intents": [],
                "evidence": [{"message_key": "hr-1", "quote": target}],
                "reply_text": reply,
                "human_reason": "",
                "human_reason_codes": [],
                "used_fact_keys": [],
                "missing_fact_keys": [],
            }

            def transport(_url, _headers, _body, _timeout):
                """返回预设合成草稿的 JSON 封套。"""

                content = json.dumps(output, ensure_ascii=False)
                envelope = json.dumps(
                    {"choices": [{"message": {"content": content}}]},
                    ensure_ascii=False,
                ).encode("utf-8")
                return 200, envelope

            return decide_hr_intent(
                view, self._profile(), self._settings(),
                disclosure_status=status, transport=transport,
            )

        repeated_unknown = decide(
            f"好的，我可以简单介绍一下。{DEFAULT_DISCLOSURE_TEXT}{DEFAULT_DISCLOSURE_TEXT}",
            "unknown",
        )
        self.assertTrue(repeated_unknown.valid, repeated_unknown.error_code)
        self.assertEqual(
            repeated_unknown.decision.reply_text,
            f"好的，我可以简单介绍一下。{DEFAULT_DISCLOSURE_TEXT}",
        )
        self.assertEqual(
            repeated_unknown.decision.reply_text.count(
                "https://github.com/bin448482/job-agent"
            ),
            1,
        )

        repeated_disclosed = decide(
            f"好的，我可以简单介绍一下。{DEFAULT_DISCLOSURE_TEXT}",
            "disclosed",
        )
        self.assertTrue(repeated_disclosed.valid, repeated_disclosed.error_code)
        self.assertEqual(
            repeated_disclosed.decision.reply_text,
            "好的，我可以简单介绍一下",
        )
        self.assertNotIn("github.com", repeated_disclosed.decision.reply_text)

        plain_disclosed = decide("好的，我可以简单介绍一下。", "disclosed")
        self.assertTrue(plain_disclosed.valid, plain_disclosed.error_code)
        self.assertEqual(
            plain_disclosed.decision.reply_text,
            "好的，我可以简单介绍一下",
        )

    def test_history_outbound_kind_matrix_with_custom_disclosure(self):
        """历史出站类型/自定义披露 × 披露状态决定草稿追加、去重或移除；仅主页招呼仍追加。"""

        from workflows.boss.hr_decision import decide_hr_intent
        from workflows.boss.unread_messages import _disclosure_status

        custom = "由合成自定义助手代为沟通"
        default_profile = self._profile()
        custom_profile = self._profile(disclosure=custom)
        target = "方便介绍一下相关经历吗？"
        view = ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )

        def decide(reply: str, status: str, profile: Profile):
            """用固定合成草稿响应一次 HR 决策。"""

            output = {
                "intent": "interested",
                "response_mode": "draft",
                "sub_intents": [],
                "evidence": [{"message_key": "hr-1", "quote": target}],
                "reply_text": reply,
                "human_reason": "",
                "human_reason_codes": [],
                "used_fact_keys": [],
                "missing_fact_keys": [],
            }

            def transport(_url, _headers, _body, _timeout):
                """返回预设合成草稿的 JSON 封套。"""

                content = json.dumps(output, ensure_ascii=False)
                envelope = json.dumps(
                    {"choices": [{"message": {"content": content}}]},
                    ensure_ascii=False,
                ).encode("utf-8")
                return 200, envelope

            return decide_hr_intent(
                view, profile, self._settings(),
                disclosure_status=status, transport=transport,
            )

        scenarios = (
            (
                "new_outbound_verified_disclosure", default_profile, "capture",
                [{
                    "direction": "outbound", "type": "text",
                    "content": f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",
                    "classification": "new_outbound_verified",
                }],
                False, (), "disclosed",
            ),
            (
                "unread_capture_outbound_disclosure", default_profile, "capture",
                [{
                    "direction": "outbound", "type": "text",
                    "content": f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",
                    "classification": "unread_capture_outbound_v1",
                }],
                False, (), "disclosed",
            ),
            (
                "top_action_card_context", default_profile, "capture",
                [{"direction": "outbound", "type": "card", "content": "合成顶部动作卡片"}],
                True, (), "not_disclosed",
            ),
            (
                "recorded_homepage_greeting_unknown", default_profile, "recorded",
                (), False, (DEFAULT_GREETING_TEXT,), "unknown",
            ),
            (
                "recorded_top_action_card_unknown", default_profile, "recorded",
                (), False, ("合成顶部动作卡片",), "unknown",
            ),
            (
                "custom_profile_project_link_history", custom_profile, "recorded",
                (), False, (f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",), "disclosed",
            ),
            (
                "custom_profile_custom_disclosure_history", custom_profile, "recorded",
                (), True, (f"首次回复。{custom}",), "disclosed",
            ),
            (
                "custom_profile_homepage_greeting", custom_profile, "capture",
                [{
                    "direction": "outbound", "type": "text",
                    "content": DEFAULT_GREETING_TEXT,
                }],
                True, (), "not_disclosed",
            ),
        )
        for (
            name, profile, source, capture_rows, history_start_visible,
            recorded_outbound, expected_status,
        ) in scenarios:
            with self.subTest(case=name):
                status_capture = {
                    "messages": [{"direction": "inbound", "content": target}],
                    "history_start_visible": history_start_visible,
                }
                if source == "capture":
                    status_capture["messages"].extend(capture_rows)
                status = _disclosure_status(
                    status_capture, profile, recorded_outbound=recorded_outbound,
                )
                self.assertEqual(status, expected_status)

                disclosure = profile.identity.disclosure
                draft = f"好的，我可以简单介绍一下。{disclosure}"
                result = decide(draft, status, profile)
                self.assertTrue(result.valid, result.error_code)
                self.assertEqual(
                    result.decision.reply_text,
                    "好的，我可以简单介绍一下"
                    if status == "disclosed"
                    else f"好的，我可以简单介绍一下。{disclosure}",
                )

    def test_holding_message_uses_exact_disclosure_and_custom_remains_supported(self):
        """等待话术必须原样含披露，缺失时回退固定模板；自定义披露不被默认值覆盖。"""

        from workflows.boss.hr_decision import generate_holding_message

        def respond(text: str):
            """构造返回指定合成等待话术的传输替身。"""

            def transport(_url, _headers, _body, _timeout):
                content = json.dumps({"text": text}, ensure_ascii=False)
                envelope = json.dumps(
                    {"choices": [{"message": {"content": content}}]},
                    ensure_ascii=False,
                ).encode("utf-8")
                return 200, envelope

            return transport

        reason_codes = ("attachment_action_requires_todo",)
        settings = self._settings()
        default_profile = self._profile()
        valid_text = f"感谢您的消息。{DEFAULT_DISCLOSURE_TEXT}"
        result = generate_holding_message(
            default_profile, "synthetic-in", reason_codes, settings,
            transport=respond(valid_text),
        )
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.text, valid_text)
        self.assertFalse(result.used_fallback)
        self.assertIn("独立开发", result.text)
        self.assertIn("非 BOSS 直聘官方功能", result.text)

        fallback = generate_holding_message(
            default_profile, "synthetic-in", reason_codes, settings,
            transport=respond("感谢您的消息。"),
        )
        self.assertTrue(fallback.valid, fallback.error_code)
        self.assertTrue(fallback.used_fallback)
        self.assertIn(DEFAULT_DISCLOSURE_TEXT, fallback.text)
        self.assertLessEqual(len(fallback.text), 120)

        custom_disclosure = "由合成自定义助手代为沟通"
        custom_profile = self._profile(disclosure=custom_disclosure)
        custom_text = f"感谢您的消息。{custom_disclosure}"
        custom_result = generate_holding_message(
            custom_profile, "synthetic-in", reason_codes, settings,
            transport=respond(custom_text),
        )
        self.assertTrue(custom_result.valid, custom_result.error_code)
        self.assertEqual(custom_result.text, custom_text)
        self.assertIn(custom_disclosure, custom_result.text)

        custom_fallback = generate_holding_message(
            custom_profile, "synthetic-in", reason_codes, settings,
            transport=respond(valid_text),
        )
        self.assertTrue(custom_fallback.valid, custom_fallback.error_code)
        self.assertTrue(custom_fallback.used_fallback)
        self.assertIn(custom_disclosure, custom_fallback.text)
        self.assertNotIn(DEFAULT_DISCLOSURE_TEXT, custom_fallback.text)

        weekday_result = generate_holding_message(
            default_profile, "synthetic-in", reason_codes, settings,
            transport=respond(f"感谢您的消息。thu {DEFAULT_DISCLOSURE_TEXT}"),
        )
        self.assertTrue(weekday_result.valid, weekday_result.error_code)
        self.assertTrue(weekday_result.used_fallback)

        truncated_texts = (
            f"我先说明一下：{DEFAULT_DISCLOSURE_TEXT}",
            f"我先说明一下:{DEFAULT_DISCLOSURE_TEXT}",
            f"我先说明一下，{DEFAULT_DISCLOSURE_TEXT}",
            f"我先说明一下,{DEFAULT_DISCLOSURE_TEXT}",
            f"我先说明一下。{DEFAULT_DISCLOSURE_TEXT}",
            f"我先说明一下{DEFAULT_DISCLOSURE_TEXT}",
            f"我先说明一下...{DEFAULT_DISCLOSURE_TEXT}",
            f"我先说明一下…{DEFAULT_DISCLOSURE_TEXT}",
            f"我先说明一下——{DEFAULT_DISCLOSURE_TEXT}",
            f"我先说明一下-{DEFAULT_DISCLOSURE_TEXT}",
            f"稍等：{DEFAULT_DISCLOSURE_TEXT}",
            f"Let me explain: {DEFAULT_DISCLOSURE_TEXT}",
            DEFAULT_DISCLOSURE_TEXT,
            f"我马上回复您。{DEFAULT_DISCLOSURE_TEXT}",
            f"{'好的' * 70}{DEFAULT_DISCLOSURE_TEXT}",
        )
        for invalid_text in truncated_texts:
            with self.subTest(invalid_text=invalid_text[:24]):
                rejected = generate_holding_message(
                    default_profile, "synthetic-in", reason_codes, settings,
                    transport=respond(invalid_text),
                )
                self.assertTrue(rejected.valid, rejected.error_code)
                self.assertTrue(rejected.used_fallback)
                self.assertLessEqual(len(rejected.text), 120)
                self.assertIn(DEFAULT_DISCLOSURE_TEXT, rejected.text)
                self.assertIn("我会先核实相关信息，暂不作承诺", rejected.text)
                self.assertNotEqual(rejected.text, invalid_text)

        complete_leadin = f"我先说明一下：我会先核实相关信息，暂不作承诺。{DEFAULT_DISCLOSURE_TEXT}"
        complete_result = generate_holding_message(
            default_profile, "synthetic-in", reason_codes, settings,
            transport=respond(complete_leadin),
        )
        self.assertTrue(complete_result.valid, complete_result.error_code)
        self.assertFalse(complete_result.used_fallback)
        self.assertEqual(complete_result.text, complete_leadin)

    def test_legacy_mapping_uses_standard_disclosure_and_custom_profile_is_preserved(self):
        """旧映射兜底改用明确默认披露，画像自定义披露在草稿追加时原样保留。"""

        from workflows.boss.hr_decision import (
            _append_disclosure,
            _legacy_profile,
            decide_hr_intent,
        )

        legacy = _legacy_profile({"sample_fact": "虚构示例"})
        self.assertEqual(legacy.identity.disclosure, DEFAULT_DISCLOSURE_TEXT)
        custom_disclosure = "由合成自定义助手代为沟通"
        self.assertEqual(
            _append_disclosure("可以进一步沟通。", custom_disclosure),
            f"可以进一步沟通。{custom_disclosure}",
        )

        target = "方便介绍一下相关经历吗？"
        view = ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )
        output = {
            "intent": "interested",
            "response_mode": "draft",
            "sub_intents": [],
            "evidence": [{"message_key": "hr-1", "quote": target}],
            "reply_text": "好的，我可以简单介绍一下。",
            "human_reason": "",
            "human_reason_codes": [],
            "used_fact_keys": [],
            "missing_fact_keys": [],
        }

        def transport(_url, _headers, _body, _timeout):
            """返回固定合规草稿的合成响应。"""

            content = json.dumps(output, ensure_ascii=False)
            envelope = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            return 200, envelope

        result = decide_hr_intent(
            view,
            self._profile(disclosure=custom_disclosure),
            self._settings(),
            disclosure_status="unknown",
            transport=transport,
        )
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(
            result.decision.reply_text,
            f"好的，我可以简单介绍一下。{custom_disclosure}",
        )

    def test_default_disclosure_length_profile_validation_and_single_append(self):
        """新默认披露超过旧 80 字符上限仍通过画像校验，拼接后链接只出现一次。"""

        from workflows.boss.hr_decision import (
            _append_disclosure,
            _legacy_profile,
            decide_hr_intent,
        )

        old_disclosure = "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通"
        self.assertNotEqual(DEFAULT_DISCLOSURE_TEXT, old_disclosure)
        self.assertEqual(len(DEFAULT_DISCLOSURE_TEXT), 83)
        with self.assertRaises(ValidationError):
            ProfileIdentity(
                disclosure="合" * 101,
                first_reply_order="answer_then_disclose",
            )
        self.assertEqual(_legacy_profile({}).identity.disclosure, DEFAULT_DISCLOSURE_TEXT)

        reply = "好的，我可以简单介绍一下。"
        repeated = f"{reply}{DEFAULT_DISCLOSURE_TEXT}"
        appended = _append_disclosure(repeated, DEFAULT_DISCLOSURE_TEXT)
        self.assertEqual(appended, repeated)
        self.assertEqual(
            appended.count("https://github.com/bin448482/job-agent"), 1,
        )

        target = "方便介绍一下相关经历吗？"
        view = ConversationView(
            ref=None,
            messages=(Message(
                message_id="hr-1", direction=MessageDirection.INBOUND,
                type=MessageType.TEXT, content=target, order=0,
            ),),
            read_scope="current_viewport",
            latest_tail_visible=True,
        )
        output = {
            "intent": "interested",
            "response_mode": "draft",
            "sub_intents": [],
            "evidence": [{"message_key": "hr-1", "quote": target}],
            "reply_text": repeated,
            "human_reason": "",
            "human_reason_codes": [],
            "used_fact_keys": [],
            "missing_fact_keys": [],
        }

        def transport(_url, _headers, _body, _timeout):
            """返回已含披露句的合成草稿，验证不会因链接数字触发 grounding 或重复。"""

            content = json.dumps(output, ensure_ascii=False)
            envelope = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")
            return 200, envelope

        result = decide_hr_intent(
            view,
            self._profile(),
            self._settings(),
            disclosure_status="unknown",
            transport=transport,
        )
        self.assertTrue(result.valid, result.error_code)
        self.assertEqual(result.decision.reply_text, repeated)
        self.assertEqual(
            result.decision.reply_text.count("https://github.com/bin448482/job-agent"), 1,
        )


class JobListingAliasTests(unittest.TestCase):
    """列表别名键收敛与招聘者缺失补齐：不误报 ambiguous，也不合并不同招聘者。"""

    def _ctx(self) -> RunContext:
        """建立内存业务库并登记 new_jobs operation 记录。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-job-alias",
                platform="boss",
                workflow_id=records.WORKFLOW_ID,
                started_at="2026-12-11T00:00:00+08:00",
            ))
        return RunContext(
            connection=connection, operation_id="op-job-alias", max_seconds=60)

    def _summary(self, recruiter):
        """构造一个列表摘要替身，身份字段除招聘者外固定。"""

        return SimpleNamespace(
            ref=SimpleNamespace(
                title="合成职位", company="合成公司",
                recruiter=recruiter, stable_id=None),
            salary="10-15K", location="深圳",
        )

    def _seed_job(
        self,
        ctx: RunContext,
        *,
        dedupe_key: str,
        recruiter,
        title: str = "合成职位",
        company: str = "合成公司",
    ) -> int:
        """直接写入指定身份字段的职位种子行。"""

        with transaction(ctx.connection):
            return int(insert_model(ctx.connection, Job(
                dedupe_key=dedupe_key,
                platform="boss",
                title=title,
                company=company,
                recruiter=recruiter,
                first_seen_at="2026-12-11T00:00:00+08:00",
                last_seen_at="2026-12-11T00:00:00+08:00",
            )))

    def _seed_alias(
        self,
        ctx: RunContext,
        *,
        alias_key: str,
        job_id: int,
        title: str = "合成职位",
        company: str = "合成公司",
    ) -> None:
        """直接写入指向种子职位的列表别名行。"""

        with transaction(ctx.connection):
            insert_model(ctx.connection, JobListingAlias(
                alias_key=alias_key,
                listing_title=title,
                listing_company=company,
                platform="boss",
                job_id=job_id,
                created_at="2026-12-11T00:00:00+08:00",
                updated_at="2026-12-11T00:00:00+08:00",
            ))

    def test_recruiter_filled_after_detail_reuses_single_alias_row(self):
        """首次招聘者缺失、详情回填后再保存，只保留一行且键迁移为有值版本。"""

        ctx = self._ctx()
        job_id, inserted = records.save_job_discovery(ctx, self._summary(None), {})
        self.assertTrue(inserted)
        # 详情保存会把招聘者写回职位行（save_job_detail 的合同），此处等价回填。
        with transaction(ctx.connection):
            ctx.connection.execute(
                "UPDATE jobs SET recruiter = '合成招聘者' WHERE id = ?", (job_id,))

        again, inserted_again = records.save_job_discovery(
            ctx, self._summary("合成招聘者"), {})
        self.assertEqual(again, job_id)
        self.assertFalse(inserted_again)

        aliases = ctx.connection.execute(
            "SELECT alias_key FROM job_listing_aliases WHERE job_id = ?", (job_id,)
        ).fetchall()
        self.assertEqual(len(aliases), 1)
        expected_key = records._listing_alias_key(
            records._identity_payload(self._summary("合成招聘者")), None)
        none_key = records._listing_alias_key(
            records._identity_payload(self._summary(None)), None)
        self.assertEqual(aliases[0]["alias_key"], expected_key)
        self.assertNotEqual(aliases[0]["alias_key"], none_key)
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM job_discoveries").fetchone()[0], 1)

    def test_stable_job_id_reuses_dedupe_key_without_dead_column(self):
        """平台稳定 ID 继续通过既有 dedupe_key 定位，不依赖已删除列。"""

        ctx = self._ctx()
        first_summary = self._summary("合成招聘者")
        first_summary.ref.stable_id = "platform-id-1"
        job_id, inserted = records.save_job_discovery(ctx, first_summary, {})
        self.assertTrue(inserted)

        changed_summary = self._summary("合成招聘者")
        changed_summary.ref.stable_id = "platform-id-1"
        changed_summary.ref.title = "更新后的展示职位"
        resolved_id, inserted_again = records.save_job_discovery(ctx, changed_summary, {})

        self.assertEqual(resolved_id, job_id)
        self.assertFalse(inserted_again)
        self.assertEqual(ctx.connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(ctx.connection.execute(
            "SELECT dedupe_key FROM jobs WHERE id = ?", (job_id,),
        ).fetchone()[0], "boss:platform:platform-id-1")

    def test_unique_alias_with_missing_recruiter_matches_and_fills_recruiter(self):
        """唯一 title+company 别名对应职位 recruiter 为空时，当前招聘者补齐并复用职位。"""

        ctx = self._ctx()
        job_id, inserted = records.save_job_discovery(ctx, self._summary(None), {})
        self.assertTrue(inserted)
        resolved_id, inserted_again = records.save_job_discovery(
            ctx, self._summary("合成招聘者"), {})
        self.assertEqual(resolved_id, job_id)
        self.assertFalse(inserted_again)
        self.assertEqual(ctx.connection.execute(
            "SELECT recruiter FROM jobs WHERE id = ?", (job_id,),
        ).fetchone()[0], "合成招聘者")
        aliases = ctx.connection.execute(
            "SELECT alias_key FROM job_listing_aliases WHERE job_id = ?", (job_id,),
        ).fetchall()
        self.assertEqual(len(aliases), 1)
        self.assertEqual(
            aliases[0]["alias_key"],
            records._listing_alias_key(
                records._identity_payload(self._summary("合成招聘者")), None),
        )
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM job_discoveries").fetchone()[0], 1)
        again_id, again_inserted = records.save_job_discovery(
            ctx, self._summary("合成招聘者"), {})
        self.assertEqual(again_id, job_id)
        self.assertFalse(again_inserted)

    def test_unique_job_fallback_without_stable_id_fills_missing_recruiter(self):
        """无别名且无稳定 ID 时，唯一同 title+company 职位 recruiter 为空也可补齐复用。"""

        ctx = self._ctx()
        job_id = self._seed_job(
            ctx, dedupe_key="boss:identity:synthetic-fallback", recruiter=None)
        resolved_id, inserted_again = records.save_job_discovery(
            ctx, self._summary("合成招聘者"), {})
        self.assertEqual(resolved_id, job_id)
        self.assertFalse(inserted_again)
        self.assertEqual(ctx.connection.execute(
            "SELECT recruiter FROM jobs WHERE id = ?", (job_id,),
        ).fetchone()[0], "合成招聘者")
        self.assertEqual(ctx.connection.execute(
            "SELECT COUNT(*) FROM job_listing_aliases WHERE job_id = ?", (job_id,),
        ).fetchone()[0], 1)
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM job_discoveries").fetchone()[0], 1)

    def test_stable_id_job_with_missing_recruiter_fills_recruiter(self):
        """平台稳定 ID 命中已存职位且历史 recruiter 为空时，补齐当前招聘者。"""

        ctx = self._ctx()
        job_id = self._seed_job(
            ctx, dedupe_key="boss:platform:synthetic-stable-fill", recruiter=None)
        summary = self._summary("合成招聘者")
        summary.ref.stable_id = "synthetic-stable-fill"
        resolved_id, inserted_again = records.save_job_discovery(ctx, summary, {})
        self.assertEqual(resolved_id, job_id)
        self.assertFalse(inserted_again)
        self.assertEqual(ctx.connection.execute(
            "SELECT recruiter FROM jobs WHERE id = ?", (job_id,),
        ).fetchone()[0], "合成招聘者")
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)

    def test_multiple_candidates_or_missing_recruiter_conflict_remain_ambiguous(self):
        """多个同 title+company 候选含空招聘者冲突或均缺失时保持 ambiguous 零写入。"""

        cases = (
            ("alias_two_missing", True, None, None),
            ("alias_missing_and_other", True, None, "合成招聘者乙"),
            ("fallback_two_missing", False, None, None),
            ("fallback_missing_and_other", False, None, "合成招聘者乙"),
        )
        for name, with_alias, first_recruiter, second_recruiter in cases:
            with self.subTest(name):
                ctx = self._ctx()
                first_id = self._seed_job(
                    ctx, dedupe_key=f"boss:identity:{name}:1", recruiter=first_recruiter)
                second_id = self._seed_job(
                    ctx, dedupe_key=f"boss:identity:{name}:2", recruiter=second_recruiter)
                if with_alias:
                    self._seed_alias(
                        ctx, alias_key=f"synthetic-{name}-alias-1", job_id=first_id)
                    self._seed_alias(
                        ctx, alias_key=f"synthetic-{name}-alias-2", job_id=second_id)
                with self.assertRaises(records.RecordError) as caught:
                    records.save_job_discovery(ctx, self._summary("合成招聘者甲"), {})
                self.assertEqual(caught.exception.reason, "job_identity_ambiguous")
                self.assertEqual(
                    ctx.connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 2)
                self.assertEqual(ctx.connection.execute(
                    "SELECT COUNT(*) FROM job_discoveries").fetchone()[0], 0)
                rows = ctx.connection.execute(
                    "SELECT id, recruiter FROM jobs ORDER BY id").fetchall()
                self.assertEqual(
                    [(row["id"], row["recruiter"]) for row in rows],
                    [(first_id, first_recruiter), (second_id, second_recruiter)],
                )

    def test_nonempty_recruiter_conflicts_are_rejected_or_kept_separate(self):
        """已存非空招聘者与当前不一致时拒绝 stable_id 合并，别名路径也不错误合并。"""

        ctx = self._ctx()
        job_id = self._seed_job(
            ctx, dedupe_key="boss:platform:synthetic-stable-mismatch",
            recruiter="合成招聘者甲")
        summary = self._summary("合成招聘者乙")
        summary.ref.stable_id = "synthetic-stable-mismatch"
        with self.assertRaises(records.RecordError) as caught:
            records.save_job_discovery(ctx, summary, {})
        self.assertEqual(caught.exception.reason, "job_recruiter_mismatch")
        self.assertEqual(ctx.connection.execute(
            "SELECT recruiter FROM jobs WHERE id = ?", (job_id,),
        ).fetchone()[0], "合成招聘者甲")
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM job_listing_aliases").fetchone()[0], 0)
        self.assertEqual(
            ctx.connection.execute("SELECT COUNT(*) FROM job_discoveries").fetchone()[0], 0)

        alias_ctx = self._ctx()
        first_id, inserted = records.save_job_discovery(
            alias_ctx, self._summary("合成招聘者甲"), {})
        self.assertTrue(inserted)
        second_id, second_inserted = records.save_job_discovery(
            alias_ctx, self._summary("合成招聘者乙"), {})
        self.assertNotEqual(second_id, first_id)
        self.assertTrue(second_inserted)
        rows = alias_ctx.connection.execute(
            "SELECT id, recruiter FROM jobs ORDER BY id").fetchall()
        self.assertEqual(
            [(row["id"], row["recruiter"]) for row in rows],
            [(first_id, "合成招聘者甲"), (second_id, "合成招聘者乙")],
        )
