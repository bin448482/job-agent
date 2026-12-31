"""验证未读恢复计划、拒绝删除、续接放弃与终态审计。"""

import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from pathlib import Path
from actions.boss import (
    ANTI_FRAUD_VISUAL_CANDIDATE_ID,
    BossActionError,
    DialogAcknowledgmentResult,
    ListPage,
    PageKind,
    PageState,
    RecoveryEvidence,
)
from actions.boss.messages import (
    ConversationKind, ConversationRef, ConversationSummary, parse_conversation_list,
)
from config.settings import Settings
from database.models import HRMessage, OperationRecord
from database.queries import insert_model, open_db, transaction
from llm.client import JsonCallResult
from workflows import records
from workflows.boss import unread_capture, unread_graph, unread_recovery
from workflows.boss.checkpoint import target_payload
from workflows.boss.unread import (
    nodes_capture as unread_nodes_capture,
    nodes_entry as unread_nodes_entry,
    nodes_exit as unread_nodes_exit,
)
from workflows.boss.unread_recovery import RecoveryOutcome, UnreadRecovery
from workflows.context import RunContext
from tests.test_workflows.workflow_test_helpers import (
    _visual_runtime,
    make_unread_identity_context,
)


class _FakeRejectedRuntime:
    """明确拒绝删除节点的最小假运行时：提供计数、动作、恢复与断点替身。"""

    def __init__(self, *, authorize_delete_rejected: bool = True, recover=None):
        """建立独立计数、动作占位、恢复替身与本进程结果存储。"""

        self.ctx = RunContext(connection=None, operation_id="op-rejected", max_seconds=120)
        self.counts = unread_graph._base_counts()
        self.checkpoint = SimpleNamespace(update=lambda *args, **kwargs: None)
        self.authorize_replies = False
        self.authorize_delete_rejected = authorize_delete_rejected
        self.authorize_actions = {"resume": False, "wechat": False, "phone": False}
        self.keyboard_package = "synthetic.ime"
        self.scratch = {}
        self.recovery = {"attempts": 0, "events": []}
        self.actions = SimpleNamespace()
        self.ui_recovery = SimpleNamespace(
            evidence_count=0,
            evidence_root=Path("synthetic-evidence"),
            recover=recover or (lambda **kwargs: RecoveryOutcome("paused", None, "no_recovery")),
        )

    def owner_ctx(self, state):
        """本次运行的根 operation 上下文即可，不再重定向。"""

        return self.ctx

    def get_scratch(self, handle):
        """按句柄取回本进程暂存的私有结果。"""

        return self.scratch.get(handle) if isinstance(handle, str) else None

    def put_scratch(self, value):
        """沿用真实运行时的随机句柄格式保存本次列表。"""

        handle = unread_graph.secrets.token_hex(16)
        self.scratch[handle] = value
        return handle

    def drop_scratch(self, handle):
        """删除已消费的私有结果句柄。"""

        if isinstance(handle, str):
            self.scratch.pop(handle, None)

    def drop_top_entries(self, conversation_key):
        """联合审核缓存在本测试替身中为空操作。"""

        return None

    def record_phase(self, *args, **kwargs):
        """节点计时在本测试中无意义。"""

        return None


