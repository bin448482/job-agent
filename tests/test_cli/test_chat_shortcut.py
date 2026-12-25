"""聊天顶部入口命令单元测试。"""

import argparse
import json
import tempfile
import unittest
from io import StringIO
from unittest.mock import patch
from cli.commands.workflow import workflow_command
from cli.main import main
from config.settings import Settings


class TestChatShortcutCommand(unittest.TestCase):
    """聊天顶部入口命令的参数校验、路由和单行 JSON 输出。"""

    def _args(self, **overrides):
        """构造聊天入口命令的完整参数命名空间，避免依赖其它工作流字段。"""

        values = {
            "workflow_id": "chat-shortcut",
            "serial": "synthetic",
            "action": "wechat",
            "db": None,
            "max_conversations": None,
            "format": "json",
            "expect_conversation": None,
            "max_seconds": 60,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_missing_serial_or_action_fails_before_device_creation(self):
        """缺少 serial 或 action 时输出稳定 JSON 错误且不构建设备。"""

        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(trace_log_dir=directory)
            with patch("cli.commands.chat_shortcut.AndroidAdbDevice") as device_factory:
                cases = (
                    (self._args(serial=None, settings=settings), "serial_required"),
                    (self._args(action=None, settings=settings), "action_required"),
                    (self._args(max_seconds=0, settings=settings), "max_seconds_invalid"),
                    (
                        self._args(expect_conversation="abc", settings=settings),
                        "expect_conversation_requires_cancel",
                    ),
                )
                for args, reason in cases:
                    with self.subTest(reason=reason):
                        with patch("sys.stdout", new_callable=StringIO) as stdout:
                            result = workflow_command(args)
                        self.assertEqual(result, 2)
                        self.assertEqual(json.loads(stdout.getvalue())["reason"], reason)
                device_factory.assert_not_called()

    def test_action_is_rejected_for_other_workflows(self):
        """--action 只属于 chat-shortcut，其他工作流明确拒绝。"""

        with patch("sys.stdout", new_callable=StringIO) as stdout:
            result = workflow_command(self._args(workflow_id="new-jobs"))

        self.assertEqual(result, 2)
        self.assertEqual(json.loads(stdout.getvalue())["reason"], "action_unsupported")

    def test_selected_action_runs_and_emits_single_line_json(self):
        """选定入口后构建设备并只输出一行脱敏摘要。"""

        payload = {
            "workflow": "chat_shortcut", "operation_id": "chat-shortcut-synthetic",
            "status": "preview_opened", "action": "wechat", "reason": None,
            "clicks": 1, "identity": None, "conversation_key": "0123456789abcdef",
            "page_before": "chat", "page_after": "dialog",
            "evidence": {"before": "op/001-before-wechat", "after": "op/002-after-wechat"},
        }
        with tempfile.TemporaryDirectory() as directory:
            with patch("cli.commands.chat_shortcut.AndroidAdbDevice") as device_factory:
                with patch("cli.commands.chat_shortcut.TraceContext.create", return_value=object()):
                    with patch("cli.commands.chat_shortcut.BossActions"):
                        with patch(
                            "cli.commands.chat_shortcut.run_chat_shortcut",
                            return_value=payload,
                        ) as runner:
                            with patch("sys.stdout", new_callable=StringIO) as stdout:
                                result = workflow_command(self._args(
                                    settings=Settings(trace_log_dir=directory)
                                ))

        self.assertEqual(result, 0)
        self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)
        self.assertEqual(json.loads(stdout.getvalue())["status"], "preview_opened")
        device_factory.assert_called_once()
        self.assertEqual(runner.call_args.kwargs["action"], "wechat")
        self.assertIsNone(runner.call_args.kwargs["expected_conversation"])

    def test_unverified_cancel_exits_nonzero_but_keeps_result(self):
        """取消后会话未核验时保留 JSON 结果并返回非零退出码。"""

        payload = {
            "workflow": "chat_shortcut", "operation_id": "chat-shortcut-synthetic",
            "status": "closed_unverified", "action": "cancel",
            "reason": "identity_mismatch", "clicks": 1, "identity": "mismatch",
            "conversation_key": None, "page_before": "dialog", "page_after": "chat",
            "evidence": {"before": None, "after": None},
        }
        with tempfile.TemporaryDirectory() as directory:
            with patch("cli.commands.chat_shortcut.AndroidAdbDevice"):
                with patch("cli.commands.chat_shortcut.TraceContext.create", return_value=object()):
                    with patch("cli.commands.chat_shortcut.BossActions"):
                        with patch(
                            "cli.commands.chat_shortcut.run_chat_shortcut",
                            return_value=payload,
                        ):
                            with patch("sys.stdout", new_callable=StringIO) as stdout:
                                result = workflow_command(self._args(
                                    action="cancel",
                                    expect_conversation="0123456789abcdef",
                                    settings=Settings(trace_log_dir=directory),
                                ))

        self.assertEqual(result, 1)
        self.assertEqual(json.loads(stdout.getvalue())["status"], "closed_unverified")

    def test_main_accepts_cancel_and_conversation_key(self):
        """正式 CLI 解析器接受 cancel 动作和关闭后核对的会话键。"""

        with tempfile.TemporaryDirectory() as directory:
            with patch("cli.main.load_settings", return_value=Settings(trace_log_dir=directory)):
                with patch("cli.main.workflow_command", return_value=0) as routed:
                    result = main([
                        "workflow", "chat-shortcut", "--serial", "synthetic",
                        "--action", "cancel", "--expect-conversation", "0123456789abcdef",
                    ])

        self.assertEqual(result, 0)
        args = routed.call_args.args[0]
        self.assertEqual(args.action, "cancel")
        self.assertEqual(args.expect_conversation, "0123456789abcdef")
