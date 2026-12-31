"""验证未读采集入口、目标图启动与回复节点执行。"""

import json
import re
import tempfile
import unittest
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch
from pathlib import Path
from actions.boss import (
    ANTI_FRAUD_VISUAL_CANDIDATE_ID,
    BossActionError,
    BossActions,
    DialogAcknowledgmentResult,
    ListPage,
    PageKind,
    PageState,
    RecoveryEvidence,
    dialog_candidates,
)
from actions.boss.messages import chat as messages_chat
from actions.device.trace import TraceContext
from tests.support.fakes import SnapshotDevice
from tests.test_boss_messages.helpers import _blank_screen_png, _messages_xml
from actions.boss.messages import (
    ConversationKind,
    ConversationRef,
    ConversationSummary,
    ConversationView,
    Message,
    MessageDirection,
    MessageType,
)
from config.settings import Settings
from database.models import HRConversation, HRMessage, OperationRecord
from database.queries import insert_model, open_db, transaction
from tests.support.database import initialized_db
from llm.schemas import Profile, ProfileFact, ProfileIdentity, ProfileSource
from workflows import records
from workflows.boss.hr_decision import decide_hr_intent
from workflows.boss import unread_capture, unread_graph
from workflows.boss.unread import (
    helpers as unread_helpers,
    nodes_actions as unread_nodes_actions,
    nodes_capture as unread_nodes_capture,
    nodes_exit as unread_nodes_exit,
)
from workflows.boss.unread_capture import _target_message_key
from workflows.boss import unread_recovery
from workflows.boss.unread_recovery import UnreadRecovery
from workflows.context import RunContext
from tests.test_workflows.workflow_test_helpers import (
    DEFAULT_DISCLOSURE_TEXT,
    DEFAULT_GREETING_TEXT,
    _message,
    _system_notice,
    _view,
    _visual_result,
    _fake_frame,
    _visual_runtime,
)


