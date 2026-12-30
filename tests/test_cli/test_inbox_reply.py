"""Inbox 会话级回复与显式未发出收敛命令单元测试。"""

import json
import math
import tempfile
import unittest
from hashlib import sha256
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from cli.main import main
from config.settings import Settings
from database.models import OperationRecord
from database.queries import insert_model, open_db, transaction
from tests.support.database import initialized_db
from tests.support.fakes import SnapshotDevice
from workflows import records


def _auto_reply_chat_xml(reply_text: str, *, status_text: str | None = "已送达") -> str:
    """构造含目标入站、已发出站与可选独立 tv_status 的合成聊天页。"""

    from html import escape

    from tests.support.xml import hierarchy, node

    rows = (
        '<node resource-id="message_item" direction="inbound" type="text">'
        '<node resource-id="com.hpbr.bosszhipin:id/tv_content_text" '
        'text="合成问题" bounds="[40,300][900,360]"/></node>'
        '<node resource-id="message_item" direction="outbound" type="text">'
        '<node resource-id="com.hpbr.bosszhipin:id/tv_content_text" '
        f'text="{escape(reply_text, quote=True)}" bounds="[180,500][1000,560]"/></node>'
    )
    if status_text is not None:
        rows += (
            '<node resource-id="message_item">'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_status" '
            f'text="{escape(status_text, quote=True)}" bounds="[820,580][1000,620]"/>'
            '</node>'
        )
    return hierarchy(
        node(text="聊天")
        + node(resource_id="chat_header_contact", text="合成联系人")
        + node(resource_id="chat_header_company", text="合成公司")
        + node(
            resource_id="chat_input", class_="android.widget.EditText", text="",
            bounds="[0,1950][900,2050]",
        )
        + node(
            resource_id="btn_send", clickable="true", text="发送",
            bounds="[900,1950][1080,2050]",
        )
        + node(
            rows, class_="androidx.recyclerview.widget.RecyclerView",
            resource_id="com.hpbr.bosszhipin:id/mRecycleView",
            scrollable="true", bounds="[0,250][1080,1900]",
        ),
        bounds="[0,0][1080,2400]",
    )


