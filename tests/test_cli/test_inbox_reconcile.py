"""验证 Inbox unknown-resume 核对的状态分类与原子记录收敛。"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from actions.boss import BossActionError, ConversationRef, ListPage, PageKind, PageState
from database.models import now_local
from tests.support.database import initialized_db
from workflows.boss import inbox_reconcile
from workflows.boss.inbox_reconcile import (
    InboxReconcileCapture,
    InboxReconcileTarget,
    apply_inbox_reconcile,
    entry_state_from_xml,
    find_reconcile_target,
    judge_inbox_reconcile_capture,
    resume_state_from_xml,
    run_inbox_reconcile_batch,
)
from workflows.context import RunContext
from workflows import records


_CONVERSATION = "boss:contact:reconcile-test"
_MESSAGE = "boss:unread:reconcile-test"


def _toolbar_xml(resume: str = "发简历", *, system_line: str = "", wechat: str = "换微信") -> str:
    """构造只含顶部三入口和可选系统行的合成聊天 XML。"""

    return (
        "<hierarchy><node resource-id=\"toolbar\">"
        "<node resource-id=\"mTextView\" text=\"换电话\" />"
        f"<node resource-id=\"mTextView\" text=\"{wechat}\" />"
        f"<node resource-id=\"mTextView\" text=\"{resume}\" />"
        "</node>"
        + (f"<node text=\"{system_line}\" />" if system_line else "")
        + "</hierarchy>"
    )


class ResumeStateTests(unittest.TestCase):
    """只读顶部标签到 reconcile 状态的映射。"""

    def test_executable_means_not_performed(self) -> None:
        self.assertEqual(resume_state_from_xml(_toolbar_xml("发简历")), "not_performed")

    def test_sent_or_requested_means_performed(self) -> None:
        self.assertEqual(resume_state_from_xml(_toolbar_xml("已发送")), "performed")
        self.assertEqual(resume_state_from_xml(_toolbar_xml("请求中")), "performed")

    def test_system_line_overrides_executable(self) -> None:
        self.assertEqual(
            resume_state_from_xml(_toolbar_xml("发简历", system_line="附件简历已发送")),
            "performed",
        )

    def test_missing_label_is_unknown(self) -> None:
        xml = _toolbar_xml().replace('text="换电话"', "")
        self.assertEqual(resume_state_from_xml(xml), "unknown")


class ReconcileBatchTests(unittest.TestCase):
    """批量恢复：取证顺序串行，XML 判定有界并行，结果顺序保持不变。"""

    def _target(self, item_id: str) -> InboxReconcileTarget:
        """构造不访问数据库的合成 reconcile 目标。"""

        return InboxReconcileTarget(
            item_id=item_id,
            conversation_key=f"boss:contact:{item_id}",
            followup_id=1,
            discovery_id=2,
            graph_action_id=3,
            ref=ConversationRef(contact="合成联系人", company="合成公司"),
        )

    def test_batch_runs_serial_capture_then_parallel_judgment(self) -> None:
        """两条证据先按顺序取证，再在两个线程中并行判定并保持输入顺序。"""

        first = self._target("item-1")
        second = self._target("item-2")
        xmls = {
            "item-1": _toolbar_xml("已发送"),
            "item-2": _toolbar_xml("发简历"),
        }
        captured: list[str] = []
        barrier = threading.Barrier(2, timeout=3)
        judge_threads: set[int] = set()

        def capture(target, *, actions, timeout_s):
            """模拟串行设备取证，记录顺序并返回保存的 XML 证据。"""

            captured.append(target.item_id)
            return InboxReconcileCapture(target=target, xml=xmls[target.item_id])

        def judge(capture_item):
            """用屏障证明两个判定确实并发执行。"""

            barrier.wait()
            judge_threads.add(threading.get_ident())
            return inbox_reconcile.judge_inbox_reconcile_capture(capture_item)

        with patch.object(
            inbox_reconcile, "capture_inbox_reconcile", side_effect=capture,
        ):
            results = run_inbox_reconcile_batch(
                [first, second], actions=object(), timeout_s=5,
                max_workers=2, judge=judge,
            )

        self.assertEqual(captured, ["item-1", "item-2"])
        self.assertEqual(len(judge_threads), 2)
        self.assertEqual([result.status for result in results],
                         ["performed", "not_performed"])
        self.assertEqual([result.resume_state for result in results],
                         ["performed", "not_performed"])

    def test_batch_without_total_timeout_captures_all_targets(self) -> None:
        """timeout_s=None 时整批不因总预算丢弃后续目标，单目标仍传有限超时。"""

        targets = [self._target("item-1"), self._target("item-2")]
        observed: list[tuple[str, float]] = []

        def capture(target, *, actions, timeout_s):
            """记录单目标取证仍收到有限的设备超时。"""

            observed.append((target.item_id, timeout_s))
            return InboxReconcileCapture(target=target, xml=_toolbar_xml("已发送"))

        with patch.object(
            inbox_reconcile, "capture_inbox_reconcile", side_effect=capture,
        ):
            results = run_inbox_reconcile_batch(
                targets, actions=object(), timeout_s=None,
                max_workers=2,
            )

        self.assertEqual([item for item, _timeout in observed],
                         ["item-1", "item-2"])
        self.assertTrue(all(timeout_s == 90.0 for _item, timeout_s in observed))
        self.assertEqual([result.status for result in results],
                         ["performed", "performed"])


class ReconcileFilterTests(unittest.TestCase):
    """验证激活筛选下 reconcile 的清除、条件恢复与真实失败原因。"""

    def _target(self) -> InboxReconcileTarget:
        """构造单个 reconcile 目标。"""

        return InboxReconcileTarget(
            item_id="item-filter", conversation_key="boss:contact:filter-reconcile",
            followup_id=1, discovery_id=2, graph_action_id=3,
            ref=ConversationRef(contact="合成联系人", company="合成公司"),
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
        """构造合成动作错误。"""

        return BossActionError(
            reason=reason, page=PageState(kind=PageKind.MESSAGES),
            trace_id=None, operation_id="op-reconcile-filter",
            effect_may_have_occurred=effect,
        )

    def _actions(self, *, active_mode: str | None = None,
                 clear_error: BossActionError | None = None,
                 restored=None):
        """构造按脚本清除/恢复筛选并返回聊天顶部 XML 的假动作。"""

        actions = MagicMock()
        actions.device.serial = "synthetic-serial"
        actions.inspect_page.return_value = PageState(kind=PageKind.MESSAGES)
        actions.read_conversation_list.return_value = self._page(
            active=True, mode=active_mode,
        )
        if clear_error is not None:
            actions.restore_conversation_filter.side_effect = [
                clear_error, self._page(active=True, mode=active_mode),
            ]
        else:
            actions.restore_conversation_filter.return_value = self._page(
                active=False, mode="all",
            )
        actions.locate_conversation.return_value = SimpleNamespace(
            status="found", summary=SimpleNamespace(ref=self._target().ref),
            budget_exhausted=False, scans=0,
        )
        actions.open_conversation.return_value = None
        actions.read_page_snapshot.return_value = (
            PageState(kind=PageKind.CHAT), _toolbar_xml("已发送"),
        )
        actions.return_to.return_value = PageState(kind=PageKind.MESSAGES)
        if restored is not None:
            actions.set_conversation_filter.side_effect = restored
        elif active_mode is not None:
            actions.set_conversation_filter.return_value = self._page(
                active=True, mode=active_mode,
            )
        return actions

    def test_filter_state_unknown_with_control_blocks_before_restore(self):
        """筛选控件存在但选中态不明时仍以 filter_state_unknown 阻断，不触发清除。"""

        actions = self._actions(active_mode=None)
        actions.read_conversation_list.return_value = self._page(active=None, mode=None)
        result = inbox_reconcile.run_inbox_reconcile(
            self._target(), actions=actions, timeout_s=5,
        )

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.reason, "filter_state_unknown")
        actions.restore_conversation_filter.assert_not_called()
        actions.locate_conversation.assert_not_called()

    def test_unknown_mode_clears_and_reports_not_restored(self):
        """模式未知时清除后保持未筛选并显式记录未恢复原模式。"""

        actions = self._actions(active_mode=None)
        result = inbox_reconcile.run_inbox_reconcile(
            self._target(), actions=actions, timeout_s=5,
        )

        self.assertEqual(result.status, "performed")
        self.assertEqual(result.filter_restore, "not_restored_original_mode_unknown")
        self.assertEqual(result.evidence["filter_restore"], "not_restored_original_mode_unknown")
        actions.restore_conversation_filter.assert_called_once()
        self.assertFalse(
            actions.restore_conversation_filter.call_args.kwargs["original_active"],
        )
        actions.set_conversation_filter.assert_not_called()
        actions.return_to.assert_called_once()

    def test_known_mode_reapplies_original_filter(self):
        """模式明确为 unread 时在返回列表后重新应用并确认。"""

        actions = self._actions(active_mode="unread")
        result = inbox_reconcile.run_inbox_reconcile(
            self._target(), actions=actions, timeout_s=5,
        )

        self.assertEqual(result.status, "performed")
        self.assertEqual(result.filter_restore, "restored")
        self.assertEqual(result.evidence["filter_restore"], "restored")
        actions.set_conversation_filter.assert_called_once()
        self.assertEqual(actions.set_conversation_filter.call_args.args[0], "unread")
        calls = [call[0] for call in actions.method_calls]
        self.assertLess(calls.index("return_to"), calls.index("set_conversation_filter"))

    def test_restore_failure_blocks_when_mode_known(self):
        """已知模式恢复失败或不确认返回 blocked/filter_restore_failed。"""

        for name, restored in (
            ("raises", self._error("filter_option_unavailable")),
            ("unconfirmed", None),
        ):
            with self.subTest(case=name):
                if name == "raises":
                    actions = self._actions(active_mode="read", restored=restored)
                else:
                    actions = self._actions(active_mode="read")
                    actions.set_conversation_filter.return_value = self._page(
                        active=False, mode="all",
                    )
                result = inbox_reconcile.run_inbox_reconcile(
                    self._target(), actions=actions, timeout_s=5,
                )
                self.assertEqual(result.status, "blocked")
                self.assertEqual(result.reason, "filter_restore_failed")
                self.assertEqual(result.filter_restore, "failed")

    def test_clear_failure_returns_real_reason(self):
        """清除抛错或结果未确认时返回真实原因，不误用筛选入口。"""

        cases = (
            ("control_missing", "filter_cancel_control_unavailable", False),
            ("panel_covered", "filter_cancel_control_unavailable", False),
            ("clear_unconfirmed_raise", "filter_restore_unconfirmed", True),
        )
        for name, reason, effect in cases:
            with self.subTest(case=name):
                actions = self._actions(
                    active_mode=None, clear_error=self._error(reason, effect=effect),
                )
                result = inbox_reconcile.run_inbox_reconcile(
                    self._target(), actions=actions, timeout_s=5,
                )
                self.assertEqual(result.status, "blocked")
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.filter_restore, "restored")
                actions.set_conversation_filter.assert_not_called()

        actions = self._actions(active_mode=None)
        actions.restore_conversation_filter.return_value = self._page(active=True, mode=None)
        result = inbox_reconcile.run_inbox_reconcile(
            self._target(), actions=actions, timeout_s=5,
        )
        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.reason, "filter_clear_unconfirmed")
        self.assertEqual(result.filter_restore, "restored")


class ReconcileRecordTests(unittest.TestCase):
    """一条 unread_resume unknown 的 discovery/graph/followup 原子收敛。"""

    def _seed(self, conn, action_type: str = "unread_resume") -> tuple[int, int, int]:
        now = now_local().isoformat()
        conn.execute(
            "INSERT INTO operation_records(operation_id, workflow_id, started_at)"
            " VALUES (?,?,?)",
            ("op-reconcile-test", "unread_hr", now),
        )
        discovery_value = {
            "version": 1,
            "state": "unknown",
            "conversation_key": _CONVERSATION,
            "observation": {
                "ref": {
                    "company": "示例公司", "contact": "张三",
                    "job": "后端工程师", "identity_ambiguous": False,
                },
            },
        }
        discovery = conn.execute(
            "INSERT INTO workflow_decisions(operation_id, workflow_id, decision_type,"
            " subject_type, subject_key, decision_value, authorized, authorization_source,"
            " action_taken, action_result, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("op-reconcile-test", "unread_hr", "unread_discovery", "capture",
             "boss:capture:reconcile-test", json.dumps(discovery_value), 1, "none",
             0, "unknown", now, now),
        ).lastrowid
        graph_value = {
            "version": 1,
            "state": "unknown", "action_type": action_type, "transitions": [],
            "reconcile_attempts": 0,
        }
        graph = conn.execute(
            "INSERT INTO workflow_decisions(operation_id, workflow_id, decision_type,"
            " subject_type, subject_key, decision_value, authorized, authorization_source,"
            " action_taken, action_result, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("op-reconcile-test", "unread_hr", "graph_action", "conversation",
             _CONVERSATION, json.dumps(graph_value), 1, "none", 1, "unknown", now, now),
        ).lastrowid
        followup_value = {
            "version": 1,
            "state": "pending", "conversation_key": _CONVERSATION,
            "message_key": _MESSAGE, "unknown_action_type": action_type,
        }
        followup = conn.execute(
            "INSERT INTO workflow_decisions(operation_id, workflow_id, decision_type,"
            " subject_type, subject_key, decision_value, authorized, authorization_source,"
            " action_taken, action_result, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("op-reconcile-test", "unread_hr", "hr_followup", "message",
             _MESSAGE, json.dumps(followup_value), 0, "none", 0, "pending", now, now),
        ).lastrowid
        conn.commit()
        return int(discovery), int(graph), int(followup)

    def test_find_target_and_reconcile_performed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = initialized_db(Path(directory) / "reconcile.sqlite3")
            try:
                discovery_id, graph_id, followup_id = self._seed(conn)
                target = find_reconcile_target(
                    conn,
                    {"item_id": "item", "conversation_key": _CONVERSATION,
                     "followup_id": followup_id},
                )
                self.assertIsInstance(target, InboxReconcileTarget)
                self.assertEqual(target.discovery_id, discovery_id)
                self.assertEqual(target.graph_action_id, graph_id)
                self.assertEqual(target.ref.contact, "张三")

                ctx = RunContext(connection=conn, operation_id="op-reconcile-run", max_seconds=90)
                changed = records.reconcile_unknown_unread_resume(
                    ctx,
                    discovery_id=discovery_id,
                    graph_action_id=graph_id,
                    followup_id=followup_id,
                    subject_key=_CONVERSATION,
                    result="performed",
                    evidence={"source": "inbox_reconcile", "resume_state": "performed"},
                    note="reconciled_resume_performed",
                )
                self.assertTrue(changed)
                discovery = conn.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (discovery_id,),
                ).fetchone()
                self.assertEqual(discovery[0], "performed")
                self.assertEqual(json.loads(discovery[1])["reconciled_from"], "unknown")
                graph = conn.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (graph_id,),
                ).fetchone()
                self.assertEqual(graph[0], "performed")
                self.assertEqual(json.loads(graph[1])["state"], "performed")
                followup = conn.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (followup_id,),
                ).fetchone()
                self.assertEqual(followup[0], "dismissed")
                self.assertEqual(records.unresolved_unread_discoveries(conn), [])
            finally:
                conn.close()

    def test_wechat_unknown_reconcile_performed_and_unblocks_discovery(self) -> None:
        """unread_wechat_entry unknown 经正式 reconcile 路径收敛且不残留 discovery。"""

        self.assertEqual(
            entry_state_from_xml(_toolbar_xml(wechat="换微信"), "unread_wechat_entry"),
            "not_performed")
        self.assertEqual(
            entry_state_from_xml(_toolbar_xml(wechat="请求中"), "unread_wechat_entry"),
            "performed")
        with tempfile.TemporaryDirectory() as directory:
            conn = initialized_db(Path(directory) / "reconcile.sqlite3")
            try:
                discovery_id, graph_id, followup_id = self._seed(
                    conn, action_type="unread_wechat_entry")
                item = {
                    "item_id": "item", "conversation_key": _CONVERSATION,
                    "followup_id": followup_id,
                    "unknown_action_type": "unread_wechat_entry",
                }
                target = find_reconcile_target(conn, item)
                self.assertIsNotNone(target)
                self.assertEqual(target.action_type, "unread_wechat_entry")
                self.assertEqual(target.discovery_id, discovery_id)
                self.assertEqual(target.graph_action_id, graph_id)
                judged = judge_inbox_reconcile_capture(InboxReconcileCapture(
                    target=target, xml=_toolbar_xml(resume="已发送", wechat="请求中"),
                ))
                self.assertEqual(judged.status, "performed")
                ctx = RunContext(connection=conn, operation_id="op-reconcile-wechat", max_seconds=90)
                applied = apply_inbox_reconcile(ctx, target, judged)
                self.assertTrue(applied)
                rows = {
                    row["id"]: row for row in conn.execute(
                        "SELECT id, action_result, decision_value FROM workflow_decisions"
                        " WHERE decision_type IN ('graph_action','unread_discovery')"
                    )
                }
                self.assertEqual(rows[graph_id]["action_result"], "performed")
                self.assertEqual(json.loads(rows[graph_id]["decision_value"])["state"], "performed")
                self.assertEqual(rows[discovery_id]["action_result"], "performed")
                followup = conn.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (followup_id,),
                ).fetchone()
                self.assertEqual(followup["action_result"], "answered")
                self.assertEqual(json.loads(followup["decision_value"])["resolution"], "performed")
                self.assertEqual(records.unresolved_unread_discoveries(conn), [])
                # 重复收敛幂等：终态不反转、不重建设备或审计冲突。
                self.assertTrue(apply_inbox_reconcile(ctx, target, judged))
                self.assertEqual(records.unresolved_unread_discoveries(conn), [])
            finally:
                conn.close()

    def test_executable_wechat_unknown_on_closed_old_operation_not_performed(self) -> None:
        """旧 operation 已关闭时 executable 仍收敛为 not_performed，不依赖 open 状态。"""

        for action_type in (
            "unread_wechat_entry",
            "unread_wechat_confirm",
            "unread_phone_entry",
            "unread_phone_confirm",
        ):
            with self.subTest(action_type=action_type), tempfile.TemporaryDirectory() as directory:
                conn = initialized_db(Path(directory) / "reconcile.sqlite3")
                try:
                    discovery_id, graph_id, followup_id = self._seed(conn, action_type=action_type)
                    conn.execute(
                        "UPDATE operation_records SET final_status = 'completed', ended_at = ?"
                        " WHERE operation_id = 'op-reconcile-test'", (now_local().isoformat(),),
                    )
                    conn.commit()
                    item = {
                        "item_id": "item", "conversation_key": _CONVERSATION,
                        "followup_id": followup_id, "unknown_action_type": action_type,
                    }
                    target = find_reconcile_target(conn, item)
                    self.assertIsNotNone(target)
                    self.assertEqual(target.action_type, action_type)
                    judged = judge_inbox_reconcile_capture(InboxReconcileCapture(
                        target=target, xml=_toolbar_xml()))
                    self.assertEqual(judged.status, "not_performed")
                    ctx = RunContext(
                        connection=conn, operation_id=f"op-reconcile-{action_type}", max_seconds=90)
                    self.assertTrue(apply_inbox_reconcile(ctx, target, judged))
                    self.assertEqual(records.unresolved_unread_discoveries(conn), [])
                    discovery = conn.execute(
                        "SELECT action_result FROM workflow_decisions WHERE id = ?",
                        (discovery_id,),
                    ).fetchone()
                    graph = conn.execute(
                        "SELECT action_result FROM workflow_decisions WHERE id = ?",
                        (graph_id,),
                    ).fetchone()
                    followup = conn.execute(
                        "SELECT action_result FROM workflow_decisions WHERE id = ?",
                        (followup_id,),
                    ).fetchone()
                    self.assertEqual(discovery["action_result"], "not_performed")
                    self.assertEqual(graph["action_result"], "not_performed")
                    self.assertEqual(followup["action_result"], "dismissed")
                finally:
                    conn.close()

    def test_not_performed_is_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = initialized_db(Path(directory) / "reconcile.sqlite3")
            try:
                discovery_id, graph_id, followup_id = self._seed(conn)
                ctx = RunContext(connection=conn, operation_id="op-reconcile-run", max_seconds=90)
                records.reconcile_unknown_unread_resume(
                    ctx,
                    discovery_id=discovery_id,
                    graph_action_id=graph_id,
                    followup_id=followup_id,
                    subject_key=_CONVERSATION,
                    result="not_performed",
                    evidence={"source": "inbox_reconcile", "resume_state": "not_performed"},
                    note="reconciled_resume_not_performed",
                )
                discovery = conn.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (discovery_id,),
                ).fetchone()
                self.assertEqual(discovery[0], "not_performed")
                self.assertEqual(records.unresolved_unread_discoveries(conn), [])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
