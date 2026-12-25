"""Inbox unknown 动作与 unknown 发送只读核对收敛单元测试。"""

import json
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from actions.boss.messages import ConversationRef
from cli.main import main
from config.settings import Settings
from database.queries import get_inbox_item, open_db, transaction
from tests.support.database import initialized_db
from workflows import records


class TestInboxVerifyUnknownAction(unittest.TestCase):
    """Inbox verify 可只读核对顶部入口 unknown 待办并安全结清或保持 pending。"""

    CONVERSATION = "boss:contact:synthetic-verify-wechat"
    MESSAGE = "boss:unread:synthetic-verify-wechat"
    OBSERVATION = "boss:observation:synthetic-verify-wechat"

    def _seed(self, path: Path, *, reply_reservation: bool = False) -> None:
        """建立 status=reconcile 的合成待办及对应 discovery/graph/followup。"""

        connection = initialized_db(path)
        now = "2026-12-20T09:00:00+08:00"
        with transaction(connection):
            connection.execute(
                "INSERT INTO hr_conversations (conversation_key, platform, contact_name, company, position, created_at, updated_at)"
                " VALUES (?, 'boss', '合成联系人', '合成公司', '合成职位', ?, ?)",
                (self.CONVERSATION, now, now),
            )
            connection.execute(
                "INSERT INTO hr_messages (message_key, conversation_key, platform, direction, message_type, content, classification, observed_at)"
                " VALUES (?, ?, 'boss', 'inbound', 'text', '合成入站消息', 'unread_hr_evidence_v1', ?)",
                (self.MESSAGE, self.CONVERSATION, now),
            )
            connection.execute(
                "INSERT INTO operation_records (operation_id, platform, workflow_id, started_at)"
                " VALUES ('op-old-verify', 'boss', 'unread_hr', ?)", (now,),
            )
            discovery_value = {
                "version": 1, "state": "unknown", "conversation_key": self.CONVERSATION,
                "observation": {"ref": {
                    "company": "合成公司", "contact": "合成联系人",
                    "job": "合成职位", "identity_ambiguous": False,
                }},
            }
            connection.execute(
                "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type,"
                " subject_key, decision_value, authorized, authorization_source, action_taken, action_result,"
                " created_at, updated_at) VALUES ('op-old-verify', 'unread_hr', 'unread_discovery',"
                " 'capture', ?, ?, 1, 'none', 1, 'unknown', ?, ?)",
                (self.OBSERVATION, json.dumps(discovery_value, ensure_ascii=False), now, now),
            )
            graph_value = {
                "version": 1, "state": "unknown", "action_type": "unread_wechat_entry",
                "transitions": [], "reconcile_attempts": 0,
            }
            connection.execute(
                "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type,"
                " subject_key, decision_value, authorized, authorization_source, action_taken, action_result,"
                " created_at, updated_at) VALUES ('op-old-verify', 'unread_hr', 'graph_action',"
                " 'conversation', ?, ?, 0, 'none', 1, 'unknown', ?, ?)",
                (self.CONVERSATION, json.dumps(graph_value, ensure_ascii=False), now, now),
            )
            followup_value = {
                "version": 1, "state": "pending", "conversation_key": self.CONVERSATION,
                "message_key": self.MESSAGE, "reason_codes": ["unknown_action"],
                "unknown_action_type": "unread_wechat_entry",
            }
            connection.execute(
                "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type,"
                " subject_key, decision_value, authorized, authorization_source, action_taken, action_result,"
                " created_at, updated_at) VALUES ('op-old-verify', 'unread_hr', 'hr_followup',"
                " 'message', ?, ?, 0, 'none', 0, 'pending', ?, ?)",
                (self.MESSAGE, json.dumps(followup_value, ensure_ascii=False), now, now),
            )
            if reply_reservation:
                reply_payload = {
                    "version": 1, "state": "unknown", "conversation_key": self.CONVERSATION,
                    "message_key": self.MESSAGE, "followup_id": 1,
                }
                connection.execute(
                    "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type,"
                    " subject_key, decision_value, authorized, authorization_source, action_taken, action_result,"
                    " created_at, updated_at) VALUES ('op-old-verify', 'unread_hr', 'hr_followup_reply',"
                    " 'message', ?, ?, 1, 'user_explicit', 1, 'unknown', ?, ?)",
                    (self.MESSAGE, json.dumps(reply_payload, ensure_ascii=False), now, now),
                )
        connection.close()

    def _xml(self, wechat: str | None = "换微信") -> str:
        """构造只含顶部三入口的合成聊天 XML；None 表示缺失微信标签。"""

        wechat_node = (
            f'<node resource-id="mTextView" text="{wechat}" />'
            if wechat is not None else ""
        )
        return (
            '<hierarchy><node resource-id="toolbar">'
            '<node resource-id="mTextView" text="换电话" />'
            f'{wechat_node}'
            '<node resource-id="mTextView" text="发简历" />'
            '</node></hierarchy>'
        )

    def _run(self, path: Path, xml: str):
        """以替身设备/动作调用真实 inbox verify CLI，记录动作调用轨迹。"""

        from actions.boss import PageKind, PageState

        class _Actions:
            boss_package = "com.hpbr.bosszhipin"

            def __init__(self):
                self.device = SimpleNamespace(serial="synthetic-serial")
                self.calls: list[tuple] = []

            def inspect_page(self, *, timeout_s):
                self.calls.append(("inspect_page",))
                return PageState(kind=PageKind.CHAT, package=self.boss_package)

            def read_conversation(self, *, timeout_s, expected_ref=None):
                self.calls.append(("read_conversation",))
                return SimpleNamespace(messages=())

            def read_page_snapshot(self, *, timeout_s):
                self.calls.append(("read_page_snapshot",))
                return PageState(kind=PageKind.CHAT, package=self.boss_package), xml

            def return_to(self, target, *, timeout_s):
                self.calls.append(("return_to", target))
                return PageState(kind=PageKind.MESSAGES, package=self.boss_package)

        fake = _Actions()
        with tempfile.TemporaryDirectory() as directory, patch(
            "cli.main.load_settings",
            return_value=Settings(db_path=str(path), trace_log_dir=directory),
        ), patch("actions.device.AndroidAdbDevice"), patch(
            "actions.device.TraceContext.create", return_value=object(),
        ), patch("actions.boss.BossActions", return_value=fake), patch(
            "workflows.records.acquire_device_hold",
            return_value=SimpleNamespace(release=lambda: None),
        ), patch("sys.stdout", new_callable=StringIO) as stdout:
            code = main([
                "inbox", "verify", self.MESSAGE, "--serial", "synthetic-serial",
            ])
        return code, json.loads(stdout.getvalue()), fake

    def _rows(self, path: Path) -> dict[str, tuple]:
        """读取三类合成记录的 action_result 与 payload。"""

        connection = open_db(path, initialize=False, create=False)
        try:
            rows = connection.execute(
                "SELECT decision_type, action_result, decision_value FROM workflow_decisions"
                " WHERE decision_type IN ('graph_action','unread_discovery','hr_followup')"
                " ORDER BY id"
            ).fetchall()
            return {row["decision_type"]: (row["action_result"], json.loads(row["decision_value"]))
                    for row in rows}
        finally:
            connection.close()

    def test_wechat_requested_or_done_verifies_and_reconciles_three_records(self):
        """顶部微信 requested/done 在只读核对后结清 action/followup/discovery。"""

        for label in ("请求中", "已交换"):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "verify.sqlite3"
                self._seed(path)
                code, payload, fake = self._run(path, self._xml(label))
                self.assertEqual(code, 0)
                self.assertEqual(payload["status"], "verified")
                self.assertEqual(payload["counts"]["verified"], 1)
                self.assertEqual(
                    fake.calls,
                    [("inspect_page",), ("read_conversation",), ("read_page_snapshot",), ("return_to", "messages")],
                )
                rows = self._rows(path)
                self.assertEqual(rows["graph_action"][0], "performed")
                self.assertEqual(rows["unread_discovery"][0], "performed")
                self.assertEqual(rows["hr_followup"][0], "answered")
                self.assertEqual(rows["hr_followup"][1]["resolution"], "performed")
                connection = open_db(path, initialize=False, create=False)
                try:
                    self.assertEqual(records.unresolved_unread_discoveries(connection), [])
                    self.assertEqual(
                        get_inbox_item(connection, self.CONVERSATION)["status"], "closed")
                    operation = connection.execute(
                        "SELECT final_status, final_reason, ended_at FROM operation_records"
                        " WHERE operation_id LIKE 'inbox-verify-%' ORDER BY rowid DESC LIMIT 1"
                    ).fetchone()
                    self.assertEqual(operation["final_status"], "completed")
                    self.assertIsNone(operation["final_reason"])
                    self.assertIsNotNone(operation["ended_at"])
                finally:
                    connection.close()

    def test_wechat_not_proven_stays_pending_with_action_not_proven(self):
        """标签无法证明 requested/done 时保持 pending、记录核对原因，不误报护栏。"""

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verify.sqlite3"
            self._seed(path)
            code, payload, fake = self._run(path, self._xml(None))
            self.assertEqual(code, 1)
            self.assertEqual(payload["status"], "unverified")
            self.assertEqual(payload["reason"], "action_not_proven")
            self.assertNotEqual(payload["reason"], "hr_followup_reply_unresolved")
            self.assertEqual(
                fake.calls,
                [("inspect_page",), ("read_conversation",), ("read_page_snapshot",), ("return_to", "messages")],
            )
            rows = self._rows(path)
            self.assertEqual(rows["graph_action"][0], "unknown")
            self.assertEqual(rows["unread_discovery"][0], "unknown")
            self.assertEqual(rows["hr_followup"][0], "pending")
            self.assertEqual(
                rows["hr_followup"][1]["verification"]["reason_code"], "action_not_proven")
            connection = open_db(path, initialize=False, create=False)
            try:
                self.assertEqual(get_inbox_item(connection, self.MESSAGE)["status"], "reconcile")
                operation = connection.execute(
                    "SELECT final_status, final_reason FROM operation_records"
                    " WHERE operation_id LIKE 'inbox-verify-%' ORDER BY rowid DESC LIMIT 1"
                ).fetchone()
                self.assertEqual(operation["final_status"], "unverified")
                self.assertEqual(operation["final_reason"], "action_not_proven")
            finally:
                connection.close()

    def test_true_reply_reservation_still_blocks_verify_before_device(self):
        """存在真实 hr_followup_reply 未决预占时仍返回 hr_followup_reply_unresolved。"""

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verify.sqlite3"
            self._seed(path, reply_reservation=True)
            code, payload, fake = self._run(path, self._xml("请求中"))
            self.assertEqual(code, 1)
            self.assertEqual(payload["reason"], "hr_followup_reply_unresolved")
            self.assertEqual(fake.calls, [])