class UnreadRejectedDeleteTests(unittest.TestCase):
    """明确拒绝后手机端删除的路由、审计、计数与有界恢复合同。"""

    REF = ConversationRef(contact="合成联系人", company="合成公司")

    def _runtime(self, *, authorize=True, recover=None):
        """建立带删除授权与恢复替身的假运行时。"""

        return _FakeRejectedRuntime(
            authorize_delete_rejected=authorize, recover=recover)

    def _state(self, ref=None):
        """构造已保存拒绝决定的图状态。"""

        ref = ref or self.REF
        return {
            "target": {"contact": ref.contact, "company": ref.company},
            "conversation_key": "boss:contact:synthetic",
            "target_message_key": "msg-1",
            "pending_decision_id": 1,
            "capture_key": "cap-1",
        }

    def _listing(self, *refs, filter_active=True):
        """构造只含目标行、筛选状态已知的合成列表视口。"""

        return ListPage(
            items=tuple(ConversationSummary(ref=ref) for ref in refs),
            filter_active=filter_active,
            page=PageState(PageKind.MESSAGES), ui_xml="<synthetic-private-list/>",
        )

    def _execute(
        self, runtime, state, *, list_returns=None, delete_results=(),
        audit_error=False, return_pages=None, list_errors=None,
    ):
        """执行一次拒绝删除节点，返回结果、审计调用与删除调用。"""

        audits = []
        events = []

        def fake_audit(
            ctx, *, conversation_key, result, authorized, attempt=1,
            device_operation_id=None, evidence_ref=None, reason=None,
        ):
            """记录一次审计调用并返回递增行号。"""

            events.append(("audit", result, attempt, reason))
            audit_number = sum(event[0] == "audit" for event in events)
            if audit_error is True or audit_error == audit_number:
                raise records.RecordError("synthetic_audit_failure")
            if reason == "delete_inflight":
                return len(events)
            audits.append({
                "conversation_key": conversation_key, "result": result,
                "authorized": authorized, "attempt": attempt,
                "device_operation_id": device_operation_id,
                "evidence_ref": evidence_ref, "reason": reason,
            })
            return len(audits)

        def fake_finish(self, ctx, decision_id, result, *, attempt,
                        device_operation_id=None, evidence_ref=None, reason=None):
            """记录预留核销顺序，按指定审计序号模拟终态写失败。"""

            events.append(("audit", result, attempt, reason))
            audit_number = sum(event[0] == "audit" for event in events)
            if audit_error is True or audit_error == audit_number:
                return False
            audits.append({
                "conversation_key": "boss:contact:synthetic", "result": result,
                "authorized": True, "attempt": attempt,
                "device_operation_id": device_operation_id,
                "evidence_ref": evidence_ref, "reason": reason,
            })
            return True

        delete_calls = []

        def fake_delete(ref, *, timeout_s, before=None):
            """按测试给定的结果序列返回一次删除结果。"""

            delete_calls.append(before)
            events.append(("delete", len(delete_calls)))
            return delete_results[len(delete_calls) - 1]

        pages = list(return_pages) if return_pages is not None else [
            PageState(kind=PageKind.MESSAGES), PageState(kind=PageKind.MESSAGES),
        ]

        def fake_return_to(target, *, timeout_s):
            """按调用顺序模拟删除前导航与 unknown 后只读返回。"""

            return pages.pop(0) if len(pages) > 1 else pages[0]

        runtime.actions = SimpleNamespace(
            return_to=fake_return_to, delete_conversation=fake_delete,
        )
        listings = list(list_returns) if list_returns is not None else [
            self._listing(self.REF)
        ]
        errors = list(list_errors or [])

        def fake_read(*args, **kwargs):
            """按调用次序返回预先给定的列表视口，耗尽后复用最后一个。"""

            if errors:
                error = errors.pop(0)
                if error is not None:
                    raise error
            if not listings:
                raise AssertionError("unexpected read_conversation_list")
            return listings.pop(0) if len(listings) > 1 else listings[0]

        node = unread_graph._UnreadGraphNodes(runtime)
        with patch.object(unread_nodes_exit, "_read_message_list", side_effect=fake_read), \
                patch.object(unread_graph.records, "save_rejected_delete", side_effect=fake_audit), \
                patch.object(
                    unread_nodes_exit._UnreadExitNodes,
                    "_finish_rejected_delete_reservation", fake_finish,
                ), \
                patch.object(unread_graph.records, "load_hr_capture", return_value={}), \
                patch.object(unread_graph.records, "finish_unread_discovery", return_value=None), \
                patch.object(
                    unread_graph._UnreadGraphNodes, "_save_rejected_delete_evidence",
                    lambda self, stage: "ev-ref",
                ):
            result = node.rejected_delete(state)
        self.last_events = events
        return result, audits, delete_calls

    def test_not_authorized_records_audit_without_delete(self):
        """显式 --no-authorize-delete-rejected 时零删除，只记 not_authorized 并回落。

        删除默认已开启，因此未删除路径现在只对应显式关闭，而不是缺省。
        """

        runtime = self._runtime(authorize=False)
        result, audits, delete_calls = self._execute(
            runtime, self._state(), list_returns=[])

        self.assertEqual(delete_calls, [])
        self.assertEqual([item["result"] for item in audits], ["not_authorized"])
        self.assertFalse(audits[0]["authorized"])
        self.assertEqual(runtime.counts["rejected_delete_not_authorized"], 1)
        self.assertFalse(result["rejected_delete_continue"])
        self.assertEqual(unread_graph._route_after_rejected_delete(result), "reply")

    def test_authorized_unique_hit_deletes_once_and_continues(self):
        """唯一命中时删除一次、计 rejected_deleted 并继续后续会话。"""

        runtime = self._runtime()
        result, audits, delete_calls = self._execute(
            runtime, self._state(),
            delete_results=[SimpleNamespace(
                status="deleted", reason=None, effect_may_have_occurred=False)],
        )

        self.assertEqual(len(delete_calls), 1)
        self.assertEqual([item["result"] for item in audits], ["performed"])
        self.assertEqual(self.last_events[:2], [
            ("audit", "unknown", 1, "delete_inflight"), ("delete", 1),
        ])
        self.assertTrue(audits[0]["authorized"])
        self.assertEqual(runtime.counts["rejected_deleted"], 1)
        self.assertTrue(result["rejected_delete_continue"])
        self.assertEqual(result["stage"], "rejected_deleted")
        self.assertIn(unread_graph._identity_key(self.REF), result["handled"])
        self.assertEqual(unread_graph._route_after_rejected_delete(result), "scan_list")
        self.assertIsNone(result.get("restore_filter_listing_handle"))
        self.assertEqual(runtime.scratch, {})

    def test_short_list_without_filter_control_allows_rejected_delete(self):
        """短列表缺筛选控件判未筛选，拒绝删除不再因 filter_state_unknown 跳过。"""

        short_xml = (
            '<hierarchy bounds="[0,0][1080,2400]">'
            '<node resource-id="tab_container"><node resource-id="tab_全部" text="全部"/></node>'
            '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
            'bounds="[0,489][1080,2218]">'
            '<node class="android.view.ViewGroup" resource-id="conversation_row" clickable="true" '
            'bounds="[0,489][1080,700]">'
            '<node resource-id="tv_name" text="合成联系人"/>'
            '<node resource-id="company" text="合成公司"/>'
            '<node resource-id="job" text="合成职位"/>'
            '<node resource-id="tv_msg" text="合成预览"/>'
            '<node resource-id="tv_time_v2" text="10:00"/>'
            '</node></node></hierarchy>'
        )
        listing = parse_conversation_list(PageState(PageKind.MESSAGES), short_xml)
        self.assertIs(listing.filter_active, False)
        self.assertEqual(listing.filter_source, "unfiltered")
        self.assertIn("filter_control_absent", listing.status_evidence)

        runtime = self._runtime()
        result, audits, delete_calls = self._execute(
            runtime, self._state(), list_returns=[listing],
            delete_results=[SimpleNamespace(
                status="deleted", reason=None, effect_may_have_occurred=False)],
        )

        self.assertEqual(len(delete_calls), 1)
        self.assertEqual([item["result"] for item in audits], ["performed"])
        self.assertEqual(runtime.counts["rejected_deleted"], 1)
        self.assertTrue(result["rejected_delete_continue"])
        self.assertEqual(result["stage"], "rejected_deleted")

    def test_identity_ambiguous_or_missing_skips_without_delete(self):
        """身份歧义或缺失时零删除，记 skipped 审计并继续后续会话。"""

        cases = (
            ("ambiguous", self.REF, [self.REF, self.REF], True),
            ("absent", self.REF, [], True),
            ("filter_unknown", self.REF, [self.REF], None),
            ("missing", ConversationRef(contact=None, company=None), [self.REF], True),
        )
        for name, ref, rows, active in cases:
            with self.subTest(name=name):
                runtime = self._runtime()
                listing = self._listing(*rows, filter_active=active)
                result, audits, delete_calls = self._execute(
                    runtime, self._state(ref),
                    list_returns=[listing],
                )

                self.assertEqual(delete_calls, [])
                self.assertEqual(
                    [item["result"] for item in audits],
                    ["skipped_identity_unresolved"],
                )
                self.assertEqual(runtime.counts["rejected_delete_skipped"], 1)
                self.assertTrue(result["rejected_delete_continue"])
                handle = result.get("restore_filter_listing_handle")
                if name == "missing":
                    self.assertIsNone(handle)
                else:
                    self.assertIs(runtime.get_scratch(handle), listing)
                self.assertNotIn(listing.ui_xml, json.dumps(result))
                self.assertEqual(audits[0]["reason"],
                                 "filter_state_unknown" if name == "filter_unknown" else "identity_unresolved")

    def test_not_performed_recovers_and_retries_once_then_deletes(self):
        """无副作用失败保存证据、有界恢复后最多再删一次并成功继续。"""

        recover_calls = []

        def recover(**kwargs):
            """记录恢复调用并返回已回到消息列表。"""

            recover_calls.append(kwargs)
            return RecoveryOutcome("recovered", PageState(kind=PageKind.MESSAGES), None)

        runtime = self._runtime(recover=recover)
        result, audits, delete_calls = self._execute(
            runtime, self._state(),
            delete_results=[
                SimpleNamespace(
                    status="not_performed", reason="target_unavailable",
                    effect_may_have_occurred=False),
                SimpleNamespace(
                    status="deleted", reason=None, effect_may_have_occurred=False),
            ],
        )

        self.assertEqual(len(recover_calls), 1)
        self.assertEqual(len(delete_calls), 2)
        self.assertEqual(
            [(item["result"], item["attempt"]) for item in audits],
            [("not_performed", 1), ("performed", 2)],
        )
        self.assertEqual(
            self.last_events,
            [("audit", "unknown", 1, "delete_inflight"), ("delete", 1),
             ("audit", "not_performed", 1, "target_unavailable"),
             ("audit", "unknown", 2, "delete_inflight"), ("delete", 2),
             ("audit", "performed", 2, None)],
        )
        self.assertEqual(runtime.counts["rejected_deleted"], 1)
        self.assertEqual(runtime.counts["rejected_delete_not_performed"], 0)
        self.assertTrue(result["rejected_delete_continue"])
        self.assertIsNone(result.get("restore_filter_listing_handle"))
        self.assertEqual(runtime.scratch, {})

    def test_rejected_listing_restore_reuses_only_without_delete(self):
        """跳过后恢复仅新读取消结果；删除已派发或前台变化仍完整重读，点击一次。"""

        from actions.boss import messages
        from actions.device import ForegroundApp
        from actions.device.trace import TraceContext
        from tests.test_boss_messages import _FakeDevice, _actions, _messages_xml

        for case in ("filter_unknown", "ambiguous", "performed", "not_performed", "activity", "package"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as log_dir:
                trace = TraceContext.create("rejected-restore", log_dir=log_dir)
                device = _FakeDevice(trace, [_messages_xml(filter_active=True), _messages_xml()])
                actions = _actions(device)
                listing = messages.parse_conversation_list(
                    PageState(PageKind.MESSAGES, actions.boss_package, ".MainActivity"),
                    _messages_xml(filter_active=True),
                )
                ref = listing.items[0].ref
                if case == "filter_unknown":
                    listing = replace(listing, filter_active=None)
                elif case != "performed" and case != "not_performed":
                    listing = replace(listing, items=listing.items + (listing.items[0],))
                runtime = self._runtime()
                runtime.settings = replace(Settings(), visual_review_mode="fallback")
                state = {**self._state(ref), "filter_touched": True, "original_filter_active": False}
                deletes = [SimpleNamespace(
                    status="deleted" if case == "performed" else "not_performed",
                    reason=None, effect_may_have_occurred=False,
                )] if case in {"performed", "not_performed"} else []
                result, audits, delete_calls = self._execute(
                    runtime, state, list_returns=[listing], delete_results=deletes,
                )
                state.update(result)
                self.assertEqual(len(delete_calls), int(case in {"performed", "not_performed"}))
                self.assertEqual(runtime.get_scratch(state.get("restore_filter_listing_handle")) is listing,
                                 case not in {"performed", "not_performed"})
                runtime.actions = actions
                fresh = ForegroundApp(actions.boss_package, ".MainActivity")
                first = ForegroundApp("synthetic.other" if case == "package" else actions.boss_package,
                                      ".OtherActivity" if case == "activity" else ".MainActivity")
                with patch.object(device, "get_foreground_app", side_effect=[first, fresh, fresh]), \
                        patch.object(messages, "_read_list_snapshot", wraps=messages._read_list_snapshot) as reads:
                    restored = unread_graph._UnreadGraphNodes(runtime).restore_filter(state)
                expected_reads = 1 if case in {"filter_unknown", "ambiguous"} else 2
                self.assertEqual(reads.call_count, expected_reads)
                self.assertEqual(device.dump_count, expected_reads)
                self.assertEqual([c[0] for c in device.calls].count("screenshot"), expected_reads - 1)
                self.assertEqual([c[0] for c in device.calls].count("tap"), 1)
                self.assertEqual(restored["stage"], "filter_restored")
                self.assertFalse(restored["current_filter_active"])
                self.assertIsNone(restored["restore_filter_listing_handle"])
                self.assertEqual(runtime.scratch, {})

    def test_not_performed_recovery_failure_stops_without_second_delete(self):
        """恢复未通过（如模型选到删除类候选被拒）时不再派发第二次删除。"""

        def recover(**kwargs):
            """模拟程序拒绝删除类恢复计划后暂停。"""

            return RecoveryOutcome(
                "paused", PageState(kind=PageKind.DIALOG),
                "recovery_semantics_unsupported")

        runtime = self._runtime(recover=recover)
        result, audits, delete_calls = self._execute(
            runtime, self._state(),
            delete_results=[SimpleNamespace(
                status="not_performed", reason="blocking_dialog",
                effect_may_have_occurred=False)],
        )

        self.assertEqual(len(delete_calls), 1)
        self.assertEqual(
            [(item["result"], item["attempt"]) for item in audits],
            [("not_performed", 1)],
        )
        self.assertEqual(runtime.counts["rejected_delete_not_performed"], 1)
        self.assertEqual(result["terminal"], "paused")
        self.assertEqual(unread_graph._route_after_rejected_delete(result), "finalize")
        self.assertIsNone(result.get("restore_filter_listing_handle"))
        self.assertEqual(runtime.scratch, {})

    def test_second_attempt_failure_stops_without_third(self):
        """恢复后第二次仍失败即停止，不产生第三次删除。"""

        def recover(**kwargs):
            """返回已回到消息列表。"""

            return RecoveryOutcome("recovered", PageState(kind=PageKind.MESSAGES), None)

        runtime = self._runtime(recover=recover)
        failed = SimpleNamespace(
            status="not_performed", reason="target_unavailable",
            effect_may_have_occurred=False)
        result, audits, delete_calls = self._execute(
            runtime, self._state(), delete_results=[failed, failed])

        self.assertEqual(len(delete_calls), 2)
        self.assertEqual(
            [(item["result"], item["attempt"]) for item in audits],
            [("not_performed", 1), ("not_performed", 2)],
        )
        self.assertEqual(runtime.counts["rejected_delete_not_performed"], 1)
        self.assertEqual(result["terminal"], "paused")
        self.assertIsNone(result.get("restore_filter_listing_handle"))
        self.assertEqual(runtime.scratch, {})

    def test_unknown_returns_to_readable_list_without_retry(self):
        """unknown 保留待核对现场，列表可读时继续且不重试。"""

        runtime = self._runtime()
        result, audits, delete_calls = self._execute(
            runtime, self._state(),
            delete_results=[SimpleNamespace(
                status="unknown", reason="delete_unknown",
                effect_may_have_occurred=True)],
        )

        self.assertEqual(len(delete_calls), 1)
        self.assertEqual([item["result"] for item in audits], ["unknown"])
        self.assertEqual(runtime.counts["rejected_delete_unknown"], 1)
        self.assertTrue(result["rejected_delete_continue"])
        self.assertTrue(result["preserve_pending"])
        self.assertEqual(unread_graph._route_after_rejected_delete(result), "scan_list")

    def test_unknown_pauses_when_returned_page_or_list_is_unreadable(self):
        """unknown 后页面、列表或筛选无法核实时暂停，且绝不派发第二次删除。"""

        unknown = SimpleNamespace(
            status="unknown", reason="delete_unknown", effect_may_have_occurred=True)
        cases = (
            ("page", [PageState(kind=PageKind.MESSAGES), PageState(kind=PageKind.CHAT)],
             None, [self._listing(self.REF)], "rejected_delete_unknown_page_unconfirmed"),
            ("list_error", None, [None, RuntimeError("synthetic read failure")],
             [self._listing(self.REF)], "rejected_delete_unknown_list_unavailable"),
            ("filter_unknown", None, None,
             [self._listing(self.REF), self._listing(self.REF, filter_active=None)],
             "rejected_delete_unknown_filter_unconfirmed"),
        )
        for name, pages, errors, listings, expected_reason in cases:
            with self.subTest(case=name):
                runtime = self._runtime()
                result, audits, delete_calls = self._execute(
                    runtime, self._state(), delete_results=[unknown],
                    return_pages=pages, list_errors=errors, list_returns=listings,
                )
                self.assertEqual(result["terminal"], "paused")
                self.assertEqual(result["pause_reason"], expected_reason)
                self.assertEqual(len(delete_calls), 1)
                self.assertEqual([item["result"] for item in audits], ["unknown"])

    def test_audit_failure_stops_before_retry(self):
        """动作前预留审计失败时不调用删除。"""

        recover_calls = []

        def recover(**kwargs):
            """不应被调用的恢复替身。"""

            recover_calls.append(kwargs)
            return RecoveryOutcome("recovered", PageState(kind=PageKind.MESSAGES), None)

        runtime = self._runtime(recover=recover)
        result, audits, delete_calls = self._execute(
            runtime, self._state(), audit_error=True,
            delete_results=[SimpleNamespace(
                status="not_performed", reason="target_unavailable",
                effect_may_have_occurred=False)],
        )

        self.assertEqual(len(delete_calls), 0)
        self.assertEqual(audits, [])
        self.assertEqual(recover_calls, [])
        self.assertEqual(runtime.counts["rejected_delete_not_performed"], 0)
        self.assertEqual(result["terminal"], "paused")

    def test_terminal_audit_failure_keeps_inflight_and_recovery_never_redeletes(self):
        """动作已返回但终态审计失败时保留 inflight，后续恢复不再调用删除。"""

        runtime = self._runtime()
        result, audits, delete_calls = self._execute(
            runtime, self._state(), audit_error=2,
            delete_results=[SimpleNamespace(
                status="deleted", reason=None, effect_may_have_occurred=False)],
        )
        self.assertEqual(len(delete_calls), 1)
        self.assertEqual(audits, [])
        self.assertEqual(result["pause_reason"], "rejected_delete_audit_failed")

        runtime = self._runtime()
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.execute(
            "CREATE TABLE workflow_decisions (id INTEGER PRIMARY KEY, workflow_id TEXT, "
            "decision_type TEXT, subject_key TEXT, decision_value TEXT)"
        )
        connection.execute(
            "INSERT INTO workflow_decisions (workflow_id, decision_type, subject_key, decision_value) "
            "VALUES (?, ?, ?, ?)",
            (unread_graph.UNREAD_GRAPH_WORKFLOW_ID, "rejected_delete",
             "boss:contact:synthetic", json.dumps({"reason": "delete_inflight"})),
        )
        runtime.ctx.connection = connection
        result, _audits, delete_calls = self._execute(runtime, self._state(), delete_results=[])
        self.assertEqual(delete_calls, [])
        self.assertEqual(result["pause_reason"], "rejected_delete_inflight_review_required")
        connection.close()

    def test_non_rejected_intents_never_route_to_delete(self):
        """非拒绝意图即使已保存决定也永不进入删除分支。"""

        for intent in ("interested", "needs_human", "uncertain", "declined"):
            with self.subTest(intent=intent):
                route = unread_graph._route_after_decide({
                    "decision_saved": True, "intent": intent,
                })
                self.assertNotEqual(route, "rejected_delete")
        self.assertEqual(
            unread_graph._route_after_decide(
                {"decision_saved": True, "intent": "rejected"}),
            "rejected_delete",
        )

    def test_recovery_planner_refuses_unknown_and_delete_dialog_candidates(self):
        """XML 恢复计划不再按通用“知道了”或删除类候选自动点击未知弹窗。"""

        delete_xml = (
            '<hierarchy><node resource-id="dialog_root">'
            '<node text="温馨提示"/>'
            '<node text="删除" clickable="true" bounds="[100,100][200,200]"/>'
            '<node text="知道了" clickable="true" bounds="[220,100][320,200]"/>'
            '</node></hierarchy>'
        )
        evidence = RecoveryEvidence(
            page=PageState(kind=PageKind.DIALOG),
            ui_xml=delete_xml, screenshot=b"", candidates=(),
        )
        recovery = UnreadRecovery(
            ctx=SimpleNamespace(remaining_seconds=lambda: 30.0, operation_id="op"),
            actions=SimpleNamespace(),
            settings=SimpleNamespace(),
            checkpoint=SimpleNamespace(state={}, update=lambda *args, **kwargs: None),
            evidence_root=Path("synthetic-evidence"),
        )
        plan, rejection, label, candidate_id = recovery._plan(evidence)

        self.assertIsNone(plan)
        self.assertEqual(rejection, "recovery_unknown_dialog")
        self.assertIsNone(label)
        self.assertIsNone(candidate_id)


class DeviceRecoveryPlanTests(unittest.TestCase):
    """验证设备失败恢复模型只能选程序允许的无破坏动作。"""

    def _recovery(self):
        """构造不触碰设备、模型或持久化资源的恢复编排器。"""

        return UnreadRecovery(
            ctx=SimpleNamespace(remaining_seconds=lambda: 30.0, operation_id="synthetic-op"),
            actions=SimpleNamespace(), settings=SimpleNamespace(),
            checkpoint=SimpleNamespace(state={}, update=lambda *args, **kwargs: None),
            evidence_root=Path("synthetic-evidence"),
        )

    def test_retry_action_is_accepted_from_allowlist(self):
        """只有本次请求白名单中的重读动作会被接受。"""

        recovery = self._recovery()
        evidence = RecoveryEvidence(
            page=PageState(kind=PageKind.MESSAGES), ui_xml="<hierarchy/>",
            screenshot=b"", candidates=(),
        )
        with patch.object(unread_recovery, "request_json",
                          return_value=JsonCallResult(value={"action": "retry_same"})), \
                patch.object(unread_recovery, "validate_prompt_file",
                             return_value=SimpleNamespace(valid=True, version="v1", text="p")):
            self.assertEqual(
                recovery.device_failure_plan(evidence, stage="scan_list", reason="timeout"),
                ("retry_same", None),
            )

    def test_send_or_delete_plan_is_rejected(self):
        """发送或删除类模型输出不能通过受限恢复合同。"""

        recovery = self._recovery()
        evidence = RecoveryEvidence(
            page=PageState(kind=PageKind.MESSAGES), ui_xml="<hierarchy/>",
            screenshot=b"", candidates=(),
        )
        with patch.object(unread_recovery, "request_json",
                          return_value=JsonCallResult(value={"action": "delete"})), \
                patch.object(unread_recovery, "validate_prompt_file",
                             return_value=SimpleNamespace(valid=True, version="v1", text="p")):
            action, reason = recovery.device_failure_plan(
                evidence, stage="scan_list", reason="timeout",
            )
        self.assertIsNone(action)
        self.assertEqual(reason, "recovery_plan_rejected")


class UnreadResumeAbandonTests(unittest.TestCase):
    """旧 pending 发现无法定位时应放弃并继续新扫描，而不是整批永久暂停。"""

    def _runtime(self):
        """构造只需计数、断点与运行上下文的最小图运行时替身。"""

        stages = []

        class _Checkpoint:
            def update(self, stage, **fields):
                stages.append(stage)

        runtime = SimpleNamespace(
            ctx=RunContext(connection=object(), operation_id="unread-current", max_seconds=60),
            counts={"resume_abandoned": 0},
            checkpoint=_Checkpoint(),
            actions=SimpleNamespace(),
            ui_recovery=SimpleNamespace(begin_target=lambda ref: None),
        )
        return runtime, stages

    def _pending(self):
        """构造一条旧 operation 下的 pending 发现记录。"""

        return {
            "decision_id": 7,
            "operation_id": "unread-old",
            "action_result": "pending",
            "subject_key": "obs-1",
            "decision_value": "{}",
        }

    def _run(self, runtime, error, *, finish_error=False):
        """执行一次 resume_pending，返回结果与收尾调用替身。"""

        node = unread_graph._UnreadGraphNodes(runtime)
        state = {"pending_decision_id": 7, "entry_mode": "resume"}
        finish = MagicMock(
            side_effect=records.RecordError("synthetic") if finish_error else None)
        with patch.object(
            unread_graph.records, "unresolved_unread_discoveries",
            return_value=[self._pending()],
        ), patch.object(unread_nodes_capture, "_pending_target", return_value=None), \
                patch.object(unread_nodes_capture, "begin_resume_unread", side_effect=error), \
                patch.object(unread_graph.records, "finish_unread_discovery", finish):
            result = node.resume_pending(state)
        return result, finish

    def test_identity_mismatch_abandons_pending_and_routes_to_fresh_scan(self):
        """身份不一致时把旧发现标为 not_performed，并回到全新扫描入口。"""

        runtime, stages = self._runtime()
        error = BossActionError(
            reason="identity_mismatch", page=None, trace_id=None,
            operation_id=None, effect_may_have_occurred=True,
        )
        result, finish = self._run(runtime, error)

        finish.assert_called_once()
        self.assertEqual(finish.call_args.args[1], 7)
        self.assertEqual(finish.call_args.args[2], "not_performed")
        self.assertEqual(result["stage"], "resume_abandoned")
        self.assertEqual(result["entry_mode"], "fresh")
        self.assertIsNone(result["pending_decision_id"])
        self.assertIsNone(result["target"])
        self.assertEqual(runtime.counts["resume_abandoned"], 1)
        self.assertIn("resume_abandoned", stages)
        self.assertEqual(
            unread_graph._route_after_resume_capture(result), "open_messages")

    def test_pending_identity_unavailable_record_error_also_abandons(self):
        """旧发现缺少完整身份时同样放弃，避免永久阻塞。"""

        runtime, _stages = self._runtime()
        result, finish = self._run(
            runtime, records.RecordError("pending_identity_unavailable"))

        finish.assert_called_once()
        self.assertEqual(result["stage"], "resume_abandoned")
        self.assertEqual(runtime.counts["resume_abandoned"], 1)
        self.assertEqual(
            unread_graph._route_after_resume_capture(result), "open_messages")

    def test_stale_pending_answered_needs_review_abandons(self):
        """续接采集为 needs_review 且会话已答复时放弃断点，不每轮重复打开。"""

        runtime, stages = self._runtime()
        runtime.counts = {"resume_stale_abandoned": 0, "resume_abandoned": 0}
        node = unread_graph._UnreadGraphNodes(runtime)
        opened = {
            "ref": ConversationRef(contact="合成联系人", company="合成公司"),
            "conversation_key": "boss:contact:synthetic",
        }
        capture = {
            "result": "needs_review", "conversation_key": "boss:contact:synthetic",
        }
        with patch.object(
            unread_graph.records, "unresolved_unread_discoveries",
            return_value=[self._pending()],
        ), patch.object(unread_nodes_capture, "_pending_target", return_value=None), \
                patch.object(unread_nodes_capture, "begin_resume_unread", return_value=opened), \
                patch.object(node, "_review_open", return_value=None), \
                patch.object(unread_nodes_capture, "collect_capture", return_value=capture), \
                patch.object(
                    unread_graph.records, "conversation_last_message_answered",
                    return_value=True), \
                patch.object(unread_graph.records, "finish_unread_discovery") as finish:
            result = node.resume_pending(
                {"pending_decision_id": 7, "entry_mode": "resume"})

        finish.assert_called_once()
        self.assertEqual(finish.call_args.args[2], "superseded")
        self.assertEqual(result["stage"], "resume_abandoned")
        self.assertEqual(result["abandon_reason"], "resume_stale_answered")
        self.assertEqual(runtime.counts["resume_stale_abandoned"], 1)
        self.assertEqual(runtime.counts["resume_abandoned"], 0)
        self.assertIn("resume_abandoned", stages)
        self.assertEqual(
            unread_graph._route_after_resume_capture(result), "open_messages")

    def test_unanswered_needs_review_keeps_pending(self):
        """会话尚未答复时保持原行为，不放弃断点。"""

        runtime, _stages = self._runtime()
        runtime.counts = {
            "resume_stale_abandoned": 0, "opened": 0, "resumed_pending": 0,
            "evidence_saved": 0,
        }
        node = unread_graph._UnreadGraphNodes(runtime)
        opened = {
            "ref": ConversationRef(contact="合成联系人", company="合成公司"),
            "conversation_key": "boss:contact:synthetic",
        }
        capture = {
            "result": "needs_review", "conversation_key": "boss:contact:synthetic",
        }
        with patch.object(
            unread_graph.records, "unresolved_unread_discoveries",
            return_value=[self._pending()],
        ), patch.object(unread_nodes_capture, "_pending_target", return_value=None), \
                patch.object(unread_nodes_capture, "begin_resume_unread", return_value=opened), \
                patch.object(node, "_review_open", return_value=None), \
                patch.object(unread_nodes_capture, "collect_capture", return_value=capture), \
                patch.object(
                    unread_graph.records, "conversation_last_message_answered",
                    return_value=False), \
                patch.object(unread_graph.records, "finish_unread_discovery") as finish:
            result = node.resume_pending(
                {"pending_decision_id": 7, "entry_mode": "resume"})

        finish.assert_not_called()
        self.assertEqual(result["stage"], "pending_captured")
        self.assertEqual(runtime.counts["resume_stale_abandoned"], 0)

    def test_review_blocked_answered_pending_abandons(self):
        """采集审核未通过但会话已答复时放弃断点，不再每轮暂停在同一处。"""

        paused = {"stage": "resume_pending", "terminal": "paused",
                  "reason": "capture_visual_not_confirmed"}
        for answered, expected_stage in ((True, "resume_abandoned"), (False, "resume_pending")):
            with self.subTest(answered=answered):
                runtime, _stages = self._runtime()
                runtime.counts = {"resume_stale_abandoned": 0, "resume_abandoned": 0}
                node = unread_graph._UnreadGraphNodes(runtime)
                opened = {
                    "ref": ConversationRef(contact="合成联系人", company="合成公司"),
                    "conversation_key": "boss:contact:synthetic",
                }
                with patch.object(
                    unread_graph.records, "unresolved_unread_discoveries",
                    return_value=[self._pending()],
                ), patch.object(unread_nodes_capture, "_pending_target", return_value=None), \
                        patch.object(unread_nodes_capture, "begin_resume_unread", return_value=opened), \
                        patch.object(node, "_review_open", return_value=None), \
                        patch.object(
                            unread_nodes_capture, "collect_capture",
                            side_effect=unread_graph._CaptureReviewBlocked(paused)), \
                        patch.object(
                            unread_graph.records, "conversation_last_message_answered",
                            return_value=answered), \
                        patch.object(unread_graph.records, "finish_unread_discovery") as finish:
                    result = node.resume_pending(
                        {"pending_decision_id": 7, "entry_mode": "resume"})

                self.assertEqual(result["stage"], expected_stage)
                if answered:
                    finish.assert_called_once()
                    self.assertEqual(finish.call_args.args[2], "superseded")
                    self.assertEqual(runtime.counts["resume_stale_abandoned"], 1)
                else:
                    finish.assert_not_called()
                    self.assertEqual(result["terminal"], "paused")
                    self.assertEqual(runtime.counts["resume_stale_abandoned"], 0)

    def test_resume_preview_shortcut_preserves_records_and_falls_back_on_uncertainty(self):
        """预览一致才提前 superseded；不一致、重行或读取失败仍完整采集。"""


        for case in ("match", "changed", "duplicate", "read_error", "unanswered"):
            with self.subTest(case=case):
                ctx = make_unread_identity_context(self)
                ref = ConversationRef(contact="合成联系人", company="合成公司")
                key = records.register_boss_hr(ctx, ref)
                with transaction(ctx.connection):
                    insert_model(ctx.connection, HRMessage(
                        message_key="synthetic-last", conversation_key=key, platform="boss",
                        direction="inbound" if case == "unanswered" else "outbound",
                        message_type="text", content="合成回复预览",
                        observed_at="2026-12-11T10:00:00+08:00"))
                decision_id, _, _ = records.save_unread_observation(ctx, {
                    "ref": unread_graph.target_payload(ref),
                })
                preview = "合成新消息" if case == "changed" else "合成回复预览"
                row = ConversationSummary(
                    ref=replace(ref, message_id=sha256(preview.encode()).hexdigest()),
                    kind=ConversationKind.HR, unread=True,
                )
                listing = ListPage(
                    items=(row, row) if case == "duplicate" else (row,),
                    page=PageState(kind=PageKind.MESSAGES), filter_active=True,
                )
                runtime = _visual_runtime()
                runtime.ctx = ctx
                runtime.ui_recovery.begin_target = lambda ref: None
                node = unread_graph._UnreadGraphNodes(runtime)
                state = {"pending_decision_id": decision_id, "entry_mode": "resume",
                         "conversation_key": key, "filter_touched": True,
                         "original_filter_active": False}
                with patch.object(unread_nodes_capture, "_read_message_list", return_value=listing,
                                  side_effect=OSError("synthetic") if case == "read_error" else None) as read, \
                        patch.object(unread_nodes_capture, "begin_resume_unread", return_value={
                            "ref": ref, "conversation_key": key}) as begin, \
                        patch.object(node, "_review_open", return_value=None), \
                        patch.object(unread_nodes_capture, "collect_capture", return_value={
                            "result": "performed", "conversation_key": key}) as collect:
                    result = node.resume_pending(state)
                    if case == "match":
                        begin.assert_not_called()
                        collect.assert_not_called()
                        self.assertEqual(runtime.counts["resume_stale_abandoned"], 1)
                        self.assertEqual(unread_graph._route_after_resume_capture(result), "open_messages")
                        state.update(result)
                        state.update(node.open_messages(state))
                        state.update(node.apply_filter(state))
                        with patch.object(node, "_already_answered", return_value=False):
                            self.assertIsNotNone(node.scan_list(state)["candidate"])
                        read.assert_called_once()
                        self.assertIsNone(runtime.take_prefetched_listing())
                    else:
                        begin.assert_called_once()
                        collect.assert_called_once()
                        self.assertEqual(result["stage"], "pending_captured")
                        self.assertEqual(runtime.counts["resume_stale_abandoned"], 0)
                saved = ctx.connection.execute(
                    "SELECT action_result, action_taken, decision_value FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()
                self.assertEqual(saved["action_result"], "superseded" if case == "match" else "pending")
                self.assertFalse(saved["action_taken"])
                if case == "match":
                    self.assertEqual(json.loads(saved["decision_value"])["state"], "superseded")
                    self.assertEqual(records.unresolved_unread_discoveries(ctx.connection), [])
                self.assertEqual(ctx.connection.execute("SELECT count(*) FROM hr_messages").fetchone()[0], 1)
                self.assertEqual(ctx.connection.execute("SELECT count(*) FROM hr_conversations").fetchone()[0], 1)

    def test_finalize_supersedes_only_this_operation_pending_discoveries(self):
        """终态收尾收敛本 operation 的 pending 发现，保留其他 operation 与 unknown。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            for operation_id in ("unread-current", "unread-other"):
                insert_model(connection, OperationRecord(
                    operation_id=operation_id,
                    platform="boss",
                    workflow_id=records.HR_WORKFLOW_ID,
                    started_at="2026-12-13T00:00:00+08:00",
                ))
        current = RunContext(
            connection=connection, operation_id="unread-current", max_seconds=60)
        other = RunContext(
            connection=connection, operation_id="unread-other", max_seconds=60)
        observation = {"ref": {"contact": "synthetic"}}
        pending_id, _, _ = records.save_unread_observation(
            current, observation, observation_key="boss:observation:current")
        unknown_id, _, _ = records.save_unread_observation(
            current, observation, observation_key="boss:observation:unknown")
        records.finish_unread_discovery(current, unknown_id, "unknown")
        other_id, _, _ = records.save_unread_observation(
            other, observation, observation_key="boss:observation:other")
        runtime = SimpleNamespace(
            ctx=current,
            counts=dict(unread_graph._base_counts()),
            checkpoint=SimpleNamespace(resolve=lambda reason: None),
            recovery={},
        )

        result = unread_graph._UnreadGraphNodes(runtime).finalize(
            {"status": "completed", "page_kind": "chat"})

        rows = {
            int(row["id"]): row for row in connection.execute(
                "SELECT id, action_result, decision_value FROM workflow_decisions"
                " WHERE decision_type = 'unread_discovery'")
        }
        self.assertEqual(rows[pending_id]["action_result"], "superseded")
        self.assertEqual(
            json.loads(rows[pending_id]["decision_value"])["state"], "superseded")
        self.assertEqual(rows[unknown_id]["action_result"], "unknown")
        self.assertEqual(rows[other_id]["action_result"], "pending")
        # 保留的 unknown/其他 operation pending 仍让本次结果保守报 partial。
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reason"], "unread_items_pending")
        final = connection.execute(
            "SELECT ended_at, final_status, final_reason FROM operation_records"
            " WHERE operation_id = 'unread-current'"
        ).fetchone()
        self.assertIsNotNone(final["ended_at"])
        self.assertEqual(final["final_status"], "partial")
        self.assertEqual(final["final_reason"], "unread_items_pending")

    def test_other_action_failure_still_pauses_batch(self):
        """非身份类失败仍按原合同暂停，不放弃旧发现。"""

        runtime, _stages = self._runtime()
        error = BossActionError(
            reason="read_failed", page=None, trace_id=None, operation_id=None)
        result, finish = self._run(runtime, error)

        finish.assert_not_called()
        self.assertEqual(result["terminal"], "paused")
        self.assertEqual(result["pause_reason"], "read_failed")
        self.assertEqual(runtime.counts["resume_abandoned"], 0)
        self.assertEqual(
            unread_graph._route_after_resume_capture(result), "finalize")

    def test_abandon_audit_failure_pauses_without_continuing(self):
        """放弃写入失败时保持暂停，不把未知状态当成已放弃。"""

        runtime, _stages = self._runtime()
        error = BossActionError(
            reason="identity_mismatch", page=None, trace_id=None,
            operation_id=None, effect_may_have_occurred=True)
        result, _finish = self._run(runtime, error, finish_error=True)

        self.assertEqual(result["terminal"], "paused")
        self.assertEqual(result["pause_reason"], "resume_abandon_failed")
        self.assertEqual(runtime.counts["resume_abandoned"], 0)


class RejectedDeleteRecordTests(unittest.TestCase):
    """rejected_delete 审计决定写入的数据库合同。"""

    def _ctx(self, authorization_sources=None) -> RunContext:
        """建立内存业务库与 unread_hr operation 记录。"""

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-rejected-record",
                platform="boss",
                workflow_id=records.HR_WORKFLOW_ID,
                started_at="2026-12-10T00:00:00+08:00",
            ))
        return RunContext(
            connection=connection, operation_id="op-rejected-record", max_seconds=60,
            authorization_sources=authorization_sources or {})

    def test_writes_rejected_delete_audit_row(self):
        """每次尝试写一行 rejected_delete，含会话键、结果与可选证据引用。"""

        ctx = self._ctx()
        decision_id = records.save_rejected_delete(
            ctx,
            conversation_key="boss:contact:synthetic",
            result="not_performed",
            authorized=True,
            attempt=2,
            evidence_ref="ev/000-rejected_delete",
            reason="target_unavailable",
        )
        row = ctx.connection.execute(
            "SELECT * FROM workflow_decisions WHERE id = ?", (decision_id,)
        ).fetchone()

        self.assertEqual(row["decision_type"], records.REJECTED_DELETE_DECISION)
        self.assertEqual(row["subject_type"], "conversation")
        self.assertEqual(row["subject_key"], "boss:contact:synthetic")
        self.assertEqual(row["action_result"], "not_performed")
        self.assertEqual(row["authorized"], 1)
        self.assertEqual(row["action_taken"], 0)
        payload = json.loads(row["decision_value"])
        self.assertEqual(payload["attempt"], 2)
        self.assertEqual(payload["evidence_ref"], "ev/000-rejected_delete")
        self.assertEqual(payload["reason"], "target_unavailable")
        self.assertNotIn("device_operation_id", payload)

    def test_rejected_delete_uses_transmitted_authorization_source(self):
        """拒绝删除记录保存 CLI 透传来源，未授权记录仍使用 none。"""

        ctx = self._ctx({"delete_rejected": "user_explicit"})
        decision_id = records.save_rejected_delete(
            ctx, conversation_key="boss:contact:synthetic", result="not_performed",
            authorized=True,
        )
        row = ctx.connection.execute(
            "SELECT authorized, authorization_source FROM workflow_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()
        self.assertEqual((row["authorized"], row["authorization_source"]), (1, "user_explicit"))

    def test_rejects_unknown_result_value(self):
        """未知结果值属于调用错误，不得写入审计表。"""

        ctx = self._ctx()
        with self.assertRaises(records.RecordError):
            records.save_rejected_delete(
                ctx, conversation_key="boss:contact:synthetic",
                result="bogus", authorized=True,
            )


class AntiFraudModalRecoveryTests(unittest.TestCase):
    """验证已知防骗信息弹窗在 XML 与仅截图路径的精确恢复与拒绝边界。"""

    REF = ConversationRef(contact="合成联系人", company="合成公司")
    PACKAGE = "com.hpbr.bosszhipin"
    ACTIVITY = ".chat.single.activity.ChatRoomActivity"

    def _fraud_xml(
        self, *, title="求职防骗提醒", subtitle="谨防假offer", button="知道了",
        duplicate=False, extra="", container="dialog_root",
    ) -> str:
        """构造精确防骗弹窗合成 XML；可替换/缺失标题副标题或注入额外按钮。"""

        nodes = ""
        if title is not None:
            nodes += f'<node text="{title}"/>'
        if subtitle is not None:
            nodes += f'<node text="{subtitle}"/>'
        nodes += '<node text="请警惕冒充HR、虚假录用Offer等防骗提醒正文"/>'
        if button is not None:
            nodes += (
                f'<node text="{button}" clickable="true" '
                'bounds="[700,1300][900,1400]"/>'
            )
        if duplicate:
            nodes += (
                f'<node text="{button}" clickable="true" '
                'bounds="[700,1450][900,1550]"/>'
            )
        nodes += extra
        return (
            '<hierarchy>'
            '<node resource-id="chat_root">'
            '<node resource-id="tv_content_text" text="合成聊天消息"/>'
            '<node text="知道了" clickable="true" bounds="[10,10][210,110]"/>'
            '</node>'
            f'<node resource-id="{container}">{nodes}</node>'
            '</hierarchy>'
        )

    def _dialog_evidence(self, xml: str) -> RecoveryEvidence:
        """构造带精确弹窗 XML 的恢复证据。"""

        return RecoveryEvidence(
            page=PageState(PageKind.DIALOG, self.PACKAGE, self.ACTIVITY),
            ui_xml=xml, screenshot=b"synthetic-png", candidates=(),
        )

    def _chat_evidence(self) -> RecoveryEvidence:
        """构造关闭弹窗后回到合成的聊天页面证据。"""

        return RecoveryEvidence(
            page=PageState(PageKind.CHAT, self.PACKAGE, self.ACTIVITY),
            ui_xml='<hierarchy><node resource-id="tv_content_text" text="合成消息"/></hierarchy>',
            screenshot=b"synthetic-png", candidates=(),
        )

    def _visual_evidence(self) -> RecoveryEvidence:
        """构造 XML 不可用、仅截图且标记 visual_only 的证据。"""

        return RecoveryEvidence(
            page=PageState(
                PageKind.UNKNOWN, self.PACKAGE, self.ACTIVITY,
                ("visual_only", "chat_activity"),
            ),
            ui_xml="", screenshot=b"synthetic-png", candidates=(),
        )

    def _checkpoint(self):
        """构造内存断点替身，保留更新字段供断言。"""

        class _Checkpoint:
            def __init__(self):
                self.state = {}

            def update(self, stage, **fields):
                self.state.update({
                    key: value for key, value in fields.items() if value is not None
                })
                self.state["stage"] = stage

        return _Checkpoint()

    def _recovery(self, actions, *, checkpoint=None, settings=None, root=None):
        """构造只触碰临时/内存资源的恢复编排器。"""

        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        return UnreadRecovery(
            ctx=SimpleNamespace(
                remaining_seconds=lambda: 30.0, timeout_s=10.0,
                operation_id="op-modal",
            ),
            actions=actions,
            settings=settings or SimpleNamespace(),
            checkpoint=checkpoint or self._checkpoint(),
            evidence_root=Path(root or self._tempdir.name),
        )

    def test_xml_known_modal_closes_once_and_verifies_restored_chat(self):
        """XML 精确识别防骗弹窗后只点击弹窗内“知道了”一次并重读确认恢复。"""

        xml = self._fraud_xml()
        candidate = next(
            item for item in unread_recovery.dialog_candidates(xml)
            if item.bounds == (700, 1300, 900, 1400)
        )
        calls = []
        dialog_evidence = self._dialog_evidence(xml)
        chat_evidence = self._chat_evidence()
        package, activity = self.PACKAGE, self.ACTIVITY

        class _Actions:
            boss_package = package

            def __init__(self):
                self.evidence = [dialog_evidence, chat_evidence]

            def capture_recovery_evidence(self, *, timeout_s):
                return self.evidence.pop(0)

            def acknowledge_dialog(
                self, candidate_id, *, timeout_s, expected_label=None,
                expected_surface=None,
            ):
                calls.append((
                    candidate_id, expected_label, expected_surface,
                ))
                return DialogAcknowledgmentResult(
                    candidate_id=candidate_id,
                    page=PageState(PageKind.CHAT, package, activity),
                )

        actions = _Actions()
        recovery = self._recovery(actions)
        outcome = recovery.recover(
            expected_page=PageKind.CHAT, target=self.REF,
            stage="capture_read", reason="dialog_present",
        )

        self.assertTrue(outcome.recovered)
        self.assertEqual(outcome.page.kind, PageKind.CHAT)
        self.assertEqual(calls, [(
            candidate.candidate_id, "知道了", "anti_fraud_info",
        )])
        self.assertEqual(recovery.action_count, 1)
        self.assertEqual(recovery.attempts, 2)
        self.assertFalse(recovery.anti_fraud_dismissed)
        self.assertTrue(any(
            event.get("classification") == "anti_fraud_info_dialog"
            and event.get("surface") == "anti_fraud_info"
            for event in outcome.events
        ))

    def test_xml_unknown_similar_or_ambiguous_modal_never_auto_closes(self):
        """未知、相似文案、按钮缺失/重复或带确认按钮的弹窗一律零动作暂停。"""

        cases = (
            ("unknown", '<hierarchy><node resource-id="dialog_root">'
             '<node text="温馨提示"/><node text="知道了" clickable="true" '
             'bounds="[700,1300][900,1400]"/></node></hierarchy>'),
            ("subtitle_missing", self._fraud_xml(subtitle=None)),
            ("subtitle_wrong", self._fraud_xml(subtitle="谨防假Offer促销")),
            ("button_missing", self._fraud_xml(button=None)),
            ("button_duplicate", self._fraud_xml(duplicate=True)),
            ("extra_confirm", self._fraud_xml(extra='<node text="确认" clickable="true" '
                                              'bounds="[100,1500][300,1600]"/>')),
            ("resume_confirm", '<hierarchy><node resource-id="dialog_root">'
             '<node resource-id="mtitleview" text="确定发送附件简历吗"/>'
             '<node resource-id="ll_buttons"/>'
             '<node text="确定" clickable="true" bounds="[100,1300][300,1400]"/></node></hierarchy>'),
            ("login", '<hierarchy><node text="登录"/><node resource-id="dialog_root">'
             '<node text="知道了" clickable="true" bounds="[700,1300][900,1400]"/></node></hierarchy>'),
            ("payment", '<hierarchy><node resource-id="dialog_root">'
             '<node text="支付"/><node text="知道了" clickable="true" '
             'bounds="[700,1300][900,1400]"/></node></hierarchy>'),
        )
        for name, xml in cases:
            with self.subTest(case=name):
                action_calls = []
                dialog_evidence = self._dialog_evidence(xml)
                package = self.PACKAGE

                class _Actions:
                    boss_package = package

                    def capture_recovery_evidence(self, *, timeout_s):
                        return dialog_evidence

                    def acknowledge_dialog(self, *args, **kwargs):
                        action_calls.append((args, kwargs))
                        raise AssertionError("must not acknowledge unknown dialog")

                    def dismiss_anti_fraud_visual(self, **kwargs):
                        action_calls.append(((), kwargs))
                        raise AssertionError("must not visual dismiss")

                recovery = self._recovery(_Actions())
                outcome = recovery.recover(
                    expected_page=PageKind.CHAT, target=self.REF,
                    stage="capture_read", reason="dialog_present",
                )
                self.assertFalse(outcome.recovered)
                self.assertEqual(outcome.status, "paused")
                self.assertIn(outcome.reason, {
                    "recovery_unknown_dialog", "recovery_anti_fraud_ambiguous",
                })
                self.assertEqual(action_calls, [])
                self.assertEqual(recovery.action_count, 0)

    def test_xml_close_unverified_does_not_repeat_action(self):
        """点击后页面仍是同一防骗弹窗时停止并保留审计，不循环二次点击。"""

        xml = self._fraud_xml()
        calls = []
        dialog_evidence = self._dialog_evidence(xml)
        package, activity = self.PACKAGE, self.ACTIVITY

        class _Actions:
            boss_package = package

            def capture_recovery_evidence(self, *, timeout_s):
                return dialog_evidence

            def acknowledge_dialog(self, candidate_id, **kwargs):
                calls.append(candidate_id)
                return DialogAcknowledgmentResult(
                    candidate_id=candidate_id,
                    page=PageState(PageKind.DIALOG, package, activity),
                )

        recovery = self._recovery(_Actions())
        outcome = recovery.recover(
            expected_page=PageKind.CHAT, target=self.REF,
            stage="capture_read", reason="dialog_present",
        )

        self.assertFalse(outcome.recovered)
        self.assertEqual(outcome.reason, "anti_fraud_modal_close_unverified")
        self.assertEqual(len(calls), 1)
        self.assertEqual(recovery.action_count, 1)
        self.assertFalse(any(
            event.get("final_status") == "action_applied"
            and event.get("attempt") == 2 for event in outcome.events
        ))

    def test_visual_only_modal_dismisses_once_and_verifies_restored_page(self):
        """XML 持续为空时只按视觉合同确认精确弹窗，BACK 关闭一次后视觉确认恢复。"""

        action_calls = []
        visual_evidence = self._visual_evidence()
        package, activity = self.PACKAGE, self.ACTIVITY

        class _Actions:
            boss_package = package

            def __init__(self):
                self.evidence = [visual_evidence, visual_evidence]

            def capture_recovery_evidence(self, *, timeout_s):
                return self.evidence.pop(0)

            def dismiss_anti_fraud_visual(self, *, timeout_s):
                action_calls.append(timeout_s)
                return DialogAcknowledgmentResult(
                    candidate_id=ANTI_FRAUD_VISUAL_CANDIDATE_ID,
                    page=PageState(
                        PageKind.UNKNOWN, package, activity,
                        ("visual_only", "chat_activity"),
                    ),
                )

            def acknowledge_dialog(self, *args, **kwargs):
                raise AssertionError("visual path must not tap XML candidates")

        responses = [
            JsonCallResult(value={
                "anomaly": "anti_fraud_info_dialog",
                "candidate_id": ANTI_FRAUD_VISUAL_CANDIDATE_ID,
                "recovery_intent": "dismiss_dialog",
            }),
            JsonCallResult(value={
                "anomaly": "page_restored",
                "candidate_id": None,
                "recovery_intent": "stop",
            }),
        ]
        recovery = self._recovery(_Actions())
        with patch.object(
                unread_recovery, "request_json", side_effect=responses,
        ) as model, patch.object(
                unread_recovery, "validate_prompt_file",
                return_value=SimpleNamespace(valid=True, version="v6", text="p")):
            outcome = recovery.recover(
                expected_page=PageKind.CHAT, target=self.REF,
                stage="capture_read", reason="invalid_output",
            )

        self.assertTrue(outcome.recovered)
        self.assertEqual(outcome.page.kind, PageKind.CHAT)
        self.assertEqual(action_calls, [10.0])
        self.assertEqual(model.call_count, 2)
        self.assertEqual(recovery.action_count, 1)
        self.assertTrue(any(
            event.get("classification") == "page_restored_visual"
            for event in outcome.events
        ))
        # 视觉契约必须携带 PNG 且只允许固定关闭候选。
        first_request = model.call_args_list[0].args[2]
        self.assertTrue(first_request.visual_evidence_supplied)
        self.assertEqual(
            [item.candidate_id for item in first_request.candidates],
            [ANTI_FRAUD_VISUAL_CANDIDATE_ID],
        )
        self.assertEqual(first_request.allowed_recovery_intents, ["dismiss_dialog", "stop"])

    def test_visual_unknown_or_unconfirmed_modal_never_acts(self):
        """视觉模型拒绝、识别为其它弹窗或恢复前报告已恢复时零动作暂停。"""

        plans = (
            ({"anomaly": "blocking_dialog", "candidate_id": None, "recovery_intent": "stop"},
             "recovery_anti_fraud_not_confirmed"),
            ({"anomaly": "unknown_anomaly", "candidate_id": None, "recovery_intent": "stop"},
             "recovery_anti_fraud_not_confirmed"),
            ({"anomaly": "page_restored", "candidate_id": None, "recovery_intent": "stop"},
             "recovery_xml_unavailable"),
            ({"anomaly": "anti_fraud_info_dialog",
              "candidate_id": ANTI_FRAUD_VISUAL_CANDIDATE_ID,
              "recovery_intent": "stop"},
             "recovery_plan_rejected"),
        )
        for plan, expected_reason in plans:
            with self.subTest(plan=plan):
                calls = []
                visual_evidence = self._visual_evidence()
                package = self.PACKAGE

                class _Actions:
                    boss_package = package

                    def capture_recovery_evidence(self, *, timeout_s):
                        return visual_evidence

                    def dismiss_anti_fraud_visual(self, **kwargs):
                        calls.append("dismiss")
                        raise AssertionError("must not act without exact modal")

                recovery = self._recovery(_Actions())
                with patch.object(
                        unread_recovery, "request_json",
                        return_value=JsonCallResult(value=plan)), \
                        patch.object(
                            unread_recovery, "validate_prompt_file",
                            return_value=SimpleNamespace(valid=True, version="v6", text="p")):
                    outcome = recovery.recover(
                        expected_page=PageKind.CHAT, target=self.REF,
                        stage="capture_read", reason="invalid_output",
                    )
                self.assertFalse(outcome.recovered)
                self.assertEqual(outcome.status, "paused")
                self.assertEqual(outcome.reason, expected_reason)
                self.assertEqual(calls, [])
                self.assertEqual(recovery.action_count, 0)

    def test_visual_close_still_modal_stops_without_second_back(self):
        """仅截图关闭后模型仍报告防骗弹窗时不再重试 BACK，保守暂停。"""

        calls = []
        visual_evidence = self._visual_evidence()
        package, activity = self.PACKAGE, self.ACTIVITY

        class _Actions:
            boss_package = package

            def capture_recovery_evidence(self, *, timeout_s):
                return visual_evidence

            def dismiss_anti_fraud_visual(self, *, timeout_s):
                calls.append("back")
                return DialogAcknowledgmentResult(
                    candidate_id=ANTI_FRAUD_VISUAL_CANDIDATE_ID,
                    page=PageState(
                        PageKind.UNKNOWN, package, activity,
                        ("visual_only", "chat_activity"),
                    ),
                )

        modal_plan = JsonCallResult(value={
            "anomaly": "anti_fraud_info_dialog",
            "candidate_id": ANTI_FRAUD_VISUAL_CANDIDATE_ID,
            "recovery_intent": "dismiss_dialog",
        })
        recovery = self._recovery(_Actions())
        with patch.object(
                unread_recovery, "request_json", return_value=modal_plan), \
                patch.object(
                    unread_recovery, "validate_prompt_file",
                    return_value=SimpleNamespace(valid=True, version="v6", text="p")):
            outcome = recovery.recover(
                expected_page=PageKind.CHAT, target=self.REF,
                stage="capture_read", reason="invalid_output",
            )

        self.assertFalse(outcome.recovered)
        self.assertEqual(outcome.reason, "anti_fraud_modal_close_unverified")
        self.assertEqual(calls, ["back"])
        self.assertEqual(recovery.action_count, 1)

    def test_persisted_dismissed_flag_blocks_second_close_on_reopen_modal(self):
        """跨进程重读仍显示已关闭过的防骗弹窗时不再点击，保持审计暂停。"""

        xml = self._fraud_xml()
        dialog_evidence = self._dialog_evidence(xml)
        calls = []

        class _Actions:
            boss_package = self.PACKAGE

            def capture_recovery_evidence(self, *, timeout_s):
                return dialog_evidence

            def acknowledge_dialog(self, *args, **kwargs):
                calls.append((args, kwargs))
                raise AssertionError("must not replay anti-fraud dismissal")

        checkpoint = self._checkpoint()
        checkpoint.state.update({
            "anti_fraud_modal_dismissed": True,
            "target": target_payload(self.REF),
        })
        recovery = self._recovery(_Actions(), checkpoint=checkpoint)
        self.assertTrue(recovery.anti_fraud_dismissed)

        outcome = recovery.recover(
            expected_page=PageKind.CHAT, target=self.REF,
            stage="capture_read", reason="empty_ui",
        )

        self.assertFalse(outcome.recovered)
        self.assertEqual(outcome.reason, "anti_fraud_modal_close_unverified")
        self.assertEqual(calls, [])
        self.assertTrue(recovery.anti_fraud_dismissed)
        self.assertTrue(checkpoint.state["anti_fraud_modal_dismissed"])
        self.assertEqual(recovery.action_count, 0)

    def test_title_only_and_ambiguous_modal_never_act_or_clear_dismissed_flag(self):
        """只剩标题/副标题或缺失按钮的页面不动作，并保留已关闭待核对标记。"""

        title_only_xml = self._fraud_xml(button=None)
        title_only_evidence = self._dialog_evidence(title_only_xml)
        checkpoint = self._checkpoint()
        checkpoint.state.update({
            "anti_fraud_modal_dismissed": True,
            "target": target_payload(self.REF),
        })
        calls = []

        class _Actions:
            boss_package = self.PACKAGE

            def capture_recovery_evidence(self, *, timeout_s):
                return title_only_evidence

            def acknowledge_dialog(self, *args, **kwargs):
                calls.append((args, kwargs))
                raise AssertionError("must not close title-only modal")

            def dismiss_anti_fraud_visual(self, **kwargs):
                calls.append(((), kwargs))
                raise AssertionError("must not visual dismiss title-only modal")

        recovery = self._recovery(_Actions(), checkpoint=checkpoint)
        outcome = recovery.recover(
            expected_page=PageKind.CHAT, target=self.REF,
            stage="capture_read", reason="empty_ui",
        )

        self.assertFalse(outcome.recovered)
        self.assertEqual(outcome.reason, "recovery_anti_fraud_ambiguous")
        self.assertEqual(calls, [])
        self.assertTrue(recovery.anti_fraud_dismissed)
        self.assertTrue(checkpoint.state["anti_fraud_modal_dismissed"])

    def test_dismissed_flag_clears_only_after_confirmed_restored_chat_or_messages(self):
        """仅普通聊天/消息页且无弹窗、空层级或仅截图标记时清除已关闭标记。"""

        stale_pages = (
            PageState(PageKind.DIALOG, self.PACKAGE, self.ACTIVITY,
                      ("anti_fraud_info_dialog",)),
            PageState(PageKind.DIALOG, self.PACKAGE, self.ACTIVITY,
                      ("anti_fraud_info_ambiguous",)),
            PageState(PageKind.UNKNOWN, self.PACKAGE, self.ACTIVITY,
                      ("empty_hierarchy", "chat_activity")),
            PageState(PageKind.CHAT, self.PACKAGE, self.ACTIVITY,
                      ("empty_hierarchy", "chat_activity")),
            PageState(PageKind.CHAT, self.PACKAGE, self.ACTIVITY,
                      ("visual_restored",)),
            PageState(PageKind.CHAT, self.PACKAGE, self.ACTIVITY,
                      ("visual_only", "chat_activity")),
            PageState(PageKind.UNKNOWN, self.PACKAGE, self.ACTIVITY),
            PageState(PageKind.LOGIN, self.PACKAGE, ".LoginActivity"),
        )
        for page in stale_pages:
            with self.subTest(page=page):
                checkpoint = self._checkpoint()
                checkpoint.state.update({
                    "anti_fraud_modal_dismissed": True,
                    "target": target_payload(self.REF),
                })
                recovery = self._recovery(SimpleNamespace(), checkpoint=checkpoint)
                self.assertFalse(recovery.mark_anti_fraud_recovered(page))
                self.assertTrue(recovery.anti_fraud_dismissed)
                self.assertTrue(checkpoint.state["anti_fraud_modal_dismissed"])

        for page in (
            PageState(PageKind.CHAT, self.PACKAGE, self.ACTIVITY, ("chat_activity",)),
            PageState(PageKind.MESSAGES, self.PACKAGE, ".MainActivity"),
        ):
            with self.subTest(clean_page=page):
                checkpoint = self._checkpoint()
                checkpoint.state.update({
                    "anti_fraud_modal_dismissed": True,
                    "target": target_payload(self.REF),
                })
                recovery = self._recovery(SimpleNamespace(), checkpoint=checkpoint)
                self.assertTrue(recovery.mark_anti_fraud_recovered(page))
                self.assertFalse(recovery.anti_fraud_dismissed)
                self.assertFalse(checkpoint.state["anti_fraud_modal_dismissed"])

    def test_inspect_page_helper_keeps_flag_while_still_modal_or_title_only(self):
        """页面读取仍返回弹窗/歧义页时不清除已关闭标记，保持零点暂停边界。"""

        checkpoint = self._checkpoint()
        checkpoint.state.update({
            "anti_fraud_modal_dismissed": True,
            "target": target_payload(self.REF),
        })

        class _Actions:
            boss_package = self.PACKAGE

            def __init__(self, page):
                self.page = page

            def inspect_page(self, *, timeout_s):
                return self.page

        for page in (
            PageState(PageKind.DIALOG, self.PACKAGE, self.ACTIVITY,
                      ("anti_fraud_info_dialog",)),
            PageState(PageKind.DIALOG, self.PACKAGE, self.ACTIVITY,
                      ("anti_fraud_info_ambiguous",)),
            PageState(PageKind.UNKNOWN, self.PACKAGE, self.ACTIVITY,
                      ("empty_hierarchy", "chat_activity")),
        ):
            with self.subTest(page=page):
                recovery = self._recovery(_Actions(page), checkpoint=checkpoint)
                ctx = SimpleNamespace(remaining_seconds=lambda: 30.0,
                                      timeout_s=10.0, operation_id="op-modal")
                result = unread_capture._inspect_page_with_modal_recovery(
                    ctx, _Actions(page), self.REF, recovery=recovery,
                    stage="capture_inspect",
                )
                self.assertEqual(result, page)
                self.assertTrue(recovery.anti_fraud_dismissed)

        clean = PageState(PageKind.CHAT, self.PACKAGE, self.ACTIVITY, ("chat_activity",))
        recovery = self._recovery(_Actions(clean), checkpoint=checkpoint)
        unread_capture._inspect_page_with_modal_recovery(
            SimpleNamespace(remaining_seconds=lambda: 30.0, timeout_s=10.0,
                            operation_id="op-modal"),
            _Actions(clean), self.REF, recovery=recovery,
            stage="capture_inspect",
        )
        self.assertFalse(recovery.anti_fraud_dismissed)


class RecoveryStageRoutingTests(unittest.TestCase):
    """验证 XML 采集失败进入恢复时保留原触发阶段，不混淆恢复/日志定位。"""

    def test_scan_list_empty_hierarchy_routes_recovery_to_scan_list_stage(self):
        """scan_list 的 XML/空层级失败保持 recover_stage=scan_list。"""

        for reason in ("invalid_output", "command_failed", "empty_ui"):
            with self.subTest(reason=reason):
                runtime = _visual_runtime()
                runtime.ui_recovery = SimpleNamespace(
                    anti_fraud_dismissed=False, recover=None,
                )
                node = unread_graph._UnreadGraphNodes(runtime)
                error = BossActionError(
                    reason=reason, page=None, trace_id=None,
                    operation_id=runtime.ctx.operation_id,
                    effect_may_have_occurred=True,
                )
                with patch.object(
                    unread_nodes_entry, "_read_message_list", side_effect=error,
                ):
                    result = node.scan_list({
                        "stage": "list_ready", "filter_control_absent": False,
                    })
                self.assertEqual(result["recover_stage"], "scan_list")
                self.assertEqual(result["recover_expected_page"], "messages")
                self.assertEqual(result["recover_reason"], reason)