class TestInboxReplyConversationScope(unittest.TestCase):
    """Inbox reply 对已关闭待办/历史消息键仍按会话级手动回复处理。"""

    def _database(self, path: Path, *, resolution: str | None = "answered") -> str:
        """建立指定待办状态的合成会话，返回会话键。"""

        from database.models import HRConversation, HRMessage, OperationRecord
        from database.queries import insert_model, transaction

        key = "conv-reply"
        connection = initialized_db(path)
        now = "2026-12-20T10:00:00+08:00"
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-old", platform="boss", workflow_id="unread_hr", started_at=now))
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人",
                company="合成公司", position="合成职位"))
            insert_model(connection, HRMessage(
                message_key="message-old", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成旧问题",
                classification="unread_hr_evidence_v1", observed_at=now))
            if resolution is not None:
                connection.execute(
                    """INSERT INTO workflow_decisions
                       (operation_id, workflow_id, decision_type, subject_type, subject_key,
                        decision_value, action_result, created_at, updated_at)
                       VALUES ('op-old', 'unread_hr', 'hr_followup', 'message', 'message-old', ?,
                               ?, ?, ?)""",
                    (json.dumps({"version": 1, "state": resolution, "resolution": resolution}),
                     resolution, now, now))
        connection.commit()
        connection.close()
        return key

    def test_reply_after_followup_closed_invokes_conversation_level_reply(self):
        """待办已关闭/不存在且使用历史消息键或会话键时均调用会话级回复入口。"""

        from workflows.boss.inbox_reply import InboxReplyResult

        cases = (
            ("old-answered", "old", "answered"),
            ("old-superseded", "old", "superseded"),
            ("conversation-superseded", "conversation", "superseded"),
            ("old-no-followup", "old", None),
            ("conversation-no-followup", "conversation", None),
        )
        for name, entry, resolution in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory:
                db_path = Path(directory) / "synthetic.sqlite3"
                key = self._database(db_path, resolution=resolution)
                text_path = Path(directory) / "reply.txt"
                text_path.write_text("合成回复", encoding="utf-8")
                captured = {}
                hold = MagicMock()
                item = key if entry == "conversation" else "message-old"

                def fake_reply(request, **kwargs):
                    """记录 CLI 传入的会话级回复输入并返回成功结果。"""
                    captured["request"] = request
                    return InboxReplyResult(
                        status="sent", reason_code=None, operation_id=request.operation_id,
                        reply_decision_id=7, outbound_message_key="out-key",
                        answered_count=0, superseded_count=0,
                    )

                with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))), \
                        patch("workflows.records.acquire_device_hold", return_value=hold), \
                        patch("actions.device.TraceContext.create", return_value=object()), \
                        patch("actions.device.AndroidAdbDevice"), \
                        patch("actions.boss.BossActions"), \
                        patch("workflows.boss.inbox_reply.run_inbox_reply", side_effect=fake_reply), \
                        patch("sys.stdout", new_callable=StringIO) as stdout:
                    code = main([
                        "inbox", "reply", item, "--text-file", str(text_path),
                        "--serial", "synthetic-serial",
                    ])
                self.assertEqual(code, 0)
                payload = json.loads(stdout.getvalue())
                self.assertEqual(payload["status"], "sent")
                self.assertEqual(payload["counts"]["sent"], 1)
                request = captured["request"]
                self.assertEqual(request.conversation_key, key)
                self.assertEqual(request.message_key, "message-old")
                self.assertEqual(request.followup_ids, ())
                hold.release.assert_called_once()

    def test_reply_sent_with_unknown_filter_mode_reports_restore_warning(self):
        """发送成功且原筛选模式未知时保持 sent，并在结果中显式报告未恢复原筛选。"""

        from workflows.boss.inbox_reply import InboxReplyResult

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "synthetic.sqlite3"
            key = self._database(db_path, resolution="superseded")
            text_path = Path(directory) / "reply.txt"
            text_path.write_text("合成回复", encoding="utf-8")
            hold = MagicMock()

            def fake_reply(request, **kwargs):
                """返回已发送且原筛选模式未知的合成结果。"""

                return InboxReplyResult(
                    status="sent", reason_code=None, operation_id=request.operation_id,
                    reply_decision_id=8, outbound_message_key="out-key",
                    filter_restore="not_restored_original_mode_unknown",
                )

            with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))), \
                    patch("workflows.records.acquire_device_hold", return_value=hold), \
                    patch("actions.device.TraceContext.create", return_value=object()), \
                    patch("actions.device.AndroidAdbDevice"), \
                    patch("actions.boss.BossActions"), \
                    patch("workflows.boss.inbox_reply.run_inbox_reply", side_effect=fake_reply), \
                    patch("sys.stdout", new_callable=StringIO) as stdout:
                code = main([
                    "inbox", "reply", key, "--text-file", str(text_path),
                    "--serial", "synthetic-serial",
                ])
            self.assertEqual(code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["status"], "sent")
            self.assertEqual(
                payload["results"][0]["filter_restore"],
                "not_restored_original_mode_unknown",
            )

    def test_reply_confirmed_replace_draft_flag_propagates_explicitly(self):
        """只有显式传入 --confirmed-replace-draft 才传给回复入口，默认关闭。"""

        from workflows.boss.inbox_reply import InboxReplyResult

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "synthetic.sqlite3"
            key = self._database(db_path, resolution="superseded")
            text_path = Path(directory) / "reply.txt"
            text_path.write_text("合成回复", encoding="utf-8")
            hold = MagicMock()

            for flags, expected in (([], False), (["--confirmed-replace-draft"], True)):
                with self.subTest(flags=flags):
                    captured = {}

                    def fake_reply(request, **kwargs):
                        """记录 CLI 传入的草稿替换确认布尔值并返回 sent。"""

                        captured["request"] = request
                        return InboxReplyResult(
                            status="sent", reason_code=None,
                            operation_id=request.operation_id,
                            reply_decision_id=9, outbound_message_key="out-key",
                        )

                    with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))), \
                            patch("workflows.records.acquire_device_hold", return_value=hold), \
                            patch("actions.device.TraceContext.create", return_value=object()), \
                            patch("actions.device.AndroidAdbDevice"), \
                            patch("actions.boss.BossActions"), \
                            patch("workflows.boss.inbox_reply.run_inbox_reply", side_effect=fake_reply), \
                            patch("sys.stdout", new_callable=StringIO) as stdout:
                        code = main([
                            "inbox", "reply", key, "--text-file", str(text_path),
                            "--serial", "synthetic-serial", *flags,
                        ])
                    self.assertEqual(code, 0, stdout.getvalue())
                    self.assertIs(
                        captured["request"].confirmed_replace_draft, expected,
                    )