class TestInboxVerifyUnknownSend(unittest.TestCase):
    """Inbox verify 按完整只读证据收敛 unknown_send 或保持 pending。"""

    CONVERSATION = "boss:contact:synthetic-verify-send"
    OBSERVATION = "boss:observation:synthetic-verify-send"
    REPLY_TEXT = "合成回复原文"

    def _base_messages(self):
        """构造只含目标入站的基础合成消息列表。"""

        from actions.boss.messages import Message, MessageDirection, MessageType

        return [Message(
            message_id="in-1", direction=MessageDirection.INBOUND,
            type=MessageType.TEXT, content="合成入站问题",
        )]

    def _message(self, message_id, direction, content):
        """构造合成文本消息。"""

        from actions.boss.messages import Message, MessageType

        return Message(
            message_id=message_id, direction=direction, type=MessageType.TEXT,
            content=content,
        )

    def _ref(self):
        """构造与已存会话身份一致的合成引用。"""

        return ConversationRef(
            contact="合成联系人", company="合成公司", job="合成职位",
        )

    def _target_key(self, messages):
        """按采集同一消息键规则计算目标入站键。"""

        from workflows.boss.unread_capture import _target_message_key

        return _target_message_key(
            list(messages), ref=self._ref(), conversation_key=self.CONVERSATION,
            history_start=False,
        )

    def _view(self, messages, *, tail=True):
        """包装为带上下文引用的合成聊天视口。"""

        from actions.boss.messages import ConversationView

        return ConversationView(
            ref=None, messages=tuple(messages), read_scope="current_viewport",
            latest_tail_visible=tail, history_start_visible=False,
            context_ref="synthetic-context-ref",
        )

    def _seed(self, path: Path) -> str:
        """建立 unknown_send 待办、hr_reply、graph_action 与 discovery 记录。"""


        target_key = self._target_key(self._base_messages())
        connection = initialized_db(path)
        now = "2026-12-25T09:00:00+08:00"
        try:
            with transaction(connection):
                connection.execute(
                    "INSERT INTO hr_conversations (conversation_key, platform, contact_name,"
                    " company, position, created_at, updated_at)"
                    " VALUES (?, 'boss', '合成联系人', '合成公司', '合成职位', ?, ?)",
                    (self.CONVERSATION, now, now),
                )
                connection.execute(
                    "INSERT INTO hr_messages (message_key, conversation_key, platform,"
                    " direction, message_type, content, classification, observed_at)"
                    " VALUES (?, ?, 'boss', 'inbound', 'text', '合成入站问题',"
                    " 'unread_hr_evidence_v1', ?)",
                    (target_key, self.CONVERSATION, now),
                )
                connection.execute(
                    "INSERT INTO operation_records (operation_id, platform, workflow_id,"
                    " started_at) VALUES ('op-old-send', 'boss', 'unread_hr', ?)", (now,),
                )
                discovery_value = {
                    "version": 1, "state": "unknown", "platform": "boss",
                    "conversation_key": self.CONVERSATION,
                    "observation": {"ref": {
                        "company": "合成公司", "contact": "合成联系人",
                        "job": "合成职位", "identity_ambiguous": False,
                    }},
                }
                connection.execute(
                    "INSERT INTO workflow_decisions (operation_id, workflow_id,"
                    " decision_type, subject_type, subject_key, decision_value, authorized,"
                    " authorization_source, action_taken, action_result, created_at, updated_at)"
                    " VALUES ('op-old-send', 'unread_hr', 'unread_discovery', 'capture', ?, ?,"
                    " 1, 'none', 1, 'unknown', ?, ?)",
                    (self.OBSERVATION, json.dumps(discovery_value, ensure_ascii=False),
                     now, now),
                )
                reply_value = {
                    "version": 1, "state": "unknown", "reply_text": self.REPLY_TEXT,
                }
                connection.execute(
                    "INSERT INTO workflow_decisions (operation_id, workflow_id,"
                    " decision_type, subject_type, subject_key, decision_value, authorized,"
                    " authorization_source, action_taken, action_result, created_at, updated_at)"
                    " VALUES ('op-old-send', 'unread_hr', 'hr_reply', 'message', ?, ?,"
                    " 1, 'policy_default', 1, 'unknown', ?, ?)",
                    (target_key, json.dumps(reply_value, ensure_ascii=False), now, now),
                )
                for action_type, state, action_result, action_taken, transitions in (
                    ("unread_reply_input", "reserved", "pending", 0, []),
                    ("unread_reply_send", "unknown", "unknown", 1, [
                        {"from": "reserved", "to": "unknown", "at": now, "observed": False},
                    ]),
                ):
                    graph_value = {
                        "version": 1, "state": state, "action_type": action_type,
                        "subject_type": "message", "subject_key": target_key,
                        "transitions": transitions, "reconcile_attempts": 0,
                    }
                    connection.execute(
                        "INSERT INTO workflow_decisions (operation_id, workflow_id,"
                        " decision_type, subject_type, subject_key, decision_value,"
                        " authorized, authorization_source, action_taken, action_result,"
                        " created_at, updated_at)"
                        " VALUES ('op-old-send', 'unread_hr', 'graph_action', 'message',"
                        " ?, ?, 0, 'none', ?, ?, ?, ?)",
                        (target_key, json.dumps(graph_value, ensure_ascii=False),
                         action_taken, action_result, now, now),
                    )
                followup_value = {
                    "version": 1, "state": "pending",
                    "conversation_key": self.CONVERSATION,
                    "message_key": target_key, "reason_codes": ["unknown_send"],
                    "unknown_action_type": "unread_reply_send",
                }
                connection.execute(
                    "INSERT INTO workflow_decisions (operation_id, workflow_id,"
                    " decision_type, subject_type, subject_key, decision_value, authorized,"
                    " authorization_source, action_taken, action_result, created_at, updated_at)"
                    " VALUES ('op-old-send', 'unread_hr', 'hr_followup', 'message', ?, ?,"
                    " 0, 'none', 0, 'pending', ?, ?)",
                    (target_key, json.dumps(followup_value, ensure_ascii=False), now, now),
                )
        finally:
            connection.close()
        return target_key

    def _run(self, path: Path, target_key: str, view, *, locate="found",
             locate_sequence=None, scroll_views=None):
        """以替身动作调用真实 inbox verify CLI，记录只读动作轨迹。"""

        from actions.boss import PageKind, PageState

        class _Actions:
            boss_package = "com.hpbr.bosszhipin"

            def __init__(self):
                self.device = SimpleNamespace(serial="synthetic-serial")
                self.calls = []
                self.scrolls = list(scroll_views or [])
                self.locate_statuses = list(locate_sequence or [locate])

            def inspect_page(self, *, timeout_s):
                self.calls.append(("inspect_page",))
                return PageState(kind=PageKind.CHAT, package=self.boss_package)

            def locate_message(self, *, timeout_s, ref=None):
                self.calls.append(("locate_message",))
                status = (
                    self.locate_statuses.pop(0) if len(self.locate_statuses) > 1
                    else self.locate_statuses[0]
                )
                return SimpleNamespace(status=status)

            def read_conversation(self, *, timeout_s, expected_ref=None):
                self.calls.append(("read_conversation",))
                return view

            def scroll_conversation(self, direction, *, timeout_s, expected_ref=None):
                self.calls.append(("scroll_conversation", direction))
                return self.scrolls.pop(0)

            def return_to(self, target, *, timeout_s):
                self.calls.append(("return_to", target))
                return PageState(kind=PageKind.MESSAGES, package=self.boss_package)

        fake = _Actions()
        with tempfile.TemporaryDirectory() as directory, patch(
            "cli.main.load_settings",
            return_value=Settings(db_path=str(path), trace_log_dir=directory),
        ), patch("actions.device.AndroidAdbDevice"), patch(
            "actions.device.TraceContext.create", return_value=object(),
        ), patch("actions.boss.BossActions", return_value=fake), patch(
            "workflows.records.acquire_device_hold",
            return_value=SimpleNamespace(release=lambda: None),
        ), patch("sys.stdout", new_callable=StringIO) as stdout:
            code = main([
                "inbox", "verify", target_key, "--serial", "synthetic-serial",
            ])
        return code, json.loads(stdout.getvalue()), fake

    def _states(self, path: Path):
        """读取四类关联记录的状态与载荷。"""

        connection = open_db(path, initialize=False, create=False)
        try:
            rows = {}
            for row in connection.execute(
                "SELECT id, decision_type, action_result, decision_value"
                " FROM workflow_decisions WHERE decision_type IN"
                " ('graph_action','unread_discovery','hr_followup','hr_reply') ORDER BY id"
            ):
                rows.setdefault(row["decision_type"], []).append(
                    (row["action_result"], json.loads(row["decision_value"])),
                )
            unresolved = records.unresolved_unread_discoveries(connection)
            outbound_count = connection.execute(
                "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'"
            ).fetchone()[0]
            item = get_inbox_item(connection, self.CONVERSATION)
            return rows, unresolved, outbound_count, item
        finally:
            connection.close()

    def test_zero_matches_converges_not_performed_and_unblocks_admission(self):
        """尾部完整且目标后无匹配出站时收敛为未发出，不写消息并解除 discovery。"""

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verify.sqlite3"
            target_key = self._seed(path)
            code, payload, _fake = self._run(
                path, target_key, self._view(self._base_messages()),
            )
            self.assertEqual(code, 0, payload)
            self.assertEqual(payload["status"], "verified")
            self.assertEqual(payload["results"][0]["reason"], "outbound_matches_zero")
            self.assertEqual(payload["counts"]["verified"], 1)
            rows, unresolved, outbound_count, item = self._states(path)
            self.assertEqual([row[0] for row in rows["hr_reply"]], ["not_performed"])
            self.assertEqual(rows["hr_reply"][0][1]["state"], "not_performed")
            self.assertEqual(
                [row[0] for row in rows["graph_action"]],
                ["not_performed", "not_performed"],
            )
            self.assertEqual(rows["hr_followup"][0][0], "dismissed")
            self.assertEqual(rows["hr_followup"][0][1]["resolution"], "not_performed")
            self.assertEqual(rows["unread_discovery"][0][0], "not_performed")
            self.assertEqual(unresolved, [])
            self.assertEqual(outbound_count, 0)
            self.assertEqual(item["status"], "closed")
            connection = open_db(path, initialize=False, create=False)
            try:
                operation = connection.execute(
                    "SELECT final_status, final_reason, ended_at FROM operation_records"
                    " WHERE operation_id LIKE 'inbox-verify-%' ORDER BY rowid DESC LIMIT 1"
                ).fetchone()
                self.assertEqual(operation["final_status"], "completed")
                self.assertIsNone(operation["final_reason"])
                self.assertIsNotNone(operation["ended_at"])
            finally:
                connection.close()
            # 重复 verify 幂等：返回 already_closed 且不再访问设备或改动记录。
            repeat_code, repeat_payload, repeat_fake = self._run(
                path, target_key, self._view(self._base_messages()),
            )
            self.assertEqual(repeat_code, 0, repeat_payload)
            self.assertEqual(repeat_payload["status"], "verified")
            self.assertEqual(
                repeat_payload["results"][0]["reason"], "already_closed",
            )
            self.assertEqual(repeat_fake.calls, [])
            rows_after, unresolved_after, outbound_after, _item = self._states(path)
            self.assertEqual(rows_after, rows)
            self.assertEqual(unresolved_after, [])
            self.assertEqual(outbound_after, 0)

    def test_unique_match_converges_performed_and_records_outbound(self):
        """恰有一条匹配回复原文的未记录出站时收敛为已发送并结清 discovery。"""

        from actions.boss.messages import MessageDirection
        from workflows.boss.unread_capture import outbound_message_key_for_view

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verify.sqlite3"
            target_key = self._seed(path)
            messages = self._base_messages() + [
                self._message("out-1", MessageDirection.OUTBOUND, self.REPLY_TEXT),
            ]
            expected_key = outbound_message_key_for_view(
                self._ref(), self.CONVERSATION, messages, 1,
            )
            code, payload, _fake = self._run(path, target_key, self._view(messages))
            self.assertEqual(code, 0, payload)
            self.assertEqual(payload["status"], "verified")
            self.assertIsNone(payload["results"][0]["reason"])
            rows, unresolved, outbound_count, item = self._states(path)
            self.assertEqual(rows["hr_reply"][0][0], "performed")
            self.assertEqual(rows["hr_reply"][0][1]["state"], "sent")
            self.assertEqual(rows["hr_reply"][0][1]["outbound_message_key"], expected_key)
            self.assertEqual([row[0] for row in rows["graph_action"]],
                             ["performed", "performed"])
            self.assertEqual(rows["hr_followup"][0][0], "answered")
            self.assertEqual(rows["hr_followup"][0][1]["resolution"], "performed")
            self.assertEqual(rows["unread_discovery"][0][0], "performed")
            self.assertEqual(unresolved, [])
            self.assertEqual(outbound_count, 1)
            self.assertEqual(item["status"], "closed")
            connection = open_db(path, initialize=False, create=False)
            try:
                stored = connection.execute(
                    "SELECT content, classification FROM hr_messages"
                    " WHERE message_key = ?", (expected_key,),
                ).fetchone()
                self.assertEqual(stored["content"], self.REPLY_TEXT)
                self.assertEqual(stored["classification"], "new_outbound_verified")
            finally:
                connection.close()

    def test_multiple_matches_stays_pending_with_accurate_reason(self):
        """多条未记录文本出站产生歧义时保持待办和 discovery 不变并返回精确原因。"""

        from actions.boss.messages import MessageDirection

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verify.sqlite3"
            target_key = self._seed(path)
            messages = self._base_messages() + [
                self._message("out-1", MessageDirection.OUTBOUND, self.REPLY_TEXT),
                self._message("out-2", MessageDirection.OUTBOUND, self.REPLY_TEXT),
            ]
            code, payload, _fake = self._run(path, target_key, self._view(messages))
            self.assertEqual(code, 1)
            self.assertEqual(payload["status"], "unverified")
            self.assertEqual(payload["reason"], "outbound_matches_multiple")
            rows, unresolved, outbound_count, item = self._states(path)
            self.assertEqual(rows["hr_reply"][0][0], "unknown")
            self.assertEqual([row[0] for row in rows["graph_action"]],
                             ["pending", "unknown"])
            self.assertEqual(rows["hr_followup"][0][0], "pending")
            self.assertEqual(
                rows["hr_followup"][0][1]["verification"]["reason_code"],
                "outbound_matches_multiple",
            )
            self.assertEqual(rows["unread_discovery"][0][0], "unknown")
            self.assertEqual(len(unresolved), 1)
            self.assertEqual(outbound_count, 0)
            self.assertEqual(item["status"], "reconcile")

    def test_text_mismatch_keeps_pending_and_zero_side_effects(self):
        """存在未记录出站但文案与原回复不一致时保持 pending，不猜测未发或已发。"""

        from actions.boss.messages import MessageDirection

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verify.sqlite3"
            target_key = self._seed(path)
            messages = self._base_messages() + [
                self._message("out-1", MessageDirection.OUTBOUND, "其他人工回复"),
            ]
            code, payload, _fake = self._run(path, target_key, self._view(messages))
            self.assertEqual(code, 1)
            self.assertEqual(payload["status"], "unverified")
            self.assertEqual(payload["reason"], "outbound_text_mismatch")
            rows, unresolved, outbound_count, _item = self._states(path)
            self.assertEqual(rows["hr_reply"][0][0], "unknown")
            self.assertEqual(rows["hr_followup"][0][0], "pending")
            self.assertEqual(
                rows["hr_followup"][0][1]["verification"]["reason_code"],
                "outbound_text_mismatch",
            )
            self.assertEqual(rows["unread_discovery"][0][0], "unknown")
            self.assertEqual(len(unresolved), 1)
            self.assertEqual(outbound_count, 0)

    def test_target_not_visible_and_tail_unproven_stay_pending(self):
        """目标入站不可见或尾部未证明时保持 pending 并返回真实原因。"""

        from actions.boss.messages import MessageDirection

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verify.sqlite3"
            target_key = self._seed(path)
            code, payload, _fake = self._run(
                path, target_key,
                self._view([self._message("in-2", MessageDirection.INBOUND, "新入站")]),
            )
            self.assertEqual(code, 1)
            self.assertEqual(payload["status"], "unverified")
            self.assertEqual(payload["reason"], "target_message_not_visible")
            rows, unresolved, _count, item = self._states(path)
            self.assertEqual(rows["hr_reply"][0][0], "unknown")
            self.assertEqual(rows["hr_followup"][0][0], "pending")
            self.assertEqual(len(unresolved), 1)
            self.assertEqual(item["status"], "reconcile")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verify.sqlite3"
            target_key = self._seed(path)
            base = self._base_messages()
            scroll_views = [
                self._view(base + [self._message(
                    f"filler-{index}", MessageDirection.OUTBOUND, f"合成填充{index}",
                )], tail=None)
                for index in range(1, 7)
            ]
            code, payload, fake = self._run(
                path, target_key, self._view(base, tail=None),
                scroll_views=scroll_views,
            )
            self.assertEqual(code, 1)
            self.assertEqual(payload["status"], "unverified")
            self.assertEqual(payload["reason"], "latest_tail_not_visible")
            self.assertEqual(
                len([call for call in fake.calls if call[0] == "scroll_conversation"]),
                6,
            )
            rows, unresolved, _count, _item = self._states(path)
            self.assertEqual(rows["hr_reply"][0][0], "unknown")
            self.assertEqual(rows["hr_followup"][0][0], "pending")
            self.assertEqual(len(unresolved), 1)

    def test_identity_mismatch_blocks_without_mutation(self):
        """身份不符返回 blocked，不写入核对或收敛任何业务记录。"""

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verify.sqlite3"
            target_key = self._seed(path)
            code, payload, _fake = self._run(
                path, target_key, self._view(self._base_messages()),
                locate_sequence=["found", "identity_mismatch"],
            )
            self.assertEqual(code, 1)
            self.assertEqual(payload["status"], "blocked")
            self.assertEqual(payload["reason"], "identity_mismatch")
            rows, unresolved, outbound_count, _item = self._states(path)
            self.assertEqual(rows["hr_reply"][0][0], "unknown")
            self.assertEqual(rows["hr_followup"][0][0], "pending")
            self.assertNotIn("verification", rows["hr_followup"][0][1])
            self.assertEqual(rows["unread_discovery"][0][0], "unknown")
            self.assertEqual(len(unresolved), 1)
            self.assertEqual(outbound_count, 0)