class UnreadReplyEntryTests(unittest.TestCase):
    """单会话回复入口：定位/打开/读取、决策、视觉审核、发送一次与幂等审计。"""

    DISCLOSURE = DEFAULT_DISCLOSURE_TEXT
    CONVERSATION_KEY = "boss:contact:synthetic"
    CONTACT = "合成联系人"
    COMPANY = "合成公司"

    def _profile(self) -> Profile:
        """构造不含个人事实、披露文案固定的合成画像。"""

        return Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure=self.DISCLOSURE, first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            facts=[],
        )

    def _ctx(self, operation_id: str = "op-unread-reply") -> RunContext:
        """建立内存业务库并登记目标会话行，返回运行上下文。"""


        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name=self.CONTACT, company=self.COMPANY, position="合成职位",
            ))
        return RunContext(connection=connection, operation_id=operation_id, max_seconds=120)

    def _ref(self) -> ConversationRef:
        """目标会话列表引用：公司+联系人身份。"""

        return ConversationRef(contact=self.CONTACT, company=self.COMPANY)

    def test_saved_target_ref_comes_from_business_conversation(self):
        """目标模式通过已保存会话键取回定位引用，不依赖设备列表行。"""

        ref = unread_capture.load_saved_conversation_ref(
            self._ctx().connection, self.CONVERSATION_KEY,
        )

        self.assertEqual(ref, ConversationRef(
            contact=self.CONTACT, company=self.COMPANY, job="合成职位",
        ))

    def test_already_answered_reconcile_closes_followup_and_scan_predicate(self):
        """已存出站对账关闭待办；预览仍是最后出站时去重命中，预览变化不命中。"""

        from database.queries import boss_conversation_key
        from workflows.boss.unread_messages import _task_record

        key = boss_conversation_key(self.COMPANY, self.CONTACT)
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ctx = RunContext(connection=connection, operation_id="op-reconcile", max_seconds=120)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name=self.CONTACT,
                company=self.COMPANY, position="合成职位"))
            insert_model(connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID, started_at="2026-12-11T10:00:00+08:00"))
            insert_model(connection, HRMessage(
                message_key="synthetic-in", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成入站问题",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-11T10:00:00+08:00"))
            insert_model(connection, HRMessage(
                message_key="synthetic-out", conversation_key=key, platform="boss",
                direction="outbound", message_type="text", content="合成回复预览",
                observed_at="2026-12-11T10:01:00+08:00"))
        task = _task_record(
            "synthetic-in", "合成入站问题",
            {"intent": "interested", "human_reason_codes": ["other_review_required"]}, None)
        records.save_hr_followup(ctx, "synthetic-in", task)

        outbound = records.latest_outbound_for_message(connection, "synthetic-in")
        self.assertEqual(outbound["message_key"], "synthetic-out")
        closed = records.reconcile_pending_followups_after_outbound(
            ctx, conversation_key=key, outbound_message_key="synthetic-out",
            outbound_observed_at="2026-12-11T10:01:00+08:00")
        self.assertEqual(closed, 1)
        self.assertEqual(records.pending_hr_followup_count(connection), 0)
        ref = ConversationRef(
            contact=self.CONTACT, company=self.COMPANY,
            message_id=sha256("合成回复预览".encode("utf-8")).hexdigest())
        self.assertTrue(records.conversation_already_answered(connection, ref))
        changed = ConversationRef(
            contact=self.CONTACT, company=self.COMPANY,
            message_id=sha256("合成新消息".encode("utf-8")).hexdigest())
        self.assertFalse(records.conversation_already_answered(connection, changed))

        self.assertTrue(records.conversation_last_message_answered(connection, key))
        with transaction(connection):
            insert_model(connection, HRMessage(
                message_key="synthetic-in-2", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成后续追问",
                classification="unread_hr_evidence_v1",
                observed_at="2026-12-11T10:05:00+08:00"))
        self.assertFalse(records.conversation_last_message_answered(connection, key))

    def _capture_fixture(self, kind):
        """建立内存库、已读目标和可追踪调用顺序的合成页面动作。"""

        ctx = self._ctx()
        with transaction(ctx.connection):
            insert_model(ctx.connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-11T00:00:00+08:00",
            ))
        row = ConversationSummary(ref=self._ref(), kind=ConversationKind.HR, unread=False)
        view = replace(_view([]), ref=row.ref)
        actions = MagicMock()
        actions.inspect_page.return_value = PageState(kind=kind)
        actions.open_conversation.return_value = view
        actions.read_conversation.return_value = view
        return ctx, row, view, actions

    def test_target_capture_reads_matching_open_chat_without_navigation(self):
        """目标聊天已经打开时只读一次，身份核验仍传入目标引用。"""

        ctx, row, view, actions = self._capture_fixture(PageKind.CHAT)

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, allow_read=True, include_history=False,
        )

        self.assertIs(opened["view"], view)
        actions.inspect_page.assert_called_once()
        actions.read_conversation.assert_called_once_with(
            expected_ref=row.ref, timeout_s=unittest.mock.ANY,
        )
        actions.open_conversation.assert_not_called()
        actions.return_to.assert_not_called()
        actions.scroll_conversation.assert_not_called()

    def test_target_capture_reopens_from_messages_after_chat_identity_failure(self):
        """身份不可读/不一致时退回普通读取；页面类可回退错误仍先返回列表再打开。"""

        for reason in (
            "unsupported_page", "invalid_page",
        ):
            with self.subTest(reason=reason):
                ctx, row, view, actions = self._capture_fixture(PageKind.CHAT)
                actions.read_conversation.side_effect = [BossActionError(
                    reason=reason, page=PageState(kind=PageKind.CHAT), trace_id=None,
                    operation_id=ctx.operation_id, effect_may_have_occurred=False,
                ), view]

                opened = unread_capture.begin_capture_unread(
                    ctx, actions, row, allow_read=True, include_history=False,
                )

                self.assertIs(opened["view"], view)
                self.assertEqual(actions.mock_calls, [
                    call.inspect_page(timeout_s=unittest.mock.ANY),
                    call.read_conversation(expected_ref=row.ref, timeout_s=unittest.mock.ANY),
                    call.return_to("messages", timeout_s=unittest.mock.ANY),
                    call.open_conversation(row.ref, timeout_s=unittest.mock.ANY),
                ])

    def test_target_capture_continues_without_identity_when_header_unreadable(self):
        """聊天头身份不可读或与列表不一致时不拦截该会话，直接按普通读取继续处理。"""

        for reason in ("identity_unavailable", "identity_mismatch"):
            with self.subTest(reason=reason):
                ctx, row, view, actions = self._capture_fixture(PageKind.CHAT)
                actions.read_conversation.side_effect = [BossActionError(
                    reason=reason, page=PageState(kind=PageKind.CHAT), trace_id=None,
                    operation_id=ctx.operation_id, effect_may_have_occurred=False,
                ), view]

                opened = unread_capture.begin_capture_unread(
                    ctx, actions, row, allow_read=True, include_history=False,
                )

                self.assertIs(opened["view"], view)
                actions.return_to.assert_not_called()
                actions.open_conversation.assert_not_called()
                self.assertEqual(actions.read_conversation.call_count, 2)

    def test_target_capture_does_not_reopen_after_read_error_with_possible_effect(self):
        """读取错误可能已产生副作用时原样上抛，不返回列表或重开。"""

        ctx, row, _, actions = self._capture_fixture(PageKind.CHAT)
        error = BossActionError(
            reason="unsupported_page", page=PageState(kind=PageKind.MESSAGES),
            trace_id=None, operation_id=ctx.operation_id,
            effect_may_have_occurred=True,
        )
        actions.read_conversation.side_effect = error

        with self.assertRaises(BossActionError) as raised:
            unread_capture.begin_capture_unread(
                ctx, actions, row, allow_read=True, include_history=False,
            )

        self.assertIs(raised.exception, error)
        actions.read_conversation.assert_called_once()
        actions.return_to.assert_not_called()
        actions.open_conversation.assert_not_called()

    def test_target_capture_navigates_from_non_list_page_before_open(self):
        """BOSS 恢复到职位等非列表页时，先进入消息列表再打开目标会话。"""

        ctx, row, view, actions = self._capture_fixture(PageKind.JOBS)
        actions.open_messages.return_value = PageState(kind=PageKind.MESSAGES)

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, allow_read=True, include_history=False,
        )

        self.assertIs(opened["view"], view)
        self.assertEqual(actions.mock_calls, [
            call.inspect_page(timeout_s=unittest.mock.ANY),
            call.open_messages(timeout_s=unittest.mock.ANY),
            call.open_conversation(row.ref, timeout_s=unittest.mock.ANY),
        ])

    def test_target_capture_pauses_when_messages_navigation_unconfirmed(self):
        """导航后仍不在消息列表时以稳定原因暂停，不继续打开会话。"""

        ctx, row, _, actions = self._capture_fixture(PageKind.JOBS)
        actions.open_messages.return_value = PageState(kind=PageKind.CHAT)

        with self.assertRaises(records.RecordError) as raised:
            unread_capture.begin_capture_unread(
                ctx, actions, row, allow_read=True, include_history=False,
            )

        self.assertEqual(raised.exception.reason, "messages_navigation_unconfirmed")
        actions.open_conversation.assert_not_called()
        actions.read_conversation.assert_not_called()

    def test_target_capture_opens_from_messages_without_extra_navigation(self):
        """当前已是消息列表时不重复导航，保持原打开路径。"""

        ctx, row, view, actions = self._capture_fixture(PageKind.MESSAGES)

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, allow_read=True, include_history=False,
        )

        self.assertIs(opened["view"], view)
        actions.open_messages.assert_not_called()
        actions.return_to.assert_not_called()
        actions.open_conversation.assert_called_once()

    def _capture_node_fixture(self):
        """用内存业务库和合成设备装配正式采集节点，保留真实身份与快照处理。"""

        ctx, row, _, actions = self._capture_fixture(PageKind.CHAT)
        actions.boss_package = "com.hpbr.bosszhipin"
        actions.read_conversation.return_value = replace(_view([
            _message("synthetic-inbound", MessageDirection.INBOUND, "合成问题"),
        ], tail=True, top=True), ref=row.ref)
        runtime = _visual_runtime(actions=actions)
        runtime.ctx = ctx
        runtime.recovery.update(attempts=0, events=[])
        runtime.ui_recovery = SimpleNamespace(
            begin_target=MagicMock(), recovery_inflight=False, action_count=0,
            budget=2, attempts=0, evidence_count=0, evidence_root=Path("synthetic"),
            device_failure_plan=MagicMock(return_value=(None, "recovery_plan_no_action")),
        )
        state = {
            "target_conversation": self.CONVERSATION_KEY,
            "candidate": unread_graph._summary_payload(row),
        }
        return unread_graph._UnreadGraphNodes(runtime), state, actions

    def test_open_capture_success_clears_stale_recovery_and_runs_readonly_branches(self):
        """成功采集清除旧恢复请求；新运行与带旧恢复的状态均进入三路审核。"""

        for stale in (False, True):
            with self.subTest(stale=stale):
                node, state, actions = self._capture_node_fixture()
                if stale:
                    state.update(
                        recover_stage="open_capture", recover_reason="timeout",
                        recover_expected_page="chat", recover_target_stage="open_capture",
                        recover_device_failure={"stage": "open_capture", "reason": "timeout"},
                        top_actions_settled=True,
                    )
                with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
                    state.update(node.open_capture(state))

                self.assertEqual(state["capture_result"], "performed")
                self.assertIs(state["top_actions_settled"], False)
                self.assertEqual(unread_graph._route_after_capture(state), [
                    "review_context_frame", "infer_hr_intent", "review_top_entries_parallel",
                ])
                for field in ("recover_stage", "recover_reason", "recover_expected_page",
                              "recover_target_stage", "recover_device_failure"):
                    self.assertIsNone(state.get(field))
                self.assertEqual(node.review_context_frame(state)["capture_review_result"]["status"], "ok")
                with patch.object(node, "_decision_result", return_value={"status": "ok"}) as decide:
                    self.assertEqual(node.infer_hr_intent(state)["hr_decision_result"]["status"], "ok")
                decide.assert_called_once()
                self.assertIn("top_entry_parallel_deferred", node.review_top_entries_parallel(state))
                self.assertEqual(node.r.ui_recovery.attempts, 0)
                actions.capture_recovery_evidence.assert_not_called()
                actions.open_conversation.assert_not_called()
                actions.return_to.assert_not_called()

    def test_open_capture_reuses_chat_open_frame_once_and_keeps_fallback_skip(self):
        """打开会话与采集上下文共用同一帧，fallback 跳过正常且证据引用稳定。"""

        node, state, _actions = self._capture_node_fixture()
        frame = _fake_frame(reference="shared-frame")
        with patch.object(
                unread_nodes_actions, "capture_frame",
                return_value=frame) as capture_frame:
            state.update(node.open_capture(state))

        self.assertEqual(state["stage"], "target_captured")
        self.assertEqual(state["capture_frame_ref"], "shared-frame")
        self.assertEqual(capture_frame.call_count, 1)
        self.assertTrue(
            node.review_context_frame(state)["capture_review_result"]["skipped"]
        )
        self.assertEqual(node.r.counts["visual_review_skipped"], 2)
        self.assertNotIn(frame.ui_xml, json.dumps(state))
        self.assertNotIn(frame.ui_xml, str(node.r.checkpoint))

    def test_confirm_capture_reuses_review_open_frame_once(self):
        """续接路径的采集上下文审核复用打开会话审核的同一帧。"""

        runtime = _visual_runtime(mode="always")
        node = unread_graph._UnreadGraphNodes(runtime)
        frame = _fake_frame(kind=PageKind.DIALOG, verified=True, reference="open-frame")
        ref = ConversationRef(contact="合成联系人", company="合成公司")
        captured_frames = []

        def record_review(**kwargs):
            captured_frames.append(kwargs["frames"][0])
            return _visual_result(route="proceed")

        with patch.object(node, "_capture", return_value=frame) as capture, \
                patch.object(unread_nodes_actions, "review_stage", record_review), \
                patch.object(unread_graph.records, "save_visual_review", return_value=1):
            self.assertIsNone(
                node._review_open({}, ref, "conv-shared", "resume_pending"))
            result = node._confirm_capture(
                {}, ref, "conv-shared", "resume_pending", {"result": "performed"})

        self.assertEqual(result, {"stage": "resume_pending"})
        self.assertEqual(capture.call_count, 1)
        self.assertEqual(len(captured_frames), 2)
        self.assertIs(captured_frames[0], frame)
        self.assertIs(captured_frames[1], frame)

    def test_target_open_capture_page_errors_skip_device_recovery(self):
        """目标模式最终遇到页面状态错误时暂停，不请求设备恢复。"""

        for reason in ("unsupported_page", "invalid_page"):
            with self.subTest(reason=reason):
                node, state, _ = self._capture_node_fixture()
                error = BossActionError(
                    reason=reason, page=PageState(kind=PageKind.MESSAGES),
                    trace_id=None, operation_id=node.r.ctx.operation_id,
                    effect_may_have_occurred=False,
                )
                with patch.object(unread_nodes_capture, "begin_capture_unread", side_effect=error):
                    with patch.object(node, "_request_device_recovery") as device_recovery:
                        result = node.open_capture(state)

                self.assertEqual(result["reason"], reason)
                self.assertEqual(result["stage"], "open_capture")
                device_recovery.assert_not_called()

    def test_target_open_capture_page_switch_reopens_and_continues(self):
        """聊天读取遇到无副作用页面切换时重开目标并继续采集节点。"""

        node, state, actions = self._capture_node_fixture()
        ref = unread_graph._summary_from_payload(state["candidate"]).ref
        view = actions.read_conversation.return_value
        # 打开动作返回已核验视口，节点直接复用它，不再二次读取聊天页。
        actions.open_conversation.return_value = view
        actions.read_conversation.side_effect = [BossActionError(
            reason="unsupported_page", page=PageState(kind=PageKind.MESSAGES),
            trace_id=None, operation_id=node.r.ctx.operation_id,
            effect_may_have_occurred=False,
        )]

        with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
            result = node.open_capture(state)

        self.assertEqual(result["stage"], "target_captured")
        self.assertEqual(result["capture_result"], "performed")
        device_calls = [
            entry for entry in actions.mock_calls
            if entry[0] in {
                "inspect_page", "read_conversation", "return_to", "open_conversation",
            }
        ]
        self.assertEqual(device_calls, [
            call.inspect_page(timeout_s=unittest.mock.ANY),
            call.read_conversation(expected_ref=ref, timeout_s=unittest.mock.ANY),
            call.return_to("messages", timeout_s=unittest.mock.ANY),
            call.open_conversation(ref, timeout_s=unittest.mock.ANY),
        ])
        node.r.ui_recovery.device_failure_plan.assert_not_called()

    def test_open_capture_passes_scan_listing_and_falls_back_when_missing(self):
        """扫描句柄有效时透传列表打开；缺失或类型不符时回退完整读取。"""

        for case in ("present", "absent", "wrong_type"):
            with self.subTest(case=case):
                node, state, actions = self._capture_node_fixture()
                state.pop("target_conversation")
                state["candidate"]["unread"] = True
                ref = unread_graph._summary_from_payload(state["candidate"]).ref
                listing = ListPage(
                    items=(), page=PageState(PageKind.MESSAGES),
                    filter_active=True, ui_xml="<synthetic-private-list/>",
                )
                if case == "present":
                    state["candidate_listing_handle"] = node.r.put_scratch(listing)
                elif case == "wrong_type":
                    state["candidate_listing_handle"] = node.r.put_scratch("not a listing")
                view = replace(_view([
                    _message("synthetic-inbound", MessageDirection.INBOUND, "合成问题"),
                ], tail=True, top=True), ref=ref)
                actions.open_conversation.return_value = view
                with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
                    result = node.open_capture(state)

                self.assertEqual(result["stage"], "target_captured")
                self.assertEqual(result["capture_result"], "performed")
                self.assertIsNone(result.get("candidate_listing_handle"))
                if case == "present":
                    self.assertIs(actions.open_conversation.call_args.kwargs["listing"], listing)
                else:
                    self.assertNotIn("listing", actions.open_conversation.call_args.kwargs)
                # 打开返回视口被复用，未再追加一次聊天读取。
                actions.read_conversation.assert_not_called()

    def test_capture_review_hold_continues_without_committing_messages(self):
        """采集审核 hold 先记审核审计再保留 pending，既不恢复也不提交正式消息。"""

        node, state, actions = self._capture_node_fixture()
        with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
            state.update(node.open_capture(state))
        node.r.settings = replace(node.r.settings, visual_review_mode="always")
        node.r.visual.load_frame = MagicMock(return_value=_fake_frame())
        with patch.object(node, "_review_readonly", return_value=("review-ref", _visual_result("hold"))), \
                patch.object(node, "_review_payload", return_value={"route": "hold"}):
            state.update(node.review_context_frame(state))
        state.update(node.merge_conversation_results(state))
        self.assertEqual(unread_graph._route_after_merge(state), "audit_capture_failure")
        with patch.object(node, "_save_review", return_value=True) as save:
            state.update(node.audit_capture_failure(state))
        save.assert_called_once()
        self.assertEqual(state["reason"], "capture_visual_not_confirmed")
        self.assertTrue(state["preserve_pending"])
        self.assertEqual(unread_graph._route_after_serial_intent(state), "finish_conversation")
        self.assertIsNone(state.get("recover_stage"))
        actions.capture_recovery_evidence.assert_not_called()
        self.assertEqual(node.r.ctx.connection.execute("SELECT COUNT(*) FROM hr_messages").fetchone()[0], 0)

    def test_capture_needs_review_records_discovery_and_returns_to_scan(self):
        """无文本入站的 needs_review 采集记 needs_review 并回列表继续扫描，不整批收尾。"""

        node, state, actions = self._capture_node_fixture()
        state.pop("target_conversation")
        state["candidate"]["unread"] = True
        ref = unread_graph._summary_from_payload(state["candidate"]).ref
        view = replace(_view([
            _message("synthetic-out", MessageDirection.OUTBOUND, "合成出站"),
            _system_notice("合成系统提示"),
        ], tail=True, top=True), ref=ref)
        actions.open_conversation.return_value = view
        actions.read_conversation.return_value = view
        with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
            state.update(node.open_capture(state))
        self.assertEqual(state["capture_result"], "needs_review")
        self.assertEqual(node.r.ctx.connection.execute(
            "SELECT COUNT(*) FROM hr_messages").fetchone()[0], 0)
        state["capture_review_result"] = {
            "status": "ok", "route": "proceed", "reason": None, "skipped": True,
        }
        state.update(node.persist_conversation_results(state))
        self.assertEqual(state["pending_finish_result"], "needs_review")
        self.assertEqual(unread_graph._route_after_persist(state), "finish_conversation")
        state.update(node.finish_conversation(state))
        self.assertEqual(state["stage"], "conversation_finished")
        self.assertIn(unread_graph._identity_key(ref), state["handled"])
        self.assertEqual(unread_graph._route_after_finish(state), "return_list")
        row = node.r.ctx.connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions"
            " WHERE decision_type = 'unread_discovery'"
        ).fetchone()
        self.assertEqual(row["action_result"], "needs_review")
        payload = json.loads(row["decision_value"])
        self.assertEqual(payload["state"], "needs_review")
        self.assertEqual(payload["conversation_key"], self.CONVERSATION_KEY)
        self.assertIn("capture_key", payload)
        review_row = node.r.ctx.connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions"
            " WHERE decision_type = 'unread_review'"
        ).fetchone()
        self.assertIsNotNone(review_row)
        self.assertEqual(review_row["action_result"], "pending")
        review_payload = json.loads(review_row["decision_value"])
        self.assertEqual(review_payload["kind"], "capture_needs_review")
        self.assertEqual(review_payload["category"], "B")
        self.assertNotIn(self.CONVERSATION_KEY, review_row["decision_value"])

    def test_preserve_pending_records_review_item(self):
        """审核 hold 的 preserve_pending 分支写入持久 unread_review 待审核项。"""

        node, state, actions = self._capture_node_fixture()
        with patch.object(unread_nodes_actions, "capture_frame", return_value=_fake_frame()):
            state.update(node.open_capture(state))
        state.update({
            "preserve_pending": True,
            "reason": "capture_visual_not_confirmed",
            "handled": [],
            "pending_finish_result": "needs_review",
        })
        state.update(node.finish_conversation(state))
        self.assertEqual(state["stage"], "conversation_review_pending")
        row = node.r.ctx.connection.execute(
            "SELECT action_result, decision_value FROM workflow_decisions"
            " WHERE decision_type = 'unread_review'"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["action_result"], "pending")
        payload = json.loads(row["decision_value"])
        self.assertEqual(payload["kind"], "capture_review_pending")
        self.assertEqual(payload["reason"], "capture_visual_not_confirmed")
        self.assertEqual(payload["category"], "B")
        self.assertNotIn(self.CONVERSATION_KEY, row["decision_value"])

    def test_capture_device_failure_still_requests_bounded_recovery(self):
        """确定无副作用的读取错误仍请求受限恢复，unknown/身份错误保持暂停。"""

        for reason, effect, eligible in (
            ("timeout", False, True), ("timeout", True, False),
            ("identity_mismatch", True, False), ("device_busy", False, False),
        ):
            with self.subTest(reason=reason, effect=effect):
                node, state, actions = self._capture_node_fixture()
                actions.read_conversation.side_effect = BossActionError(
                    reason=reason, page=PageState(kind=PageKind.CHAT), trace_id=None,
                    operation_id=node.r.ctx.operation_id, effect_may_have_occurred=effect,
                )
                state.update(node.open_capture(state))
                if eligible:
                    self.assertEqual(unread_graph._route_after_capture(state), "recover")
                    self.assertEqual(state["recover_stage"], "open_capture")
                    self.assertEqual(state["recover_reason"], "timeout")
                    actions.capture_recovery_evidence.return_value = SimpleNamespace(
                        page=PageState(kind=PageKind.CHAT),
                    )
                    with patch.object(unread_nodes_exit, "save_evidence", return_value="synthetic-ref"):
                        state.update(node.recover(state))
                    self.assertEqual(state["reason"], "recovery_plan_no_action")
                    self.assertEqual(node.r.ui_recovery.attempts, 1)
                    node.r.ui_recovery.device_failure_plan.assert_called_once()
                    result = unread_graph._result_payload(
                        node.r, state, resumed=False, created=True,
                        checkpoint_file=Path("synthetic.sqlite3"),
                    )
                    self.assertEqual(
                        (result["recover_stage"], result["recovery_reason"], result["recovery_attempts"]),
                        ("open_capture", "timeout", 1),
                    )
                else:
                    self.assertEqual(unread_graph._route_after_capture(state), "finalize")
                    self.assertIsNone(state.get("recover_stage"))
                    actions.capture_recovery_evidence.assert_not_called()
                actions.send_text.assert_not_called()
                actions.delete_conversation.assert_not_called()

    def test_target_capture_opens_from_messages(self):
        """目标模式位于消息列表时打开目标并复用已核验的会话视口。"""

        ctx, row, view, actions = self._capture_fixture(PageKind.MESSAGES)

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, allow_read=True, include_history=False,
        )

        self.assertIs(opened["view"], view)
        self.assertEqual(actions.mock_calls, [
            call.inspect_page(timeout_s=unittest.mock.ANY),
            call.open_conversation(row.ref, timeout_s=unittest.mock.ANY),
        ])

    def test_target_capture_dialog_uses_existing_recovery(self):
        """弹窗仍交给已有打开恢复步骤，恢复成功后只读目标聊天。"""

        ctx, row, view, actions = self._capture_fixture(PageKind.DIALOG)
        actions.open_conversation.side_effect = BossActionError(
            reason="dialog_present", page=PageState(kind=PageKind.DIALOG), trace_id=None,
            operation_id=ctx.operation_id, effect_may_have_occurred=False,
        )
        recovery = MagicMock()
        recovery.recover.return_value = SimpleNamespace(
            recovered=True, page=PageState(kind=PageKind.CHAT),
        )

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, recovery=recovery, allow_read=True, include_history=False,
        )

        self.assertIs(opened["view"], view)
        actions.open_conversation.assert_called_once_with(row.ref, timeout_s=unittest.mock.ANY)
        recovery.recover.assert_called_once_with(
            expected_page=PageKind.CHAT, target=row.ref,
            stage="capture_open", reason="dialog_present",
        )
        # 恢复后动作层只读一次目标聊天，返回视口即被采集复用，不再二次读取。
        self.assertEqual(actions.read_conversation.call_args_list, [
            call(expected_ref=row.ref, timeout_s=unittest.mock.ANY),
        ])
        actions.return_to.assert_not_called()

    def test_batch_capture_always_opens_without_target_page_probe(self):
        """批量模式在聊天或列表起点均先打开并复用返回视口，不再二次读取。"""

        for kind in (PageKind.CHAT, PageKind.MESSAGES):
            with self.subTest(kind=kind):
                ctx, row, view, actions = self._capture_fixture(kind)
                row = replace(row, unread=True)

                opened = unread_capture.begin_capture_unread(
                    ctx, actions, row, allow_read=False, include_history=False,
                )

                self.assertIs(opened["view"], view)
                self.assertEqual(actions.mock_calls, [
                    call.open_conversation(row.ref, timeout_s=unittest.mock.ANY),
                ])
                actions.read_conversation.assert_not_called()

    def test_target_capture_does_not_retry_other_or_unknown_read_errors(self):
        """非身份读取错误和未知结果原样抛出，不返回列表或重开会话。"""

        for reason, effect in (
            ("read_failed", False), ("timeout", True),
            ("identity_mismatch", True), ("identity_unavailable", True),
        ):
            with self.subTest(reason=reason, effect=effect):
                ctx, row, _, actions = self._capture_fixture(PageKind.CHAT)
                error = BossActionError(
                    reason=reason, page=PageState(kind=PageKind.CHAT), trace_id=None,
                    operation_id=ctx.operation_id, effect_may_have_occurred=effect,
                )
                actions.read_conversation.side_effect = error

                with self.assertRaises(BossActionError) as raised:
                    unread_capture.begin_capture_unread(
                        ctx, actions, row, allow_read=True, include_history=False,
                    )

                self.assertIs(raised.exception, error)
                actions.read_conversation.assert_called_once()
                actions.return_to.assert_not_called()
                actions.open_conversation.assert_not_called()

    def test_target_summary_keeps_read_state_and_routes_around_list_scan(self):
        """显式目标保留已读状态，并从识页直达目标装载与会话收尾。"""

        summary = unread_graph._summary_payload(
            ConversationSummary(ref=self._ref(), kind=ConversationKind.HR, unread=False)
        )
        restored = unread_graph._summary_from_payload(summary)

        self.assertFalse(restored.unread)
        self.assertEqual(
            unread_graph._route_after_identify({"target_conversation": self.CONVERSATION_KEY}),
            "load_target",
        )
        self.assertEqual(
            unread_graph._route_after_finish({"target_conversation": self.CONVERSATION_KEY}),
            "finalize",
        )

    def test_run_target_graph_starts_with_saved_conversation_and_fake_actions(self):
        """目标图续跑清除旧恢复控制，加载已保存会话并抵达假设备打开步骤。"""


        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "business.sqlite3"
            connection = initialized_db(db_path)
            with transaction(connection):
                insert_model(connection, HRConversation(
                    conversation_key=self.CONVERSATION_KEY, platform="boss",
                    contact_name=self.CONTACT, company=self.COMPANY, position="合成职位",
                ))
            opened_refs = []

            class FakeDevice:
                """仅返回合成前台信息，不连接 ADB。"""

                def get_foreground_app(self, **kwargs):
                    return SimpleNamespace(
                        package="com.hpbr.bosszhipin", activity="SyntheticActivity",
                    )

            class FakeActions:
                """让图完成识页和目标加载，并在打开边界安全暂停。"""

                boss_package = "com.hpbr.bosszhipin"
                device = FakeDevice()

                def read_page_snapshot(self, *, timeout_s):
                    """返回合成识页及 XML，支持图入口的快照合同。"""
                    return self.inspect_page(timeout_s=timeout_s), "<hierarchy/>"

                def inspect_page(self, *, timeout_s):
                    return PageState(kind=PageKind.MESSAGES, package=self.boss_package)

                def open_conversation(self, ref, *, timeout_s):
                    opened_refs.append(ref)
                    raise BossActionError(
                        reason="synthetic_open_boundary", page=None, trace_id=None,
                        operation_id="op-target-startup", effect_may_have_occurred=False,
                    )

            try:
                settings = replace(
                    Settings(), db_path=str(db_path),
                    trace_log_dir=str(Path(directory) / "logs"),
                )
                with unread_graph.checkpoint_session(db_path) as saver:
                    graph = unread_graph.build_unread_graph(_visual_runtime(), saver)
                    graph.update_state(unread_graph.graph_config("op-target-startup"), {
                        "stage": "recover", "status": "paused", "finished": True,
                        "terminal": "paused", "recover_stage": "open_capture",
                        "recover_expected_page": "chat", "recover_reason": "timeout",
                        "recover_target_stage": "open_capture",
                        "recover_device_failure": {"reason": "timeout", "page_kind": "chat"},
                    }, as_node="open_capture")
                result = unread_graph.run_unread_graph(
                    connection,
                    ctx=RunContext(
                        connection=connection, operation_id="op-target-startup",
                        max_seconds=60,
                    ),
                    actions=FakeActions(), settings=settings, profile=self._profile(),
                    business_db_path=db_path, target_conversation=self.CONVERSATION_KEY,
                    keyboard_package="synthetic.ime", max_seconds=60,
                    recovery_dir=Path(directory) / "recovery",
                )
            finally:
                connection.close()

        self.assertEqual(len(opened_refs), 1)
        self.assertEqual(opened_refs[0], ConversationRef(
            contact=self.CONTACT, company=self.COMPANY, job="合成职位",
        ))
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["reason"], "synthetic_open_boundary")
        self.assertTrue(result["resumed"])
        self.assertIsNone(result["recover_stage"])
        self.assertIsNone(result["recovery_reason"])
        self.assertEqual(result["recovery_attempts"], 0)

    def test_action_confirmation_requires_only_attachment_or_contact_review(self):
        """固定确认语只延迟附件/联系方式单一人工原因，薪资混合原因不匹配。"""

        base = {"intent": "needs_human", "response_mode": "human_review"}
        self.assertTrue(unread_graph._action_confirmation_required({
            **base, "human_reason_codes": ["attachment_action_requires_todo"],
        }))
        self.assertTrue(unread_graph._action_confirmation_required({
            **base, "human_reason_codes": ["contact_exchange_requires_todo"],
        }))
        self.assertFalse(unread_graph._action_confirmation_required({
            **base, "human_reason_codes": [
                "attachment_action_requires_todo", "salary_requires_human",
            ],
        }))
        self.assertFalse(unread_graph._action_confirmation_required({
            **base, "human_reason_codes": ["suspicious_information_request"],
        }))

    def test_fixed_action_confirmation_needs_authorization(self):
        """至少一个顶部动作授权才允许固定确认语，结果不影响该措辞。"""

        self.assertFalse(unread_graph._attachment_confirmation_authorized({
            "resume_state": "unknown", "wechat_state": "not_performed",
            "phone_state": "skipped",
        }))
        for action in ("resume", "wechat", "phone"):
            with self.subTest(action=action):
                self.assertTrue(unread_graph._attachment_confirmation_authorized({
                    "top_authorized": True, f"{action}_state": "unknown",
                }))
        # 薪资低于底线时顶部动作整体跳过，不得声称简历已发送。
        self.assertFalse(unread_graph._attachment_confirmation_authorized({
            "top_authorized": True, "skip_top_actions": True,
        }))
        self.assertEqual(
            unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
            "简历已经发您了，方便的话我们可以进一步沟通。",
        )
        self.assertIsNone(re.search(r"\d", unread_graph.ATTACHMENT_CONTACT_CONFIRMATION))
        profile = SimpleNamespace(identity=SimpleNamespace(disclosure="合成披露身份"))
        with patch.object(unread_graph.records, "load_hr_capture", return_value={}), \
                patch.object(unread_helpers, "_disclosure_status", return_value="unknown"):
            reply = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                None, "synthetic-capture", profile,
            )
            numeric_disclosure = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                None, "synthetic-capture",
                SimpleNamespace(identity=SimpleNamespace(disclosure="合成披露2")),
            )
            numeric_body = unread_graph._confirmation_reply_text(
                "已发送2份材料。",
                None, "synthetic-capture", profile,
            )
            long_disclosure = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                None, "synthetic-capture",
                SimpleNamespace(identity=SimpleNamespace(disclosure="合成" * 1_000)),
            )
            default_reply = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                None, "synthetic-capture",
                SimpleNamespace(identity=SimpleNamespace(
                    disclosure=DEFAULT_DISCLOSURE_TEXT,
                )),
            )
        self.assertEqual(
            reply, unread_graph.ATTACHMENT_CONTACT_CONFIRMATION + "合成披露身份",
        )
        self.assertEqual(
            default_reply,
            unread_graph.ATTACHMENT_CONTACT_CONFIRMATION + DEFAULT_DISCLOSURE_TEXT,
        )
        self.assertIn("独立开发", default_reply)
        self.assertIn("非 BOSS 直聘官方功能", default_reply)
        self.assertIn("项目实现：https://github.com/bin448482/job-agent", default_reply)
        self.assertEqual(
            default_reply.count("https://github.com/bin448482/job-agent"), 1,
        )
        self.assertEqual(
            numeric_disclosure,
            unread_graph.ATTACHMENT_CONTACT_CONFIRMATION + "合成披露2",
        )
        self.assertIsNone(numeric_body)
        self.assertIsNone(long_disclosure)

    def test_confirmation_reply_uses_recorded_outbound_disclosure_status(self):
        """固定确认语按同会话已记录出站去重：仅首页招呼仍追加，已发披露后不再重复。"""

        ctx = self._ctx()
        capture = {
            "conversation_key": self.CONVERSATION_KEY,
            "messages": [],
            "history_messages": [],
            "history_start_visible": False,
        }
        with patch.object(unread_graph.records, "load_hr_capture", return_value=capture):
            first = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                ctx.connection, "synthetic-capture", self._profile(),
            )
        self.assertEqual(
            first,
            unread_graph.ATTACHMENT_CONTACT_CONFIRMATION + DEFAULT_DISCLOSURE_TEXT,
        )
        self.assertEqual(
            first.count("https://github.com/bin448482/job-agent"), 1,
        )

        homepage_capture = {
            **capture,
            "messages": [{"direction": "outbound", "content": DEFAULT_GREETING_TEXT}],
            "history_start_visible": True,
        }
        with patch.object(
            unread_graph.records, "load_hr_capture", return_value=homepage_capture,
        ):
            after_homepage = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                ctx.connection, "synthetic-capture", self._profile(),
            )
        self.assertEqual(
            after_homepage,
            unread_graph.ATTACHMENT_CONTACT_CONFIRMATION + DEFAULT_DISCLOSURE_TEXT,
        )

        with transaction(ctx.connection):
            insert_model(ctx.connection, HRMessage(
                message_key="synthetic-out-disclosed",
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                direction="outbound", message_type="text",
                content=f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",
                classification="new_outbound_verified",
                observed_at="2026-12-11T10:01:00+08:00",
            ))
        with patch.object(unread_graph.records, "load_hr_capture", return_value=capture):
            later = unread_graph._confirmation_reply_text(
                unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                ctx.connection, "synthetic-capture", self._profile(),
            )
        self.assertEqual(later, unread_graph.ATTACHMENT_CONTACT_CONFIRMATION)
        self.assertNotIn("github.com", later)

    def test_confirmation_reply_disclosure_history_kind_matrix(self):
        """固定确认语按历史出站类型/披露状态追加或去重，自定义披露原样保留。"""

        custom = "由合成自定义助手代为沟通"
        default_profile = self._profile()
        custom_profile = default_profile.model_copy(update={
            "identity": ProfileIdentity(
                disclosure=custom, first_reply_order="answer_then_disclose",
            ),
        })
        scenarios = (
            (
                "capture_history_full_disclosure", default_profile,
                [{
                    "direction": "outbound", "type": "text",
                    "content": f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",
                    "classification": "new_outbound_verified",
                }],
                False, None, True,
            ),
            (
                "capture_history_card_without_disclosure", default_profile,
                [{"direction": "outbound", "type": "card", "content": "合成顶部动作卡片"}],
                True, None, False,
            ),
            (
                "capture_history_homepage_greeting_only", default_profile,
                [{"direction": "outbound", "type": "text", "content": DEFAULT_GREETING_TEXT}],
                True, None, False,
            ),
            (
                "recorded_unread_capture_outbound_disclosure", default_profile,
                [], False, {
                    "message_type": "text",
                    "content": f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",
                    "classification": "unread_capture_outbound_v1",
                }, True,
            ),
            (
                "recorded_new_outbound_homepage_greeting", default_profile,
                [], False, {
                    "message_type": "text", "content": DEFAULT_GREETING_TEXT,
                    "classification": "new_outbound_verified",
                }, False,
            ),
            (
                "recorded_top_action_card_without_disclosure", default_profile,
                [], False, {
                    "message_type": "card", "content": "合成顶部动作卡片",
                    "classification": "unread_capture_outbound_v1",
                }, False,
            ),
            (
                "custom_profile_recorded_custom_disclosure", custom_profile,
                [], False, {
                    "message_type": "text", "content": f"首次回复。{custom}",
                    "classification": "unread_capture_outbound_v1",
                }, True,
            ),
            (
                "custom_profile_recorded_homepage_greeting", custom_profile,
                [], False, {
                    "message_type": "text", "content": DEFAULT_GREETING_TEXT,
                    "classification": "new_outbound_verified",
                }, False,
            ),
            (
                "custom_profile_project_link_history", custom_profile,
                [], False, {
                    "message_type": "text",
                    "content": f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",
                    "classification": "unread_capture_outbound_v1",
                }, True,
            ),
        )
        for index, (
            name, profile, history_rows, history_start_visible, recorded,
            expected_disclosed,
        ) in enumerate(scenarios):
            with self.subTest(case=name):
                ctx = self._ctx(f"op-confirm-disclosure-{index}")
                if recorded is not None:
                    with transaction(ctx.connection):
                        insert_model(ctx.connection, HRMessage(
                            message_key=f"synthetic-recorded-{index}",
                            conversation_key=self.CONVERSATION_KEY,
                            platform="boss", direction="outbound",
                            message_type=recorded["message_type"],
                            content=recorded["content"],
                            classification=recorded["classification"],
                            observed_at="2026-12-11T10:01:00+08:00",
                        ))
                capture = {
                    "conversation_key": self.CONVERSATION_KEY,
                    "messages": [],
                    "history_messages": history_rows,
                    "history_start_visible": history_start_visible,
                }
                with patch.object(
                    unread_graph.records, "load_hr_capture", return_value=capture,
                ):
                    reply = unread_graph._confirmation_reply_text(
                        unread_graph.ATTACHMENT_CONTACT_CONFIRMATION,
                        ctx.connection, "synthetic-capture", profile,
                    )
                expected = unread_graph.ATTACHMENT_CONTACT_CONFIRMATION
                if not expected_disclosed:
                    expected = expected + profile.identity.disclosure
                self.assertEqual(reply, expected)
                self.assertEqual(
                    reply.count(profile.identity.disclosure),
                    0 if expected_disclosed else 1,
                )

    def test_decision_result_reads_recorded_outbound_disclosure_from_db(self):
        """未读决策状态读取业务库同会话已记录出站披露，不依赖当前视口可见。"""

        from tests.test_workflows.workflow_test_helpers import _FakeUnreadRuntime

        ctx = self._ctx()
        with transaction(ctx.connection):
            insert_model(ctx.connection, HRMessage(
                message_key="synthetic-out-disclosed",
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                direction="outbound", message_type="text",
                content=f"首次回复。{DEFAULT_DISCLOSURE_TEXT}",
                classification="new_outbound_verified",
                observed_at="2026-12-11T10:01:00+08:00",
            ))
        capture = {
            "result": "performed",
            "conversation_key": self.CONVERSATION_KEY,
            "inbound_keys": ["synthetic-message"],
            "target_message_key": "synthetic-message",
            "messages": [{
                "key": "synthetic-message", "direction": "inbound",
                "type": "text", "content": "请问方便聊聊吗？",
            }],
            "history_messages": [],
            "history_start_visible": False,
            "scope": "current_viewport",
            "latest_tail_visible": True,
        }
        runtime = _FakeUnreadRuntime()
        runtime.profile = self._profile()
        runtime.settings = Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )
        runtime.transport = None
        runtime.prompt_dir = None
        runtime.authorize_replies = True
        runtime.holding_adapter = None

        def put_scratch(value):
            """把合成决定结果存入假运行时的进程内存储。"""

            runtime.scratch["synthetic-handle"] = value
            return "synthetic-handle"

        runtime.put_scratch = put_scratch
        captured = {}

        def adapter(view, profile, settings, *, disclosure_status, **kwargs):
            """记录传入的披露状态并返回最小有效合成决定。"""

            captured["disclosure_status"] = disclosure_status
            return SimpleNamespace(valid=True, decision=SimpleNamespace(
                intent="interested", response_mode="draft", human_reason_codes=(),
                sub_intents=(), evidence=(), used_fact_keys=(), missing_fact_keys=(),
                todo_required=False, reply_text="合成第二阶段回复",
                profile_revision=0, prompt_version="", prompt_sha256="",
            ))

        runtime.decision_adapter = adapter
        node = unread_graph._UnreadGraphNodes(runtime)
        prefetch = node._decision_prefetch(ctx, capture)
        result = node._decision_result(ctx, capture, self._ref(), prefetch=prefetch)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(captured["disclosure_status"], "disclosed")

    def test_human_review_holding_replaces_truncated_leadin_and_keeps_safe_text(self):
        """needs_human/human_review 的截断引导语不得原样发送；完整等待话术与披露去重保持。"""

        from tests.test_workflows.workflow_test_helpers import _FakeUnreadRuntime
        from workflows.boss.hr_decision import generate_holding_message

        safe_complete = f"感谢您的消息。{self.DISCLOSURE}"
        truncated_leadin = f"我先说明一下：{self.DISCLOSURE}"
        fallback_text = f"{self.DISCLOSURE}。我会先核实相关信息，暂不作承诺。"
        disclosed_capture = {
            "result": "performed",
            "conversation_key": self.CONVERSATION_KEY,
            "inbound_keys": ["synthetic-in"],
            "target_message_key": "synthetic-in",
            "messages": [
                {
                    "key": "synthetic-out",
                    "direction": "outbound",
                    "type": "text",
                    "content": f"首次回复。{self.DISCLOSURE}",
                },
                {
                    "key": "synthetic-in",
                    "direction": "inbound",
                    "type": "text",
                    "content": "请问您符合吗？",
                },
            ],
            "history_messages": [],
            "history_start_visible": False,
            "scope": "current_viewport",
            "latest_tail_visible": True,
        }
        scenarios = (
            (
                "disclosed_truncated_leadin", disclosed_capture,
                truncated_leadin, "我会先核实相关信息，暂不作承诺", True,
            ),
            (
                "not_disclosed_truncated_leadin",
                {
                    **disclosed_capture,
                    "messages": [disclosed_capture["messages"][-1]],
                    "history_start_visible": True,
                },
                truncated_leadin, fallback_text, True,
            ),
            (
                "disclosed_complete_holding", disclosed_capture,
                safe_complete, "感谢您的消息", False,
            ),
            (
                "not_disclosed_complete_holding",
                {
                    **disclosed_capture,
                    "messages": [disclosed_capture["messages"][-1]],
                    "history_start_visible": True,
                },
                safe_complete, safe_complete, False,
            ),
        )
        for index, (
            name, capture, model_text, expected_reply, expected_fallback,
        ) in enumerate(scenarios):
            with self.subTest(case=name):
                ctx = self._ctx(f"op-holding-reply-{index}")
                runtime = _FakeUnreadRuntime()
                runtime.profile = self._profile()
                runtime.settings = Settings(
                    llm_base_url="http://synthetic.test/v1",
                    llm_model="synthetic-model",
                    llm_api_key="synthetic-key",
                )

                def holding_transport(_url, _headers, _body, _timeout, text=model_text):
                    """返回预设合成等待话术的 JSON 封套。"""

                    content = json.dumps({"text": text}, ensure_ascii=False)
                    return 200, json.dumps(
                        {"choices": [{"message": {"content": content}}]},
                        ensure_ascii=False,
                    ).encode("utf-8")

                runtime.transport = holding_transport
                runtime.prompt_dir = None
                runtime.authorize_replies = True
                runtime.holding_adapter = generate_holding_message

                def adapter(view, profile, settings, *, disclosure_status, **kwargs):
                    """返回固定 needs_human/human_review 空回复决定。"""

                    return SimpleNamespace(valid=True, decision=SimpleNamespace(
                        intent="needs_human", response_mode="human_review",
                        human_reason_codes=("other_review_required",),
                        sub_intents=(), evidence=(), used_fact_keys=(),
                        missing_fact_keys=(), todo_required=True, reply_text="",
                        profile_revision=0, prompt_version="", prompt_sha256="",
                        skip_top_actions=True, role_fit="uncertain",
                    ))

                runtime.decision_adapter = adapter

                def put_scratch(value):
                    """把合成决定结果存入假运行时的进程内存储。"""

                    runtime.scratch["synthetic-handle"] = value
                    return "synthetic-handle"

                runtime.put_scratch = put_scratch
                node = unread_graph._UnreadGraphNodes(runtime)
                prefetch = node._decision_prefetch(ctx, capture)
                result = node._decision_result(
                    ctx, capture, self._ref(), prefetch=prefetch,
                )
                self.assertEqual(result["status"], "ok")
                scratch = runtime.get_scratch(result["result_handle"])
                self.assertEqual(scratch["parameters"]["response_mode"], "human_review")
                self.assertEqual(scratch["reply_text"], expected_reply)
                self.assertNotIn("我先说明一下", scratch["reply_text"])
                self.assertEqual(
                    bool(scratch["parameters"].get("holding_fallback")),
                    expected_fallback,
                )

    def test_followup_card_keeps_conversation_position_role_context(self):
        """未关联 jobs 的会话后续仅收到交换微信卡，仍按会话岗位偏好判 mismatch 并跳过动作。"""

        from tests.test_workflows.workflow_test_helpers import _FakeUnreadRuntime
        from workflows.boss.unread.helpers import _skip_top_actions, _top_actions_allowed

        card = "我想要和您交换微信，您是否同意\n拒绝\n同意"
        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        conversation_key = "boss:contact:synthetic-followup"
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=conversation_key, platform="boss",
                contact_name="合成联系人", company="虚构示例有限公司",
                position="avoid_direction_b主管",
            ))
            insert_model(connection, HRMessage(
                message_key="synthetic-first", conversation_key=conversation_key,
                platform="boss", direction="inbound", message_type="text",
                content="您好，可以聊聊吗？", classification="unread_hr_evidence_v1",
                observed_at="2026-12-27T23:58:00+08:00",
            ))
            insert_model(connection, HRMessage(
                message_key="synthetic-card", conversation_key=conversation_key,
                platform="boss", direction="inbound", message_type="card",
                content=card, classification="unread_hr_evidence_v1",
                observed_at="2026-12-28T16:52:00+08:00",
            ))
        ctx = RunContext(
            connection=connection, operation_id="op-sales-followup", max_seconds=120,
        )
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=ctx.operation_id, platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-27T23:58:00+08:00",
            ))
        from workflows.decision import WorkflowDecision as HRWorkflowDecision
        records.save_hr_decision(
            ctx, "synthetic-first",
            HRWorkflowDecision(
                action="record_decision", authorized=False,
                parameters={
                    "message_key": "synthetic-first",
                    "intent": "needs_human", "response_mode": "human_review",
                    "role_fit": "uncertain", "skip_top_actions": True,
                    "human_reason_codes": ["other_review_required"],
                },
                reason="hr_intent_and_reply_strategy",
            ),
            None,
        )
        material = records.load_hr_decision_material(connection, conversation_key)
        self.assertEqual(material["job_context"], {
            "title": "avoid_direction_b主管",
            "company": "虚构示例有限公司",
            "description": "",
        })
        capture = {
            "result": "performed",
            "conversation_key": conversation_key,
            "inbound_keys": ["synthetic-card"],
            "target_message_key": "synthetic-card",
            "messages": [{
                "key": "synthetic-card", "direction": "inbound",
                "type": "card", "content": card,
            }],
            "history_messages": [],
            "history_start_visible": False,
            "scope": "current_viewport",
            "latest_tail_visible": True,
        }
        profile = Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=1),
            identity=ProfileIdentity(
                disclosure=self.DISCLOSURE, first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            preferences={
                "schema_version": 1,
                "role_preferences": {
                    "priority": ["target_direction_a"],
                    "avoid": ["avoid_direction_b"],
                    "notes": ["虚构合成方向说明。"],
                },
                "reply_guidance": [],
                "sensitive_topics": [],
                "disclosure_note": None,
            },
            facts=[ProfileFact(
                id="sample_experience", topic="职业方向",
                text="虚构示例：负责过target_direction_a与观测记录整理",
                handling="answerable", source_revision=1,
            )],
        )
        runtime = _FakeUnreadRuntime()
        runtime.profile = profile
        runtime.settings = Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )
        model_output = {
            "intent": "needs_human", "response_mode": "human_review",
            "sub_intents": ["contact_exchange"],
            "evidence": [{"message_key": "synthetic-card", "quote": card}],
            "reply_text": "", "human_reason": "",
            "human_reason_codes": ["contact_exchange_requires_todo"],
            "used_fact_keys": [], "missing_fact_keys": [],
        }

        def transport(_url, _headers, _body, _timeout):
            """返回合成交换微信卡片的固定模型输出。"""

            content = json.dumps(model_output, ensure_ascii=False)
            return 200, json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")

        runtime.transport = transport
        runtime.prompt_dir = None
        runtime.authorize_replies = True
        runtime.holding_adapter = None
        runtime.decision_adapter = decide_hr_intent

        def put_scratch(value):
            """把合成决定结果存入假运行时的进程内存储。"""

            runtime.scratch["synthetic-handle"] = value
            return "synthetic-handle"

        runtime.put_scratch = put_scratch
        node = unread_graph._UnreadGraphNodes(runtime)
        prefetch = node._decision_prefetch(ctx, capture)
        self.assertEqual(
            prefetch["material"]["job_context"]["title"], "avoid_direction_b主管",
        )
        result = node._decision_result(
            ctx, capture, self._ref(), prefetch=prefetch,
        )
        self.assertEqual(result["status"], "ok")
        scratch = runtime.get_scratch(result["result_handle"])
        parameters = scratch["parameters"]
        self.assertEqual(parameters["role_fit"], "mismatch")
        self.assertEqual(parameters["intent"], "declined")
        self.assertEqual(parameters["response_mode"], "draft")
        self.assertEqual(parameters["human_reason_codes"], ["role_mismatch"])
        self.assertTrue(parameters["skip_top_actions"])
        self.assertTrue(_skip_top_actions(parameters))
        self.assertFalse(_top_actions_allowed({
            "intent": parameters["intent"],
            "response_mode": parameters["response_mode"],
            "role_fit": parameters["role_fit"],
            "skip_top_actions": parameters["skip_top_actions"],
            "action_confirmation_pending": parameters.get(
                "action_confirmation_pending", False),
        }))
        self.assertNotIn("action_confirmation_pending", parameters)

    def _view(self) -> ConversationView:
        """只含一条出站和一条入站的合成聊天视口。"""

        return ConversationView(
            ref=self._ref(),
            messages=(
                Message(message_id="m1", direction=MessageDirection.OUTBOUND,
                        type=MessageType.TEXT, content="您好", order=0),
                Message(message_id="m2", direction=MessageDirection.INBOUND,
                        type=MessageType.TEXT, content="方便聊一下吗", order=1),
            ),
            read_scope="current_viewport",
            latest_tail_visible=True,
            history_start_visible=False,
        )

    def test_hash_target_reproduces_input_invalid(self):
        """把证据哈希键当决策目标会复现 input_invalid，证明修复点。"""

        from workflows.boss.unread_messages import _model_result

        view = self._view()
        profile = self._profile()
        settings = Settings(
            llm_base_url="http://synthetic.test/v1",
            llm_model="synthetic-model",
            llm_api_key="synthetic-key",
        )
        evidence_key = _target_message_key(
            list(view.messages), ref=self._ref(),
            conversation_key=self.CONVERSATION_KEY, history_start=False,
        )
        self.assertTrue(evidence_key and evidence_key.startswith("boss:unread:"))
        output = {
            "intent": "interested", "response_mode": "draft", "sub_intents": [],
            "evidence": [{"message_key": "m2", "quote": "方便聊一下吗"}],
            "reply_text": "好的，简单聊聊这个岗位",
            "human_reason": "", "human_reason_codes": [],
            "used_fact_keys": [], "missing_fact_keys": [],
        }

        def transport(_url, _headers, _body, _timeout):
            """返回固定合规模型输出的 JSON 封套。"""

            content = json.dumps(output, ensure_ascii=False)
            return 200, json.dumps(
                {"choices": [{"message": {"content": content}}]}, ensure_ascii=False,
            ).encode("utf-8")

        ok_params, ok_text = _model_result(
            view, profile, settings, "m2", "disclosed", transport=transport,
            prompt_dir=None, decision_adapter=decide_hr_intent,
        )
        self.assertIsNone(ok_params.get("model_error_code"))
        self.assertEqual(ok_params.get("response_mode"), "draft")
        self.assertTrue(ok_text)

        bad_params, bad_text = _model_result(
            view, profile, settings, evidence_key, "disclosed", transport=transport,
            prompt_dir=None, decision_adapter=decide_hr_intent,
        )
        self.assertEqual(bad_params.get("model_error_code"), "input_invalid")
        self.assertIsNone(bad_text)


