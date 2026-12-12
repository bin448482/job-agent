"""用纯合成帧预演未读图的 target 单会话回复路径。"""

from __future__ import annotations

import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from actions.boss.actions import BossActions
from actions.device.trace import TraceContext
from actions.device.interface import DeviceOperationError
from database import HRConversation, insert_model, open_db, transaction
from llm.schemas import Profile, ProfileIdentity, ProfileSource
from tests.replay.device import ReplayDevice
from tests.replay.sequence import load_sequence
from tests.replay.sequence_fixtures import synthetic_sequence
from workflows.boss.hr_decision import Evidence, HrDecision, HrDecisionResult
from workflows.boss.unread import graph as unread_graph
from workflows.context import RunContext


CONVERSATION_KEY = "boss:contact:synthetic-recruiter"
CONTACT = "合成招聘者"
COMPANY = "虚构样例公司"
INBOUND = "想了解一下这个岗位的经历。"
REPLY = "我有相关的合成项目经历，可以进一步介绍。"
PACKAGE = "com.hpbr.bosszhipin"


def _message(message_id: str, direction: str, content: str) -> str:
    """生成带显式方向、消息键和正文的合成聊天气泡。"""
    return (
        f'<node resource-id="synthetic:id/message_item" direction="{direction}" '
        f'message-id="{message_id}"><node resource-id="synthetic:id/tv_content_text" '
        f'text="{content}" bounds="[30,100][270,150]" /></node>'
    )


def _chat_xml(*, include_reply: bool = False, draft: bool = False) -> str:
    """生成可由 BOSS 页面、聊天和发送解析器读取的最小聊天 XML。"""
    messages = _message("synthetic-hr-1", "inbound", INBOUND)
    if include_reply:
        messages += _message("synthetic-out-1", "outbound", REPLY)
    input_text = REPLY if draft else ""
    return (
        '<hierarchy at-bottom="true">'
        '<node resource-id="synthetic:id/chat_header_contact" text="合成招聘者" />'
        '<node resource-id="synthetic:id/chat_header_company" text="虚构样例公司" />'
        f'<node resource-id="synthetic:id/mRecycleView" at-bottom="true">{messages}</node>'
        f'<node class="android.widget.EditText" resource-id="synthetic:id/edit_text" '
        f'text="{input_text}" bounds="[10,220][180,270]" />'
        '<node resource-id="synthetic:id/btn_send" text="发送" clickable="true" '
        'bounds="[210,220][290,270]" />'
        '</hierarchy>'
    )


class _AuditReplayDevice(ReplayDevice):
    """在虚拟发送点击前验证持久化授权与 inflight 顺序。"""

    def __init__(
        self, *args, connection, operation_id: str,
        report_send_unknown: bool = False, **kwargs,
    ) -> None:
        """绑定临时数据库，供发送点击边界检查审计状态。"""
        super().__init__(*args, **kwargs)
        self.connection = connection
        self.operation_id = operation_id
        self.report_send_unknown = report_send_unknown
        self.send_click_audit: list[tuple[int, int]] = []

    def tap(self, x: int, y: int, **kwargs) -> None:
        """在 bottom_right 发送点击前核实决定、输入与发送 inflight 已落库。"""
        if x >= 200 and y >= 200:
            rows = self.connection.execute(
                """SELECT id, decision_type, action_result, decision_value
                   FROM workflow_decisions WHERE operation_id = ? ORDER BY id""",
                (self.operation_id,),
            ).fetchall()
            decisions = [row for row in rows if row["decision_type"] == "hr_decision"]
            actions = [
                row for row in rows if row["decision_type"] == "graph_action"
            ]
            self.send_click_audit.append((len(decisions), len(actions)))
            self._send_click_rows = rows
        super().tap(x, y, **kwargs)
        if x >= 200 and y >= 200 and self.report_send_unknown:
            raise DeviceOperationError(
                operation="tap", reason="synthetic_result_unknown",
                effect_may_have_occurred=True,
            )