class TestInboxReconcileReplyCLI(unittest.TestCase):
    """Inbox reconcile-reply 需显式确认并经只读核对后收敛 unknown 回复预占。"""

    def _seed_unknown_reply(self, path: Path) -> tuple[str, int]:
        """建立无 pending 待办但存在 unknown 人工回复预占的临时业务库。"""

        from database.models import HRConversation, HRMessage
        from workflows.context import RunContext

        key = "conv-reconcile-reply"
        connection = initialized_db(path)
        now = "2026-12-20T10:00:00+08:00"
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-origin", platform="boss",
                workflow_id="unread_hr", started_at=now,
            ))
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人",
                company="合成公司", position="合成职位",
            ))
            insert_model(connection, HRMessage(
                message_key="message-in", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成问题",
                classification="unread_hr_evidence_v1", observed_at=now,
            ))
        ctx = RunContext(connection, "op-origin", 90)
        followup_id, created = records.save_hr_followup(ctx, "message-in", {
            "message_key": "message-in", "original_question": "合成问题",
            "evidence": [{"message_key": "message-in"}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": "合成回复",
        })
        self.assertTrue(created)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, "message-in", followup_id,
        )
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "unknown",
        ))
        self.assertTrue(records.mark_followup_superseded(
            ctx, followup_id, reason="newer_inbound_replied",
        ))
        connection.close()
        return key, decision_id

    def test_missing_confirmation_flag_rejected_before_device(self):
        """缺少 --confirmed-not-sent 时参数错误返回 2，不打开设备或降级记录。"""

        with tempfile.TemporaryDirectory() as directory:
            missing_db = Path(directory) / "missing.sqlite3"
            with patch("cli.main.load_settings", return_value=Settings(db_path=str(missing_db))), \
                    patch("sys.stdout", new_callable=StringIO) as stdout:
                code = main([
                    "inbox", "reconcile-reply", "conv-x",
                    "--decision-id", "1", "--serial", "synthetic-serial",
                ])
        self.assertEqual(code, 2)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["reason"], "inbox_reconcile_reply_confirmation_required")

    def _seed_unknown_sent_reply(self, path: Path, reply_text: str) -> tuple[str, int, int]:
        """建立保留 pending 待办且含原文哈希的 unknown 人工回复预占。"""

        from database.models import HRConversation, HRMessage
        from workflows import records
        from workflows.context import RunContext

        key = "conv-reconcile-sent"
        connection = initialized_db(path)
        now = "2026-12-20T10:00:00+08:00"
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id="op-sent-origin", platform="boss",
                workflow_id="unread_hr", started_at=now,
            ))
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name="合成联系人",
                company="合成公司", position="合成职位",
            ))
            insert_model(connection, HRMessage(
                message_key="message-in", conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成问题",
                classification="unread_hr_evidence_v1", observed_at=now,
            ))
        ctx = RunContext(connection, "op-sent-origin", 90)
        followup_id, created = records.save_hr_followup(ctx, "message-in", {
            "message_key": "message-in", "original_question": "合成问题",
            "evidence": [{"message_key": "message-in"}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": reply_text,
        })
        self.assertTrue(created)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, "message-in", followup_id,
            reply_sha256=sha256(reply_text.encode("utf-8")).hexdigest(),
        )
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "unknown",
        ))
        connection.close()
        return key, decision_id, followup_id

    def test_confirmed_sent_cli_requires_exclusive_mode_before_device(self):
        """同时给出 --confirmed-sent 与 --confirmed-not-sent 时参数错误返回 2。"""

        with tempfile.TemporaryDirectory() as directory:
            missing_db = Path(directory) / "missing.sqlite3"
            with patch("cli.main.load_settings", return_value=Settings(db_path=str(missing_db))), \
                    patch("sys.stdout", new_callable=StringIO) as stdout:
                code = main([
                    "inbox", "reconcile-reply", "conv-x",
                    "--decision-id", "1", "--serial", "synthetic-serial",
                    "--confirmed-sent", "--confirmed-not-sent",
                ])
        self.assertEqual(code, 2)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(
            payload["reason"], "inbox_reconcile_reply_confirmation_conflict",
        )

    def test_confirmed_sent_reconciles_unique_outbound_and_repeat_is_idempotent(self):
        """CLI 已发送模式要求唯一哈希匹配出站；重复执行返回 already_closed 且不再读取设备。"""

        from workflows.boss.inbox_verify import InboxVerifyResult

        reply_text = "合成的 Inbox 回复\n第二行 "
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "synthetic.sqlite3"
            key, decision_id, followup_id = self._seed_unknown_sent_reply(
                db_path, reply_text,
            )
            hold = MagicMock()
            verified = InboxVerifyResult(
                status="verified", reason_code="answered_external",
                conversation_key=key, target_message_key="message-in",
                latest_inbound_message_key="message-in",
                unmatched_outbound_message_keys=["synthetic-sent-out"],
                unmatched_outbound_texts=[reply_text.strip()],
                read_scope="current_viewport", scan_complete=True,
                budget_exhausted=False, filter_restore="not_needed",
                evidence_ref="synthetic-evidence", target_inbound_visible=True,
                outbound_after_target_message_keys=["synthetic-sent-out"],
                outbound_after_target_texts=[reply_text.strip()],
                outbound_after_target_contents=[reply_text],
            )
            common_patches = [
                patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))),
                patch("workflows.records.acquire_device_hold", return_value=hold),
                patch("actions.device.TraceContext.create", return_value=object()),
                patch("actions.device.AndroidAdbDevice"),
                patch("actions.boss.BossActions", return_value=SimpleNamespace(
                    device=SimpleNamespace(serial="synthetic-serial"))),
            ]
            from contextlib import ExitStack

            with ExitStack() as stack:
                for active in common_patches:
                    stack.enter_context(active)
                with patch(
                    "workflows.boss.inbox_reply.run_inbox_verify", return_value=verified,
                ) as verify:
                    # 先用未发出模式确认发现未记录出站时拒绝，不会误走未发送分支。
                    out = StringIO()
                    with patch("sys.stdout", out):
                        not_sent_code = main([
                            "inbox", "reconcile-reply", key,
                            "--decision-id", str(decision_id), "--serial", "synthetic-serial",
                            "--confirmed-not-sent",
                        ])
                    self.assertEqual(not_sent_code, 1, out.getvalue())
                    not_sent_payload = json.loads(out.getvalue())
                    self.assertEqual(not_sent_payload["status"], "blocked")
                    self.assertEqual(not_sent_payload["reason"], "outbound_evidence_present")
                    self.assertEqual(not_sent_payload["counts"].get("confirmed_not_sent"), 0)

                    out = StringIO()
                    with patch("sys.stdout", out):
                        code = main([
                            "inbox", "reconcile-reply", key,
                            "--decision-id", str(decision_id), "--serial", "synthetic-serial",
                            "--confirmed-sent",
                        ])
                    self.assertEqual(code, 0, out.getvalue())
                    payload = json.loads(out.getvalue())
                    self.assertEqual(payload["status"], "confirmed_sent")
                    self.assertEqual(payload["counts"]["confirmed_sent"], 1)
                    # 未发出模式与已发送模式各执行一次只读核对。
                    self.assertEqual(verify.call_count, 2)
                connection = open_db(db_path)
                try:
                    row = connection.execute(
                        "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                        (decision_id,),
                    ).fetchone()
                    self.assertEqual(row["action_result"], "performed")
                    confirmed = json.loads(row["decision_value"])
                    self.assertEqual(confirmed["state"], "sent")
                    self.assertEqual(confirmed["resolution"], "confirmed_sent")
                    self.assertTrue(confirmed["transitions"][-1]["confirmed_sent"])
                    outbound = connection.execute(
                        """SELECT message_key, content, classification FROM hr_messages
                           WHERE conversation_key = ? AND direction = 'outbound'""",
                        (key,),
                    ).fetchall()
                    self.assertEqual(
                        [(item["message_key"], item["content"], item["classification"])
                         for item in outbound],
                        [("synthetic-sent-out", reply_text, "new_outbound_verified")],
                    )
                    self.assertEqual(connection.execute(
                        "SELECT action_result FROM workflow_decisions WHERE id = ?",
                        (followup_id,),
                    ).fetchone()["action_result"], "answered")
                finally:
                    connection.close()

                with patch(
                    "workflows.boss.inbox_reply.run_inbox_verify",
                    side_effect=AssertionError("idempotent repeat must not read device"),
                ) as repeat_verify:
                    out = StringIO()
                    with patch("sys.stdout", out):
                        repeat_code = main([
                            "inbox", "reconcile-reply", key,
                            "--decision-id", str(decision_id), "--serial", "synthetic-serial",
                            "--confirmed-sent",
                        ])
                self.assertEqual(repeat_code, 0, out.getvalue())
                repeat_payload = json.loads(out.getvalue())
                self.assertEqual(repeat_payload["status"], "confirmed_sent")
                self.assertEqual(repeat_payload["counts"]["confirmed_sent"], 0)
                self.assertEqual(repeat_payload["results"][0]["reason"], "already_closed")
                repeat_verify.assert_not_called()

    def test_confirmed_not_sent_reconciles_then_reply_cli_is_allowed(self):
        """正式 CLI 收敛 unknown 后，同一会话用 conversation_key 重试不再被未决阻断。"""

        from workflows.boss.inbox_reply import InboxReplyResult
        from workflows.boss.inbox_verify import InboxVerifyResult

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "synthetic.sqlite3"
            key, decision_id = self._seed_unknown_reply(db_path)
            text_path = Path(directory) / "reply.txt"
            text_path.write_text("合成回复", encoding="utf-8")
            hold = MagicMock()
            verified = InboxVerifyResult(
                status="verified", reason_code=None, conversation_key=key,
                target_message_key="message-in", latest_inbound_message_key="message-in",
                unmatched_outbound_message_keys=[], unmatched_outbound_texts=[],
                read_scope="current_viewport", scan_complete=True, budget_exhausted=False,
                filter_restore="not_needed", evidence_ref="synthetic-evidence",
                input_draft_sha256=sha256("合成回复".encode("utf-8")).hexdigest(),
            )
            with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))), \
                    patch("workflows.records.acquire_device_hold", return_value=hold), \
                    patch("actions.device.TraceContext.create", return_value=object()), \
                    patch("actions.device.AndroidAdbDevice"), \
                    patch("actions.boss.BossActions", return_value=SimpleNamespace(
                        device=SimpleNamespace(serial="synthetic-serial"))), \
                    patch("workflows.boss.inbox_reply.run_inbox_verify", return_value=verified), \
                    patch("sys.stdout", new_callable=StringIO) as stdout:
                code = main([
                    "inbox", "reconcile-reply", key,
                    "--decision-id", str(decision_id), "--serial", "synthetic-serial",
                    "--confirmed-not-sent",
                ])
            self.assertEqual(code, 0, stdout.getvalue())
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["status"], "confirmed_not_sent")
            self.assertEqual(payload["counts"]["confirmed_not_sent"], 1)
            connection = open_db(db_path)
            try:
                row = connection.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                    (decision_id,),
                ).fetchone()
                self.assertEqual(row["action_result"], "not_performed")
                confirmed = json.loads(row["decision_value"])
                self.assertEqual(confirmed["resolution"], "confirmed_not_sent")
                self.assertEqual(
                    confirmed["residual_draft_sha256"],
                    sha256("合成回复".encode("utf-8")).hexdigest(),
                )
            finally:
                connection.close()
            hold.release.assert_called_once()

            captured = {}

            def fake_reply(request, **kwargs):
                """记录重试回复入口收到的会话级输入。"""

                captured["request"] = request
                return InboxReplyResult(
                    status="sent", reason_code=None, operation_id=request.operation_id,
                    reply_decision_id=99, outbound_message_key="out-key",
                )

            with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))), \
                    patch("workflows.records.acquire_device_hold", return_value=hold), \
                    patch("actions.device.TraceContext.create", return_value=object()), \
                    patch("actions.device.AndroidAdbDevice"), \
                    patch("actions.boss.BossActions"), \
                    patch("workflows.boss.inbox_reply.run_inbox_reply", side_effect=fake_reply), \
                    patch("sys.stdout", new_callable=StringIO) as stdout:
                retry_code = main([
                    "inbox", "reply", key, "--text-file", str(text_path),
                    "--serial", "synthetic-serial",
                ])
            self.assertEqual(retry_code, 0, stdout.getvalue())
            self.assertEqual(json.loads(stdout.getvalue())["status"], "sent")
            self.assertEqual(captured["request"].conversation_key, key)
            self.assertEqual(captured["request"].followup_ids, ())

    def _verified_auto_sent_result(self, key: str, reply_text: str):
        """构造自动只读已送达核对结果替身，不访问业务库或设备。"""

        from workflows.boss.inbox_verify import InboxVerifyResult

        return InboxVerifyResult(
            status="verified", reason_code="answered_external",
            conversation_key=key, target_message_key="message-in",
            latest_inbound_message_key="message-in",
            unmatched_outbound_message_keys=["synthetic-sent-out"],
            unmatched_outbound_texts=[reply_text.strip()],
            read_scope="current_viewport", scan_complete=True,
            budget_exhausted=False, filter_restore="not_needed",
            evidence_ref="synthetic-evidence", target_inbound_visible=True,
            outbound_after_target_message_keys=["synthetic-sent-out"],
            outbound_after_target_texts=[reply_text.strip()],
            outbound_after_target_contents=[reply_text],
        )

    def _seed_unknown_reply_for(
        self, path: Path, *, key: str, contact_name: str, reply_text: str,
    ) -> tuple[int, int, str]:
        """为指定合成会话建立 unknown 人工回复预占与 pending 待办。"""

        from database.models import HRConversation, HRMessage
        from workflows import records
        from workflows.context import RunContext

        connection = initialized_db(path)
        now = "2026-12-20T10:00:00+08:00"
        message_key = f"{key}:message-in"
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=f"op-origin-{key}", platform="boss",
                workflow_id="unread_hr", started_at=now,
            ))
            insert_model(connection, HRConversation(
                conversation_key=key, platform="boss", contact_name=contact_name,
                company="合成公司", position="合成职位",
            ))
            insert_model(connection, HRMessage(
                message_key=message_key, conversation_key=key, platform="boss",
                direction="inbound", message_type="text", content="合成问题",
                classification="unread_hr_evidence_v1", observed_at=now,
            ))
        ctx = RunContext(connection, f"op-origin-{key}", 90)
        followup_id, created = records.save_hr_followup(ctx, message_key, {
            "message_key": message_key, "original_question": "合成问题",
            "evidence": [{"message_key": message_key}], "intent": "uncertain",
            "sub_intents": [], "reason_codes": ["other_review_required"],
            "missing_fact_keys": [], "suggested_reply": reply_text,
        })
        self.assertTrue(created)
        decision_id, reserved = records.reserve_hr_followup_reply(
            ctx, message_key, followup_id,
            reply_sha256=sha256(reply_text.encode("utf-8")).hexdigest(),
        )
        self.assertTrue(reserved)
        self.assertTrue(records.record_hr_followup_reply_result(
            ctx, decision_id, "unknown",
        ))
        connection.close()
        return decision_id, followup_id, message_key

    def _real_device_patches(self, db_path: Path, xmls: list[str]):
        """返回真实 BossActions + 合成 SnapshotDevice 的 CLI 替身 patch。"""

        class _RecordingSnapshotDevice(SnapshotDevice):
            """记录每个设备原语收到的 timeout_s 的合成设备。"""

            def __init__(self, trace, snapshots):
                """建立记录调用与超时的设备替身。"""

                super().__init__(
                    trace, snapshots, device_alias="inbox-auto-real",
                    screenshot=b"PNG",
                )
                self.timeouts: list[float] = []

            def _record(self, name, *args, timeout_s, parent_operation_id):
                """记录原始设备调用及超时，不执行外部命令。"""

                self.timeouts.append(timeout_s)
                super()._record(
                    name, *args, timeout_s=timeout_s,
                    parent_operation_id=parent_operation_id,
                )

        hold = MagicMock()
        devices: list[SnapshotDevice] = []

        def factory(serial, *, config, trace):
            """按 CLI 构造参数返回独立合成设备并记录超时。"""

            device = _RecordingSnapshotDevice(trace, list(xmls))
            device.serial = serial
            device.activity = ".ChatRoomActivity"
            device.advance_on_swipe = False
            devices.append(device)
            return device

        patches = [
            patch("cli.main.load_settings", return_value=Settings(
                db_path=str(db_path), trace_log_dir=str(db_path.parent / "logs"),
            )),
            patch("workflows.records.acquire_device_hold", return_value=hold),
            patch("actions.device.AndroidAdbDevice", side_effect=factory),
        ]
        return hold, devices, patches

    def _device_patches(self, db_path: Path, verified):
        """返回 CLI 设备命令所需的最小替身 patch 集合。"""

        hold = MagicMock()
        return hold, [
            patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))),
            patch("workflows.records.acquire_device_hold", return_value=hold),
            patch("actions.device.TraceContext.create", return_value=object()),
            patch("actions.device.AndroidAdbDevice"),
            patch("actions.boss.BossActions", return_value=SimpleNamespace(
                device=SimpleNamespace(serial="synthetic-serial"))),
            patch("workflows.boss.inbox_reply.run_inbox_verify", return_value=verified),
        ]

    def test_auto_verify_sent_cli_converges_per_item_and_all_batch(self):
        """自动模式可单条或 --all 批量只读收敛，输出自动来源计数且重复幂等。"""

        from contextlib import ExitStack

        reply_text = "合成的自动只读 CLI 回复"
        for mode in ("item", "all"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                db_path = Path(directory) / "synthetic.sqlite3"
                key, decision_id, followup_id = self._seed_unknown_sent_reply(
                    db_path, reply_text,
                )
                verified = self._verified_auto_sent_result(key, reply_text)
                hold, patches = self._device_patches(db_path, verified)
                with ExitStack() as stack:
                    for active in patches:
                        stack.enter_context(active)
                    command = [
                        "inbox", "reconcile-reply",
                        *([] if mode == "all" else [key]),
                        *([] if mode == "all" else ["--decision-id", str(decision_id)]),
                        "--serial", "synthetic-serial", "--auto-verify-sent",
                        *(["--all"] if mode == "all" else []),
                    ]
                    out = StringIO()
                    with patch("sys.stdout", out):
                        code = main(command)
                self.assertEqual(code, 0, out.getvalue())
                payload = json.loads(out.getvalue())
                self.assertEqual(payload["status"], "auto_verified_sent")
                self.assertEqual(payload["counts"]["auto_verified_sent"], 1)
                self.assertEqual(payload["results"][0]["decision_id"], decision_id)
                connection = open_db(db_path)
                try:
                    row = connection.execute(
                        "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                        (decision_id,),
                    ).fetchone()
                    self.assertEqual(row["action_result"], "performed")
                    confirmed = json.loads(row["decision_value"])
                    self.assertEqual(confirmed["resolution"], "auto_verified_sent")
                    self.assertEqual(confirmed["sent_verification_source"], "auto_readonly")
                    self.assertEqual(
                        confirmed["sent_verification"]["reason_code"],
                        "auto_verified_delivered_match",
                    )
                    self.assertEqual(connection.execute(
                        "SELECT action_result FROM workflow_decisions WHERE id = ?",
                        (followup_id,),
                    ).fetchone()["action_result"], "answered")
                finally:
                    connection.close()
                if mode == "item":
                    hold2, patches2 = self._device_patches(
                        db_path, self._verified_auto_sent_result(key, reply_text),
                    )
                    with ExitStack() as stack:
                        for active in patches2:
                            stack.enter_context(active)
                        stack.enter_context(patch(
                            "workflows.boss.inbox_reply.run_inbox_verify",
                            side_effect=AssertionError("repeat must not read device"),
                        ))
                        out = StringIO()
                        with patch("sys.stdout", out):
                            repeat_code = main([
                                "inbox", "reconcile-reply", key,
                                "--decision-id", str(decision_id),
                                "--serial", "synthetic-serial", "--auto-verify-sent",
                            ])
                    self.assertEqual(repeat_code, 0, out.getvalue())
                    repeat_payload = json.loads(out.getvalue())
                    self.assertEqual(repeat_payload["status"], "auto_verified_sent")
                    self.assertEqual(repeat_payload["counts"]["auto_verified_sent"], 0)
                    self.assertEqual(repeat_payload["results"][0]["reason"], "already_closed")

    def test_auto_verify_sent_cli_mode_conflicts_and_all_guards(self):
        """自动模式与显式确认互斥；显式模式拒绝 --all；批量无目标返回稳定失败。"""

        with tempfile.TemporaryDirectory() as directory:
            missing_db = Path(directory) / "missing.sqlite3"
            with patch("cli.main.load_settings", return_value=Settings(db_path=str(missing_db))):
                for command, expected_reason in (
                    (
                        ["inbox", "reconcile-reply", "conv-x", "--decision-id", "1",
                         "--serial", "synthetic-serial", "--auto-verify-sent",
                         "--confirmed-sent"],
                        "inbox_reconcile_reply_confirmation_conflict",
                    ),
                    (
                        ["inbox", "reconcile-reply", "--serial", "synthetic-serial",
                         "--auto-verify-sent", "--all", "--decision-id", "1"],
                        "inbox_reconcile_reply_decision_id_invalid",
                    ),
                    (
                        ["inbox", "reconcile-reply", "conv-x", "--decision-id", "1",
                         "--serial", "synthetic-serial", "--confirmed-sent", "--all"],
                        "inbox_item_selection_invalid",
                    ),
                ):
                    with self.subTest(command=command):
                        out = StringIO()
                        with patch("sys.stdout", out):
                            code = main(command)
                        self.assertEqual(code, 2)
                        self.assertEqual(json.loads(out.getvalue())["reason"], expected_reason)

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "empty.sqlite3"
            from tests.support.database import initialized_db
            connection = initialized_db(db_path)
            connection.close()
            hold, patches = self._device_patches(db_path, None)
            from contextlib import ExitStack
            with ExitStack() as stack:
                for active in patches:
                    stack.enter_context(active)
                out = StringIO()
                with patch("sys.stdout", out):
                    code = main([
                        "inbox", "reconcile-reply", "--serial", "synthetic-serial",
                        "--auto-verify-sent", "--all",
                    ])
            self.assertEqual(code, 1)
            self.assertEqual(
                json.loads(out.getvalue())["reason"],
                "inbox_reconcile_reply_target_unavailable",
            )

    def test_auto_verify_sent_max_seconds_zero_real_action_path_single_and_batch(self):
        """--max-seconds 0 单条/批量在真实 BossActions+合成设备路径收敛且不向设备传 inf。"""

        from contextlib import ExitStack

        reply_text = "合成的自动只读真实动作路径回复"
        for mode in ("item", "all"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                db_path = Path(directory) / "real-path.sqlite3"
                key, decision_id, followup_id = self._seed_unknown_sent_reply(
                    db_path, reply_text,
                )
                xml = _auto_reply_chat_xml(reply_text)
                hold, devices, patches = self._real_device_patches(db_path, [xml])
                with ExitStack() as stack:
                    for active in patches:
                        stack.enter_context(active)
                    command = [
                        "inbox", "reconcile-reply",
                        *([] if mode == "all" else [key]),
                        *([] if mode == "all" else ["--decision-id", str(decision_id)]),
                        "--serial", "synthetic-serial", "--auto-verify-sent",
                        "--max-seconds", "0",
                        *(["--all"] if mode == "all" else []),
                    ]
                    out = StringIO()
                    with patch("sys.stdout", out):
                        code = main(command)
                self.assertEqual(code, 0, out.getvalue())
                payload = json.loads(out.getvalue())
                self.assertEqual(payload["status"], "auto_verified_sent")
                self.assertEqual(payload["counts"]["auto_verified_sent"], 1)
                self.assertEqual(payload["results"][0]["decision_id"], decision_id)
                self.assertEqual(len(devices), 1)
                device = devices[0]
                self.assertTrue(device.timeouts)
                self.assertTrue(all(
                    math.isfinite(value) and value > 0 for value in device.timeouts
                ), device.timeouts)
                self.assertFalse(any(call[0] == "tap" for call in device.calls))
                connection = open_db(db_path)
                try:
                    row = connection.execute(
                        "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                        (decision_id,),
                    ).fetchone()
                    self.assertEqual(row["action_result"], "performed")
                    confirmed = json.loads(row["decision_value"])
                    self.assertEqual(confirmed["resolution"], "auto_verified_sent")
                    self.assertEqual(confirmed["sent_verification_source"], "auto_readonly")
                    self.assertEqual(connection.execute(
                        "SELECT action_result FROM workflow_decisions WHERE id = ?",
                        (followup_id,),
                    ).fetchone()["action_result"], "answered")
                    outbound = connection.execute(
                        """SELECT content, classification FROM hr_messages
                           WHERE conversation_key = ? AND direction = 'outbound'""",
                        (key,),
                    ).fetchall()
                    self.assertEqual(
                        [(item["content"], item["classification"]) for item in outbound],
                        [(reply_text, "new_outbound_verified")],
                    )
                finally:
                    connection.close()

    def test_auto_verify_sent_real_action_path_failures_keep_unknown_zero_write(self):
        """真实动作路径缺少送达/发送中状态时 blocked 零写，不发送不重放。"""

        from contextlib import ExitStack

        reply_text = "合成的自动只读失败安全回复"
        for label, status_text, expected_reason in (
            ("missing", None, "outbound_delivery_unconfirmed"),
            ("pending", "发送中", "outbound_delivery_pending"),
            ("failed", "发送失败", "outbound_delivery_failed"),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                db_path = Path(directory) / "real-failure.sqlite3"
                key, decision_id, followup_id = self._seed_unknown_sent_reply(
                    db_path, reply_text,
                )
                xml = _auto_reply_chat_xml(reply_text, status_text=status_text)
                hold, devices, patches = self._real_device_patches(db_path, [xml])
                with ExitStack() as stack:
                    for active in patches:
                        stack.enter_context(active)
                    out = StringIO()
                    with patch("sys.stdout", out):
                        code = main([
                            "inbox", "reconcile-reply", key,
                            "--decision-id", str(decision_id),
                            "--serial", "synthetic-serial",
                            "--auto-verify-sent", "--max-seconds", "0",
                        ])
                self.assertEqual(code, 1, out.getvalue())
                payload = json.loads(out.getvalue())
                self.assertEqual(payload["status"], "blocked")
                self.assertEqual(payload["reason"], expected_reason)
                self.assertEqual(payload["counts"].get("auto_verified_sent", 0), 0)
                self.assertEqual(len(devices), 1)
                self.assertTrue(all(
                    math.isfinite(value) and value > 0 for value in devices[0].timeouts
                ))
                self.assertFalse(any(call[0] == "tap" for call in devices[0].calls))
                connection = open_db(db_path)
                try:
                    row = connection.execute(
                        "SELECT action_result, decision_value FROM workflow_decisions WHERE id = ?",
                        (decision_id,),
                    ).fetchone()
                    self.assertEqual(row["action_result"], "unknown")
                    confirmed = json.loads(row["decision_value"])
                    self.assertEqual(confirmed["state"], "unknown")
                    self.assertEqual(connection.execute(
                        "SELECT action_result FROM workflow_decisions WHERE id = ?",
                        (followup_id,),
                    ).fetchone()["action_result"], "pending")
                    self.assertEqual(connection.execute(
                        """SELECT COUNT(*) FROM hr_messages
                           WHERE conversation_key = ? AND direction = 'outbound'""",
                        (key,),
                    ).fetchone()[0], 0)
                finally:
                    connection.close()

    def test_auto_verify_sent_batch_continues_after_return_error_and_reports_budget_remaining(self):
        """多目标批量捕获 return_to 失败并保留结果；预算耗尽逐项报告剩余目标。"""

        from contextlib import ExitStack

        from actions.boss import BossActionError, PageKind
        from actions.boss.messages import (
            ConversationView, Message, MessageDirection, MessageType,
        )
        from workflows.context import RunContext as RealRunContext

        def seed_two(directory: str):
            """建立两个独立 unknown 人工回复会话与对应首个目标真实视图。"""

            db_path = Path(directory) / "batch.sqlite3"
            key_a = "conv-auto-batch-a"
            key_b = "conv-auto-batch-b"
            reply_a = "合成的批量会话甲回复"
            reply_b = "合成的批量会话乙回复"
            decision_a, followup_a, _message_a = self._seed_unknown_reply_for(
                db_path, key=key_a, contact_name="合成联系人甲", reply_text=reply_a,
            )
            decision_b, followup_b, _message_b = self._seed_unknown_reply_for(
                db_path, key=key_b, contact_name="合成联系人乙", reply_text=reply_b,
            )
            view_a = ConversationView(
                ref=None, messages=(
                    Message(
                        message_id=None, direction=MessageDirection.INBOUND,
                        type=MessageType.TEXT, content="合成问题",
                    ),
                    Message(
                        message_id=None, direction=MessageDirection.OUTBOUND,
                        type=MessageType.TEXT, content=reply_a,
                        delivery_status="delivered",
                    ),
                ),
                read_scope="viewport", latest_tail_visible=True,
                history_start_visible=True,
                context_ref="synthetic-evidence",
            )
            actions = MagicMock()
            actions.device.serial = "synthetic-serial"
            actions.inspect_page.return_value = SimpleNamespace(kind=PageKind.CHAT)
            actions.locate_message.return_value = SimpleNamespace(status="found")
            actions.read_conversation.side_effect = [view_a]
            actions.scroll_conversation.side_effect = AssertionError("unexpected scroll")
            return {
                "db_path": db_path, "key_a": key_a, "key_b": key_b,
                "decision_a": decision_a, "decision_b": decision_b,
                "followup_a": followup_a, "followup_b": followup_b,
                "actions": actions,
            }

        def run_batch(seeded, *, return_error: bool, extra_patches: list | None = None):
            """以真实 CLI 批量分支和真实收敛逻辑运行，替换设备动作替身。"""

            seeded["actions"].return_to.side_effect = (
                BossActionError(
                    reason="return_to_failed", page=None, trace_id=None, operation_id=None,
                ) if return_error else None
            )
            hold = MagicMock()
            patches = [
                patch("cli.main.load_settings", return_value=Settings(
                    db_path=str(seeded["db_path"]),
                    trace_log_dir=str(seeded["db_path"].parent / "logs"),
                )),
                patch("workflows.records.acquire_device_hold", return_value=hold),
                patch("actions.device.TraceContext.create", return_value=object()),
                patch("actions.device.AndroidAdbDevice"),
                patch("actions.boss.BossActions", return_value=seeded["actions"]),
                *(extra_patches or []),
            ]
            with ExitStack() as stack:
                for active in patches:
                    stack.enter_context(active)
                out = StringIO()
                with patch("sys.stdout", out):
                    code = main([
                        "inbox", "reconcile-reply", "--all", "--serial",
                        "synthetic-serial", "--auto-verify-sent",
                    ])
            return code, json.loads(out.getvalue())

        with tempfile.TemporaryDirectory() as directory:
            seeded = seed_two(directory)
            code, payload = run_batch(seeded, return_error=True)
            self.assertEqual(code, 1, payload)
            self.assertEqual(payload["status"], "failed")
            self.assertEqual(payload["reason"], "return_to_failed")
            self.assertEqual(
                [row["status"] for row in payload["results"]],
                ["auto_verified_sent", "blocked"],
            )
            self.assertEqual(
                payload["results"][1]["decision_id"], seeded["decision_b"],
            )
            self.assertEqual(payload["counts"]["auto_verified_sent"], 1)
            seeded["actions"].return_to.assert_called_once()
            call = seeded["actions"].return_to.call_args
            self.assertTrue(math.isfinite(call.kwargs["timeout_s"]))
            self.assertGreater(call.kwargs["timeout_s"], 0)
            self.assertEqual(seeded["actions"].read_conversation.call_count, 1)
            connection = open_db(seeded["db_path"])
            try:
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (seeded["decision_a"],),
                ).fetchone()["action_result"], "performed")
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (seeded["decision_b"],),
                ).fetchone()["action_result"], "unknown")
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (seeded["followup_a"],),
                ).fetchone()["action_result"], "answered")
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (seeded["followup_b"],),
                ).fetchone()["action_result"], "pending")
            finally:
                connection.close()

        with tempfile.TemporaryDirectory() as directory:
            seeded = seed_two(directory)
            remaining_calls = iter([10.0, 10.0, 0.0])

            def budget(self):
                """第一次目标前给预算，处理完首个目标后耗尽预算。"""

                try:
                    return next(remaining_calls)
                except StopIteration:
                    return 0.0

            code, payload = run_batch(
                seeded, return_error=False,
                extra_patches=[patch.object(RealRunContext, "remaining_seconds", budget)],
            )
            self.assertEqual(code, 1, payload)
            self.assertEqual(payload["status"], "failed")
            self.assertEqual(payload["reason"], "budget_exhausted")
            self.assertEqual(
                [(row["status"], row["reason"]) for row in payload["results"]],
                [("auto_verified_sent", None), ("unverified", "budget_exhausted")],
            )
            self.assertEqual(payload["results"][1]["decision_id"], seeded["decision_b"])
            self.assertFalse(seeded["actions"].return_to.called)
            connection = open_db(seeded["db_path"])
            try:
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (seeded["decision_a"],),
                ).fetchone()["action_result"], "performed")
                self.assertEqual(connection.execute(
                    "SELECT action_result FROM workflow_decisions WHERE id = ?",
                    (seeded["decision_b"],),
                ).fetchone()["action_result"], "unknown")
            finally:
                connection.close()