class AntiFraudCaptureRecoveryTests(unittest.TestCase):
    """验证防骗弹窗恢复后同一轮继续采集且不产生 capture_needs_review。"""

    CONVERSATION_KEY = "boss:contact:synthetic"
    CONTACT = "合成联系人"
    COMPANY = "合成公司"
    PACKAGE = "com.hpbr.bosszhipin"
    ACTIVITY = ".chat.single.activity.ChatRoomActivity"

    def _fraud_xml(self) -> str:
        """构造精确防骗弹窗 XML，保留底层聊天同名按钮。"""

        return (
            '<hierarchy>'
            '<node resource-id="chat_root">'
            '<node resource-id="tv_title" text="合成联系人"/>'
            '<node resource-id="tv_company_name" text="合成公司"/>'
            '<node resource-id="tv_content_text" text="合成消息"/>'
            '<node text="知道了" clickable="true" bounds="[10,10][210,110]"/>'
            '</node>'
            '<node resource-id="dialog_root">'
            '<node text="求职防骗提醒"/>'
            '<node text="谨防假offer"/>'
            '<node text="警惕冒充HR、虚假录用Offer等防骗提醒"/>'
            '<node text="知道了" clickable="true" bounds="[700,1300][900,1400]"/>'
            '</node></hierarchy>'
        )

    def _chat_xml(self) -> str:
        """构造恢复后的聊天页 XML 证据。"""

        return (
            '<hierarchy>'
            '<node resource-id="tv_title" text="合成联系人"/>'
            '<node resource-id="tv_company_name" text="合成公司"/>'
            '<node resource-id="tv_content_text" text="方便聊一下吗"/>'
            '<node text="知道了" clickable="true" bounds="[10,10][210,110]"/>'
            '</hierarchy>'
        )

    def _fixture(self):
        """建立内存库、目标会话视图与带恢复动作的合成动作替身。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        ref = ConversationRef(contact=self.CONTACT, company=self.COMPANY)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=self.CONVERSATION_KEY, platform="boss",
                contact_name=self.CONTACT, company=self.COMPANY, position="合成职位",
            ))
            insert_model(connection, OperationRecord(
                operation_id="op-anti-fraud", platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-11T00:00:00+08:00",
            ))
        ctx = RunContext(
            connection=connection, operation_id="op-anti-fraud", max_seconds=120,
        )
        row = ConversationSummary(ref=ref, kind=ConversationKind.HR, unread=False)
        view = replace(_view([
            _message("synthetic-in", MessageDirection.INBOUND, "方便聊一下吗"),
        ], tail=True, top=True), ref=ref)
        return ctx, row, view

    def _recovery(self, ctx, actions):
        """用临时忽略目录装配真实恢复编排器。"""

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return UnreadRecovery(
            ctx=ctx,
            actions=actions,
            settings=SimpleNamespace(),
            checkpoint=SimpleNamespace(
                state={}, update=lambda *args, **kwargs: None,
            ),
            evidence_root=Path(temp.name),
        )

    def test_xml_modal_recovers_and_capture_completes_without_needs_review(self):
        """XML 弹窗点击一次恢复后同一轮读取聊天并产出 performed 采集。"""

        ctx, row, view = self._fixture()
        actions = MagicMock()
        actions.boss_package = self.PACKAGE
        actions.inspect_page.return_value = PageState(
            PageKind.CHAT, self.PACKAGE, self.ACTIVITY,
        )
        actions.read_conversation.side_effect = [
            BossActionError(
                reason="unsupported_page",
                page=PageState(PageKind.DIALOG, self.PACKAGE, self.ACTIVITY),
                trace_id=None, operation_id=ctx.operation_id,
                effect_may_have_occurred=False,
            ),
            view,
        ]
        fraud_xml = self._fraud_xml()
        candidate = next(
            item for item in dialog_candidates(fraud_xml)
            if item.bounds == (700, 1300, 900, 1400)
        )
        actions.capture_recovery_evidence.side_effect = [
            RecoveryEvidence(
                page=PageState(PageKind.DIALOG, self.PACKAGE, self.ACTIVITY),
                ui_xml=fraud_xml, screenshot=b"synthetic-png", candidates=(),
            ),
            RecoveryEvidence(
                page=PageState(PageKind.CHAT, self.PACKAGE, self.ACTIVITY),
                ui_xml=self._chat_xml(), screenshot=b"synthetic-png", candidates=(),
            ),
        ]
        actions.acknowledge_dialog.return_value = DialogAcknowledgmentResult(
            candidate_id=candidate.candidate_id,
            page=PageState(PageKind.CHAT, self.PACKAGE, self.ACTIVITY),
        )
        recovery = self._recovery(ctx, actions)

        opened = unread_capture.begin_capture_unread(
            ctx, actions, row, recovery=recovery,
            allow_read=True, include_history=False,
        )
        capture = unread_capture.prepare_capture(opened)["capture"]

        self.assertEqual(capture["result"], "performed")
        actions.acknowledge_dialog.assert_called_once_with(
            candidate.candidate_id, timeout_s=unittest.mock.ANY,
            expected_label="知道了", expected_surface="anti_fraud_info",
        )
        self.assertEqual(recovery.action_count, 1)
        self.assertFalse(recovery.anti_fraud_dismissed)
        actions.send_text.assert_not_called()
        actions.delete_conversation.assert_not_called()
        self.assertEqual(
            ctx.connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE decision_type = 'unread_review'"
            ).fetchone()[0],
            0,
        )

    def _clean_chat_xml(self) -> str:
        """构造可由真实动作层读取身份与入站消息的恢复后聊天 XML。"""

        return (
            '<hierarchy at-bottom="true" at-top="true">'
            '<node resource-id="synthetic:id/chat_header_contact" text="合成联系人"/>'
            '<node resource-id="synthetic:id/chat_header_company" text="合成公司"/>'
            '<node resource-id="synthetic:id/mRecycleView" at-bottom="true">'
            '<node resource-id="synthetic:id/message_item" direction="inbound" '
            'message-id="synthetic-hr-1">'
            '<node resource-id="synthetic:id/tv_content_text" text="方便聊一下吗" '
            'bounds="[30,100][270,150]"/></node></node>'
            '<node class="android.widget.EditText" resource-id="synthetic:id/edit_text" '
            'text="" bounds="[10,220][180,270]"/>'
            '<node resource-id="synthetic:id/btn_send" text="发送" clickable="true" '
            'bounds="[210,220][290,270]"/>'
            '</hierarchy>'
        )

    def _device(self, snapshots):
        """建立带隔离 trace 与合法合成截图的只读设备替身。"""

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        trace = TraceContext.create("anti-fraud-empty-hierarchy", log_dir=temp.name)
        device = SnapshotDevice(
            trace, snapshots, device_alias="device",
            screenshot=_blank_screen_png(),
        )
        device.advance_on_back = True
        return device

    def _visual_modal_response(self):
        """返回固定防骗弹窗视觉判读结果。"""

        return unread_recovery.JsonCallResult(value={
            "anomaly": "anti_fraud_info_dialog",
            "candidate_id": ANTI_FRAUD_VISUAL_CANDIDATE_ID,
            "recovery_intent": "dismiss_dialog",
        })

    def test_empty_hierarchy_target_capture_recovers_and_continues(self):
        """ChatRoomActivity 空 hierarchy 真实动作路径触发 visual_only+BACK 并继续采集。"""

        ctx, row, _ = self._fixture()
        device = self._device([
            (self.PACKAGE, self.ACTIVITY, "<hierarchy/>"),
            (self.PACKAGE, self.ACTIVITY, self._clean_chat_xml()),
        ])
        device.advance_on_tap = False
        actions = BossActions(device)
        recovery = self._recovery(ctx, actions)
        with patch.object(
                unread_recovery, "request_json",
                return_value=self._visual_modal_response()), \
                patch.object(
                    unread_recovery, "validate_prompt_file",
                    return_value=SimpleNamespace(valid=True, version="v6", text="p")):
            opened = unread_capture.begin_capture_unread(
                ctx, actions, row, recovery=recovery,
                allow_read=True, include_history=False,
            )
            capture = unread_capture.prepare_capture(opened)["capture"]

        self.assertEqual(capture["result"], "performed")
        calls = [call[0] for call in device.calls]
        self.assertEqual(calls.count("press_key"), 1)
        self.assertNotIn("tap", calls)
        self.assertNotIn("long_press", calls)
        self.assertEqual(recovery.action_count, 1)
        self.assertFalse(recovery.anti_fraud_dismissed)
        self.assertEqual(
            ctx.connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE decision_type = 'unread_review'"
            ).fetchone()[0],
            0,
        )

    def test_empty_hierarchy_unknown_page_blocks_without_action_or_review_noise(self):
        """未知空页视觉无法确认防骗弹窗时零点击暂停，不回落空聊天或 needs_review。"""

        ctx, row, _ = self._fixture()
        device = self._device([
            (self.PACKAGE, self.ACTIVITY, "<hierarchy/>"),
        ])
        device.advance_on_tap = False
        actions = BossActions(device)
        recovery = self._recovery(ctx, actions)
        with patch.object(
                unread_recovery, "request_json",
                return_value=unread_recovery.JsonCallResult(value={
                    "anomaly": "unknown_anomaly",
                    "candidate_id": None,
                    "recovery_intent": "stop",
                })), \
                patch.object(
                    unread_recovery, "validate_prompt_file",
                    return_value=SimpleNamespace(valid=True, version="v6", text="p")):
            with self.assertRaises(records.RecordError) as raised:
                unread_capture.begin_capture_unread(
                    ctx, actions, row, recovery=recovery,
                    allow_read=True, include_history=False,
                )

        self.assertEqual(raised.exception.reason, "recovery_anti_fraud_not_confirmed")
        calls = [call[0] for call in device.calls]
        self.assertNotIn("press_key", calls)
        self.assertNotIn("tap", calls)
        self.assertEqual(recovery.action_count, 0)
        self.assertFalse(recovery.anti_fraud_dismissed)
        self.assertEqual(
            ctx.connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE decision_type = 'unread_review'"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            ctx.connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE decision_type = 'hr_capture'"
            ).fetchone()[0],
            0,
        )

    def test_post_back_empty_ui_then_visual_restored_continues_capture(self):
        """关闭后读回 empty_ui 进入 visual_only，视觉 page_restored 确认后继续采集。"""

        ctx, row, _ = self._fixture()
        device = self._device([
            (self.PACKAGE, self.ACTIVITY, "<hierarchy/>"),
        ])
        device.advance_on_tap = False
        actions = BossActions(device)
        recovery = self._recovery(ctx, actions)
        dumps = [
            "<hierarchy/>",  # inspect_page empty_ui
            "<hierarchy/>",  # 恢复取证 XML 不可用，降级 visual_only
            "<hierarchy/>",  # BACK 后重读仍 empty_ui，动作返回 visual_only
            "<hierarchy/>",  # 下一轮视觉核对仍 XML 不可用
            self._clean_chat_xml(),  # 视觉确认恢复后实际读取聊天页成功
        ]
        responses = [
            self._visual_modal_response(),
            unread_recovery.JsonCallResult(value={
                "anomaly": "page_restored",
                "candidate_id": None,
                "recovery_intent": "stop",
            }),
        ]
        with patch.object(device, "dump_ui", side_effect=dumps) as dump, \
                patch.object(
                    unread_recovery, "request_json", side_effect=responses,
                ) as model, \
                patch.object(
                    unread_recovery, "validate_prompt_file",
                    return_value=SimpleNamespace(valid=True, version="v6", text="p")):
            opened = unread_capture.begin_capture_unread(
                ctx, actions, row, recovery=recovery,
                allow_read=True, include_history=False,
            )
            capture = unread_capture.prepare_capture(opened)["capture"]

        self.assertEqual(capture["result"], "performed")
        self.assertEqual(dump.call_count, 5)
        self.assertEqual(model.call_count, 2)
        calls = [call[0] for call in device.calls]
        self.assertEqual(calls.count("press_key"), 1)
        self.assertNotIn("tap", calls)
        self.assertEqual(recovery.action_count, 1)
        self.assertFalse(recovery.anti_fraud_dismissed)
        self.assertEqual(
            ctx.connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE decision_type = 'unread_review'"
            ).fetchone()[0],
            0,
        )

    def test_post_back_empty_ui_visual_reject_or_repeat_modal_never_reclicks(self):
        """post-BACK empty_ui 后视觉拒绝/歧义或仍报弹窗时保留标记且不重复 BACK。"""

        cases = (
            ("reject", {
                "anomaly": "unknown_anomaly",
                "candidate_id": None,
                "recovery_intent": "stop",
            }, "recovery_anti_fraud_not_confirmed"),
            ("ambiguous", {
                "anomaly": "blocking_dialog",
                "candidate_id": None,
                "recovery_intent": "stop",
            }, "recovery_anti_fraud_not_confirmed"),
            ("repeat_modal", {
                "anomaly": "anti_fraud_info_dialog",
                "candidate_id": ANTI_FRAUD_VISUAL_CANDIDATE_ID,
                "recovery_intent": "dismiss_dialog",
            }, "anti_fraud_modal_close_unverified"),
        )
        for name, second_plan, expected_reason in cases:
            with self.subTest(case=name):
                ctx, row, _ = self._fixture()
                device = self._device([
                    (self.PACKAGE, self.ACTIVITY, "<hierarchy/>"),
                ])
                device.advance_on_tap = False
                actions = BossActions(device)
                recovery = self._recovery(ctx, actions)
                dumps = ["<hierarchy/>"] * 4
                responses = [
                    self._visual_modal_response(),
                    unread_recovery.JsonCallResult(value=second_plan),
                ]
                with patch.object(device, "dump_ui", side_effect=dumps), \
                        patch.object(
                            unread_recovery, "request_json",
                            side_effect=responses,
                        ) as model, \
                        patch.object(
                            unread_recovery, "validate_prompt_file",
                            return_value=SimpleNamespace(
                                valid=True, version="v6", text="p",
                            )):
                    with self.assertRaises(records.RecordError) as raised:
                        unread_capture.begin_capture_unread(
                            ctx, actions, row, recovery=recovery,
                            allow_read=True, include_history=False,
                        )

                self.assertEqual(raised.exception.reason, expected_reason)
                self.assertEqual(model.call_count, 2)
                calls = [call[0] for call in device.calls]
                self.assertEqual(calls.count("press_key"), 1)
                self.assertNotIn("tap", calls)
                self.assertEqual(recovery.action_count, 1)
                self.assertTrue(recovery.anti_fraud_dismissed)
                self.assertEqual(
                    ctx.connection.execute(
                        "SELECT COUNT(*) FROM workflow_decisions"
                        " WHERE decision_type = 'unread_review'"
                    ).fetchone()[0],
                    0,
                )

    def test_empty_hierarchy_batch_open_recovers_and_continues_capture(self):
        """批量打开会话后 ChatRoomActivity 空 hierarchy 也走恢复并继续采集。"""

        ctx, row, _ = self._fixture()
        listing_xml = (
            _messages_xml()
            .replace("张三", "合成联系人")
            .replace("示例公司", "合成公司")
            .replace("后端工程师", "合成职位")
        )
        device = self._device([
            (self.PACKAGE, ".MainActivity", listing_xml),
            (self.PACKAGE, self.ACTIVITY, "<hierarchy/>"),
            (self.PACKAGE, self.ACTIVITY, self._clean_chat_xml()),
        ])
        actions = BossActions(device)
        recovery = self._recovery(ctx, actions)
        row = replace(row, unread=True)
        with patch.object(messages_chat, "_OPEN_CONFIRM_WAITS", (0.0, 0.0)), \
                patch.object(
                    unread_recovery, "request_json",
                    return_value=self._visual_modal_response()), \
                patch.object(
                    unread_recovery, "validate_prompt_file",
                    return_value=SimpleNamespace(valid=True, version="v6", text="p")):
            opened = unread_capture.begin_capture_unread(
                ctx, actions, row, recovery=recovery,
                allow_read=False, include_history=False,
            )
            capture = unread_capture.prepare_capture(opened)["capture"]

        self.assertEqual(capture["result"], "performed")
        calls = [call[0] for call in device.calls]
        self.assertEqual(calls.count("tap"), 1)  # 打开会话的唯一一次列表点击
        self.assertEqual(calls.count("press_key"), 1)  # 固定安全 BACK
        self.assertEqual(recovery.action_count, 1)
        self.assertEqual(
            ctx.connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE decision_type = 'unread_review'"
            ).fetchone()[0],
            0,
        )

    def test_visual_xml_failure_recovers_modal_and_capture_completes(self):
        """XML 采集失败时视觉确认精确弹窗、关闭一次并验证恢复后继续采集。"""

        ctx, row, view = self._fixture()
        actions = MagicMock()
        actions.boss_package = self.PACKAGE
        actions.inspect_page.side_effect = BossActionError(
            reason="invalid_output", page=None, trace_id=None,
            operation_id=ctx.operation_id, effect_may_have_occurred=True,
        )
        actions.read_conversation.return_value = view
        visual_only = RecoveryEvidence(
            page=PageState(
                PageKind.UNKNOWN, self.PACKAGE, self.ACTIVITY,
                ("visual_only", "chat_activity"),
            ),
            ui_xml="", screenshot=b"synthetic-png", candidates=(),
        )
        actions.capture_recovery_evidence.side_effect = [visual_only, visual_only]
        actions.dismiss_anti_fraud_visual.return_value = DialogAcknowledgmentResult(
            candidate_id=ANTI_FRAUD_VISUAL_CANDIDATE_ID,
            page=PageState(
                PageKind.UNKNOWN, self.PACKAGE, self.ACTIVITY,
                ("visual_only", "chat_activity"),
            ),
        )
        recovery = self._recovery(ctx, actions)
        rules = [SimpleNamespace(valid=True, version="v6", text="p")]
        responses = [
            unread_recovery.JsonCallResult(value={
                "anomaly": "anti_fraud_info_dialog",
                "candidate_id": ANTI_FRAUD_VISUAL_CANDIDATE_ID,
                "recovery_intent": "dismiss_dialog",
            }),
            unread_recovery.JsonCallResult(value={
                "anomaly": "page_restored",
                "candidate_id": None,
                "recovery_intent": "stop",
            }),
        ]
        with patch.object(
                unread_recovery, "request_json", side_effect=responses,
        ), patch.object(
                unread_recovery, "validate_prompt_file",
                return_value=rules[0],
        ):
            opened = unread_capture.begin_capture_unread(
                ctx, actions, row, recovery=recovery,
                allow_read=True, include_history=False,
            )
            capture = unread_capture.prepare_capture(opened)["capture"]

        self.assertEqual(capture["result"], "performed")
        actions.dismiss_anti_fraud_visual.assert_called_once()
        actions.acknowledge_dialog.assert_not_called()
        actions.read_conversation.assert_called_once_with(
            expected_ref=row.ref, timeout_s=unittest.mock.ANY,
        )
        self.assertEqual(recovery.action_count, 1)
        actions.send_text.assert_not_called()
        actions.delete_conversation.assert_not_called()
        self.assertEqual(
            ctx.connection.execute(
                "SELECT COUNT(*) FROM workflow_decisions WHERE decision_type = 'unread_review'"
            ).fetchone()[0],
            0,
        )