class UnreadGraphReplayTests(unittest.TestCase):
    """覆盖 target 模式的授权门、审计顺序与有限虚拟回复动作。"""

    def _run(
        self, *, authorize_replies: bool, report_send_unknown: bool = False,
    ) -> tuple[dict, object, list[int], object]:
        """在隔离临时目录执行一轮未读图，并返回结果与离线证据。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        frame_rows, sequence_data = synthetic_sequence(root)
        frame_rows = frame_rows[:6]
        frame_ids = [row["frame_id"] for row in frame_rows]
        transition_specs = (
            (0, "prepare_text_input", "keyboard", None),
            (1, "tap", "bottom_left", None),
            (2, "input_text", "keyboard", "append"),
            (3, "tap", "bottom_right", None),
            (4, "restore_text_input", "keyboard", None),
        )
        sequence_data = {
            "version": sequence_data["version"],
            "frame_ids": frame_ids,
            "transitions": [
                {
                    "from_frame": frame_ids[index],
                    "to_frame": frame_ids[index + 1],
                    "signature": {
                        "operation": operation,
                        "target": target,
                        "parameter": parameter,
                    },
                }
                for index, operation, target, parameter in transition_specs
            ],
        }
        xml_by_frame = (
            _chat_xml(), _chat_xml(), _chat_xml(), _chat_xml(draft=True),
            _chat_xml(include_reply=True), _chat_xml(include_reply=True),
        )
        for row, xml in zip(frame_rows, xml_by_frame):
            (root / row["files"]["xml"]).write_text(xml, encoding="utf-8")
            row["foreground"] = {
                "package": PACKAGE,
                "activity": "synthetic.ChatRoomActivity",
            }
            row["screen_size"] = {"width": 300, "height": 300}
        sequence_path = root / "sequence.json"
        sequence_path.write_text(json.dumps(sequence_data), encoding="utf-8")
        sequence = load_sequence(sequence_path, frame_rows)

        database_path = root / "business.sqlite3"
        connection = open_db(database_path)
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, HRConversation(
                conversation_key=CONVERSATION_KEY,
                platform="boss",
                contact_name=CONTACT,
                company=COMPANY,
                position="合成职位",
            ))

        operation_id = "synthetic-unread-graph"
        trace = TraceContext.create(operation_id, log_dir=root / "logs")
        device = _AuditReplayDevice(
            frame_rows[0], root, trace=trace,
            allow_virtual_transitions=True, sequence=sequence,
            connection=connection, operation_id=operation_id,
            report_send_unknown=report_send_unknown,
        )
        actions = BossActions(device, boss_package=PACKAGE)
        send_text_calls: list[int] = []
        send_text = actions.send_text

        def counted_send_text(*args, **kwargs):
            """记录动作 facade 调用次数，同时运行原始发送核验实现。"""
            send_text_calls.append(1)
            return send_text(*args, **kwargs)

        actions.send_text = counted_send_text
        settings = unread_graph.Settings(
            db_path=str(database_path),
            trace_log_dir=str(root / "logs"),
            adb_path="synthetic-unused-adb",
            visual_review_mode="fallback",
        )
        profile = Profile(
            schema_version=1,
            source=ProfileSource(kind="fact_list_markdown", revision=0),
            identity=ProfileIdentity(
                disclosure="我在协助候选人沟通。",
                first_reply_order="answer_then_disclose",
            ),
            keeps_contact=False,
            facts=[],
        )
        run_context = RunContext(
            connection=connection,
            operation_id=operation_id,
            max_seconds=120,
            authorization_sources={"replies": "user_explicit"},
        )
        adapter_calls: list[int] = []

        def decision_adapter(view, _profile, _settings, *, target_message_key, **kwargs):
            """返回带真实入站引用的固定合成草稿决定。"""
            adapter_calls.append(len(view.messages))
            return HrDecisionResult(decision=HrDecision(
                intent="interested",
                response_mode="draft",
                evidence=(Evidence(target_message_key, INBOUND),),
                sub_intents=(),
                reply_text=REPLY,
                human_reason="",
                human_reason_codes=(),
                used_fact_keys=(),
                missing_fact_keys=(),
                target_message_key=target_message_key,
                profile_revision=0,
                prompt_version="synthetic-replay-v1",
                prompt_sha256="synthetic",
            ))

        def deny_network(*_args, **_kwargs):
            """若合成路径意外走到外部网络，立即让测试失败。"""
            raise AssertionError("synthetic replay attempted network transport")

        with patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess forbidden")), \
                patch.object(subprocess, "run", side_effect=AssertionError("subprocess forbidden")), \
                patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
            result = unread_graph.run_unread_graph(
                connection,
                ctx=run_context,
                actions=actions,
                settings=settings,
                profile=profile,
                business_db_path=database_path,
                authorize_replies=authorize_replies,
                keyboard_package="synthetic.keyboard",
                transport=deny_network,
                decision_adapter=decision_adapter,
                holding_adapter=lambda *_args, **_kwargs: None,
                target_conversation=CONVERSATION_KEY,
                recovery_dir=root / "recovery",
                max_seconds=120,
            )
        return result, device, adapter_calls, (connection, send_text_calls)

    def _assert_temp_storage(self, result: dict, device: ReplayDevice, connection) -> None:
        """确认业务数据库与 LangGraph checkpoint 都限定在本用例临时目录。"""
        database_path = next(
            row["file"] for row in connection.execute("PRAGMA database_list")
            if row["name"] == "main"
        )
        self.assertEqual(
            Path(database_path).resolve(),
            (device.corpus_root / "business.sqlite3").resolve(),
        )
        checkpoint_path = Path(result["checkpoint_path"]).resolve()
        self.assertTrue(checkpoint_path.is_relative_to(device.corpus_root.resolve()))

    def test_unauthorized_target_records_decision_without_send_click(self) -> None:
        """未授权目标模式记录决定并审计，但不点击、输入或应用筛选。"""
        result, device, adapter_calls, evidence = self._run(authorize_replies=False)
        connection, send_text_calls = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(adapter_calls, [1])
        self.assertEqual(result["conversation_key"], CONVERSATION_KEY)
        self.assertEqual(
            [call["signature"]["operation"] for call in device.virtual_calls], [],
        )
        self.assertFalse(any(call in {"tap", "input_text", "prepare_text_input"}
                             for call in device.calls))
        self.assertFalse(any("filter" in call or "scan" in call for call in device.calls))
        self.assertEqual(send_text_calls, [])
        rows = connection.execute(
            "SELECT decision_type, authorized FROM workflow_decisions WHERE operation_id = ?",
            ("synthetic-unread-graph",),
        ).fetchall()
        hr_decisions = [row for row in rows if row["decision_type"] == "hr_decision"]
        self.assertEqual(len(hr_decisions), 1)
        self.assertFalse(bool(hr_decisions[0]["authorized"]))
        self.assertFalse(any(row["decision_type"] in {"hr_reply", "graph_action"}
                             for row in rows))

    def test_authorized_target_sends_once_after_decision_and_reservation(self) -> None:
        """授权路径先持久化决定与动作门，再单次输入和虚拟发送核验。"""
        result, device, adapter_calls, evidence = self._run(authorize_replies=True)
        connection, send_text_calls = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(adapter_calls, [1])
        self.assertEqual(result["conversation_key"], CONVERSATION_KEY)
        self.assertEqual(result["status"], "completed")
        writes = [call["signature"] for call in device.virtual_calls]
        self.assertEqual(
            [(row["operation"], row["target"], row["parameter"]) for row in writes],
            [
                ("prepare_text_input", "keyboard", None),
                ("tap", "bottom_left", None),
                ("input_text", "keyboard", "append"),
                ("tap", "bottom_right", None),
                ("restore_text_input", "keyboard", None),
            ],
        )
        self.assertEqual(device.calls.count("input_text"), 1)
        self.assertEqual(len(send_text_calls), 1)
        self.assertEqual(device.calls.count("tap"), 2)
        self.assertFalse(any("filter" in call or "scan" in call for call in device.calls))
        self.assertEqual(device.send_click_audit, [(1, 2)])
        click_rows = device._send_click_rows
        decision_rows = [row for row in click_rows if row["decision_type"] == "hr_decision"]
        reply_rows = [row for row in click_rows if row["decision_type"] == "hr_reply"]
        graph_rows = [row for row in click_rows if row["decision_type"] == "graph_action"]
        self.assertEqual(len(decision_rows), 1)
        self.assertEqual(len(reply_rows), 1)
        self.assertEqual(len(graph_rows), 2)
        self.assertLess(decision_rows[0]["id"], reply_rows[0]["id"])
        self.assertLess(reply_rows[0]["id"], graph_rows[0]["id"])
        self.assertEqual(json.loads(reply_rows[0]["decision_value"])["state"], "inflight")
        graph_payloads = [json.loads(row["decision_value"]) for row in graph_rows]
        self.assertEqual(
            [(payload["action_type"], payload.get("inflight", False))
             for payload in graph_payloads],
            [("unread_reply_input", False), ("unread_reply_send", True)],
        )
        send_payload = next(
            payload for payload in graph_payloads
            if payload["action_type"] == "unread_reply_send"
        )
        self.assertEqual(send_payload["transitions"][-1]["to"], "inflight")
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'",
        ).fetchone()[0], 1)
        self.assertEqual(connection.execute(
            "SELECT content FROM hr_messages WHERE direction = 'outbound'",
        ).fetchone()[0], REPLY)

    def test_unknown_send_is_not_replayed(self) -> None:
        """发送点击已推进合成帧但设备回报 unknown 时，不再次输入或点击。"""
        result, device, _adapter_calls, evidence = self._run(
            authorize_replies=True, report_send_unknown=True,
        )
        connection, send_text_calls = evidence
        self._assert_temp_storage(result, device, connection)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(device.calls.count("input_text"), 1)
        self.assertEqual(len(send_text_calls), 1)
        self.assertEqual(device.calls.count("tap"), 2)
        send_clicks = [
            call for call in device.virtual_calls
            if call["signature"]["operation"] == "tap"
            and call["signature"]["target"] == "bottom_right"
        ]
        self.assertEqual(len(send_clicks), 1)
        send_row = connection.execute(
            """SELECT action_result, decision_value FROM workflow_decisions
               WHERE decision_type = 'hr_reply' ORDER BY id DESC LIMIT 1""",
        ).fetchone()
        self.assertEqual(send_row["action_result"], "unknown")
        self.assertEqual(json.loads(send_row["decision_value"])["state"], "unknown")
        outbound = connection.execute(
            "SELECT COUNT(*) FROM hr_messages WHERE direction = 'outbound'",
        ).fetchone()[0]
        self.assertEqual(outbound, 0)


if __name__ == "__main__":
    unittest.main()
