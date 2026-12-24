"""CLI 主函数和参数解析测试。"""

import json
import unittest
from io import StringIO
from unittest.mock import patch

from cli.main import _make_parser, main
from config import ConfigError


class TestArgumentParser(unittest.TestCase):
    """命令行参数解析测试。"""

    def setUp(self):
        self.parser = _make_parser()

    def test_market_analyze_accepts_profile_map_refresh(self):
        """market analyze 暴露画像映射缓存刷新选项。"""
        args = self.parser.parse_args(["market", "analyze", "--refresh-profile-map"])
        self.assertTrue(args.refresh_profile_map)

    def test_market_analyze_defaults_to_program_html_template(self):
        """未传 --html-style 时默认使用程序模板，agent/model 仍可显式选择。"""
        args = self.parser.parse_args(["market", "analyze"])
        self.assertEqual(args.html_style, "default")
        explicit = self.parser.parse_args(["market", "analyze", "--html-style", "agent"])
        self.assertEqual(explicit.html_style, "agent")

    def test_doctor_command_default(self):
        """测试 doctor 命令默认参数。"""
        args = self.parser.parse_args(["doctor"])
        self.assertEqual(args.command, "doctor")
        self.assertEqual(args.subcommand, "status")
        self.assertEqual(args.format, "text")

    def test_doctor_command_adb(self):
        """测试 doctor adb 子命令。"""
        args = self.parser.parse_args(["doctor", "adb", "--format", "json"])
        self.assertEqual(args.command, "doctor")
        self.assertEqual(args.subcommand, "adb")
        self.assertEqual(args.format, "json")

    def test_doctor_command_database(self):
        """测试 doctor database 子命令。"""
        args = self.parser.parse_args(["doctor", "database"])
        self.assertEqual(args.subcommand, "database")

    def test_doctor_command_workflow(self):
        """测试 doctor workflow 子命令。"""
        args = self.parser.parse_args(["doctor", "workflow"])
        self.assertEqual(args.subcommand, "workflow")

    def test_doctor_check_workflow_option(self):
        """Unread-messages workflow selection is accepted for doctor check/fix."""
        args = self.parser.parse_args(["doctor", "check", "--workflow", "unread-messages"])
        self.assertEqual(args.subcommand, "check")
        self.assertEqual(args.workflow, "unread-messages")

    def test_doctor_check_probe_option(self):
        """探针参数保留未指定、显式开启与显式关闭三态。"""
        for flags, expected in (([], None), (["--probe-llm"], True), (["--no-probe-llm"], False)):
            with self.subTest(flags=flags):
                args = self.parser.parse_args(["doctor", "check", *flags])
                self.assertIs(args.probe_llm, expected)

    def test_query_jobs_command(self):
        """测试 query jobs 子命令。"""
        args = self.parser.parse_args(["query", "jobs", "--limit", "20"])
        self.assertEqual(args.command, "query")
        self.assertEqual(args.subcommand, "jobs")
        self.assertEqual(args.limit, 20)
        self.assertFalse(args.pending)

    def test_query_jobs_pending(self):
        """测试 query jobs --pending 参数。"""
        args = self.parser.parse_args(["query", "jobs", "--pending", "--platform", "boss"])
        self.assertTrue(args.pending)
        self.assertEqual(args.platform, "boss")

    def test_query_conversations_command_removed(self):
        """历史会话待处理查询命令已下线。"""
        with self.assertRaises(SystemExit):
            self.parser.parse_args(["query", "conversations"])

    def test_inbox_reply_confirmed_replace_draft_flag_defaults_off(self):
        """reply 的显式草稿替换确认默认关闭，帮助说明含义与风险；verify 不接受该参数。"""

        default = self.parser.parse_args(
            ["inbox", "reply", "item-1", "--text-file", "reply.txt", "--serial", "s1"])
        explicit = self.parser.parse_args(
            ["inbox", "reply", "item-1", "--text-file", "reply.txt", "--serial", "s1",
             "--confirmed-replace-draft"])
        self.assertIs(default.confirmed_replace_draft, False)
        self.assertIs(explicit.confirmed_replace_draft, True)
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            with self.assertRaises(SystemExit) as raised:
                self.parser.parse_args(["inbox", "reply", "--help"])
        self.assertEqual(raised.exception.code, 0)
        help_text = stdout.getvalue()
        self.assertIn("--confirmed-replace-draft", help_text)
        self.assertIn("清空", help_text)
        with patch("sys.stderr", new_callable=StringIO):
            with self.assertRaises(SystemExit):
                self.parser.parse_args(
                    ["inbox", "verify", "item-1", "--serial", "s1",
                     "--confirmed-replace-draft"])

    def test_inbox_dismiss_accepts_note_and_legacy_reason(self):
        """dismiss 使用规格要求的 --note，同时兼容历史 --reason。"""

        note = self.parser.parse_args(["inbox", "dismiss", "item-1", "--note", "核对后关闭"])
        reason = self.parser.parse_args(["inbox", "dismiss", "item-1", "--reason", "历史参数"])
        self.assertEqual(note.reason, "核对后关闭")
        self.assertEqual(reason.reason, "历史参数")

    def test_inbox_dismiss_accepts_followup_id_without_item(self):
        """dismiss 可按待办主键精确关闭，此时 item 可省略。"""

        args = self.parser.parse_args(
            ["inbox", "dismiss", "--followup-id", "213", "--note", "附件待办核对关闭"])
        self.assertIsNone(args.item)
        self.assertEqual(args.followup_id, 213)
        self.assertEqual(args.reason, "附件待办核对关闭")

    def test_workflow_command(self):
        """测试 workflow 命令。"""
        args = self.parser.parse_args(["workflow", "my-workflow-123"])
        self.assertEqual(args.command, "workflow")
        self.assertEqual(args.workflow_id, "my-workflow-123")
        self.assertEqual(args.format, "text")

    def test_workflow_id_is_required_and_shown_in_usage(self):
        """缺少 workflow ID 时由 argparse 返回标准参数错误。"""
        with patch("sys.stderr", new_callable=StringIO) as stderr:
            with self.assertRaises(SystemExit) as raised:
                self.parser.parse_args(["workflow"])

        self.assertEqual(raised.exception.code, 2)
        self.assertIn("usage:", stderr.getvalue())
        self.assertIn("the following arguments are required: workflow_id", stderr.getvalue())

    def test_workflow_help_shows_required_workflow_id(self):
        """workflow 帮助将 workflow ID 显示为必填位置参数。"""
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            with self.assertRaises(SystemExit) as raised:
                self.parser.parse_args(["workflow", "--help"])

        self.assertEqual(raised.exception.code, 0)
        self.assertIn("workflow_id\n\npositional arguments:", stdout.getvalue())

    def test_workflow_command_json_format(self):
        """测试 workflow 命令 JSON 格式。"""
        args = self.parser.parse_args(["workflow", "test-wf", "--format", "json"])
        self.assertEqual(args.format, "json")

    def test_workflow_new_jobs_evidence_dir(self):
        """测试 new-jobs 可选本机取证目录参数解析。"""
        args = self.parser.parse_args([
            "workflow", "new-jobs", "--serial", "serial-1",
            "--evidence-dir", "data/acceptance/demo",
        ])
        self.assertEqual(args.serial, "serial-1")
        self.assertEqual(args.evidence_dir, "data/acceptance/demo")


    def test_cleanup_dry_run_option_is_explicit_and_defaults_false(self):
        """cleanup 接受显式 dry-run，未传入时不能默认开启只读模式。"""

        dry_run = self.parser.parse_args([
            "workflow", "cleanup", "--serial", "synthetic", "--dry-run",
        ])
        default = self.parser.parse_args([
            "workflow", "cleanup", "--serial", "synthetic",
        ])
        self.assertEqual(dry_run.workflow_id, "cleanup")
        self.assertTrue(dry_run.dry_run)
        self.assertFalse(default.dry_run)

    def test_unread_workflow_database_override(self):
        """Unread workflow accepts a one-run database path override."""
        args = self.parser.parse_args([
            "workflow", "unread-messages", "--serial", "synthetic", "--db", "acceptance.sqlite3",
        ])
        self.assertEqual(args.db, "acceptance.sqlite3")

    def test_unread_capture_mode_is_rejected_and_conversation_limit_is_opt_in(self):
        """The removed capture-only mode is no longer accepted; the conversation cap remains."""
        with patch("sys.stderr", new_callable=StringIO):
            with self.assertRaises(SystemExit):
                self.parser.parse_args([
                    "workflow", "unread-messages", "--serial", "synthetic", "--capture-only",
                ])

        args = self.parser.parse_args([
            "workflow", "unread-messages", "--serial", "synthetic",
            "--max-conversations", "1",
        ])
        self.assertEqual(args.max_conversations, "1")

        defaults = self.parser.parse_args([
            "workflow", "unread-messages", "--serial", "synthetic",
        ])
        self.assertIsNone(defaults.max_conversations)
        self.assertFalse(hasattr(defaults, "capture_only"))

    def test_database_override_defaults_to_unset(self):
        """Other workflow invocations do not override the configured database by default."""
        args = self.parser.parse_args(["workflow", "unread-messages", "--serial", "synthetic"])
        self.assertIsNone(args.db)

    @patch("cli.main.load_settings")
    def test_new_jobs_override_is_rejected_before_loading_settings(self, mock_load_settings):
        """The unsupported new-jobs option is rejected before configuration loading."""
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            result = main(["workflow", "new-jobs", "--serial", "synthetic", "--db", "unused.sqlite3"])

        self.assertEqual(result, 2)
        self.assertIn("db_override_unsupported", stdout.getvalue())
        mock_load_settings.assert_not_called()

    @patch("cli.main.load_settings")
    def test_unread_options_are_rejected_for_new_jobs_before_settings(self, mock_load_settings):
        """Unread-only scope and limit flags cannot change the new-jobs route."""
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            result = main([
                "workflow", "new-jobs", "--serial", "synthetic",
                "--max-conversations", "1",
            ])

        self.assertEqual(result, 2)
        self.assertEqual(json.loads(stdout.getvalue())["reason"], "unread_options_unsupported")
        mock_load_settings.assert_not_called()

    @patch("cli.main.load_settings")
    def test_out_of_range_conversation_limit_is_json_before_settings(self, mock_load_settings):
        """Invalid bounds fail before configuration, database, or device setup."""
        for limit in ("0", "-1", "abc", None):
            with self.subTest(limit=limit):
                arguments = [
                    "workflow", "unread-messages", "--serial", "synthetic",
                    "--max-conversations",
                ]
                if limit is not None:
                    arguments.append(limit)
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    result = main(arguments)

                self.assertEqual(result, 2)
                payload = json.loads(stdout.getvalue())
                self.assertEqual(payload["reason"], "max_conversations_invalid")
                self.assertEqual(payload["execution_mode"], "decision")
                self.assertIsNone(payload["conversation_limit"])
                self.assertNotIn("intent_judgment", payload)
                self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)
                mock_load_settings.assert_not_called()


class TestMainFunction(unittest.TestCase):
    """主函数行为测试。"""

    def test_no_arguments_shows_help(self):
        """测试无参数时显示帮助信息。"""
        with patch("sys.stdout", new_callable=StringIO):
            result = main([])
            self.assertEqual(result, 0)

    def test_help_flag(self):
        """测试 --help 标志。"""
        with self.assertRaises(SystemExit) as cm:
            with patch("sys.stdout", new_callable=StringIO):
                main(["--help"])
        self.assertEqual(cm.exception.code, 0)

    @patch("cli.main.doctor_command")
    def test_doctor_handler_called(self, mock_handler):
        """测试 doctor 命令调用处理器。"""
        mock_handler.return_value = 0
        result = main(["doctor"])
        mock_handler.assert_called_once()
        self.assertEqual(result, 0)

    @patch("cli.main.query_command")
    def test_query_handler_called(self, mock_handler):
        """测试 query 命令调用处理器。"""
        mock_handler.return_value = 0
        result = main(["query", "jobs"])
        mock_handler.assert_called_once()
        self.assertEqual(result, 0)

    @patch("cli.main.workflow_command")
    def test_workflow_handler_called(self, mock_handler):
        """测试 workflow 命令调用处理器。"""
        mock_handler.return_value = 0
        result = main(["workflow", "test-wf"])
        mock_handler.assert_called_once()
        self.assertEqual(result, 0)

    @patch("cli.main.doctor_command")
    def test_handler_error_exit_code(self, mock_handler):
        """测试处理器返回错误代码。"""
        mock_handler.return_value = 1
        result = main(["doctor"])
        self.assertEqual(result, 1)

    @patch("cli.main.load_settings")
    def test_cleanup_missing_serial_emits_sanitized_json(self, mock_load_settings):
        """cleanup 缺少 serial 时在配置和设备初始化前输出单行脱敏错误。"""

        with patch("sys.stdout", new_callable=StringIO) as stdout:
            result = main(["workflow", "cleanup", "--dry-run"])

        payload = json.loads(stdout.getvalue())
        self.assertEqual(result, 2)
        self.assertEqual(payload["reason"], "serial_required")
        self.assertTrue(payload["dry_run"])
        self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)
        mock_load_settings.assert_not_called()

    @patch("cli.main.load_settings")
    def test_cleanup_config_error_does_not_leak_secret(self, mock_load_settings):
        """cleanup 配置错误只输出稳定错误码，不把 .env 内容写到终端。"""

        mock_load_settings.side_effect = ConfigError("MESSAGE_CLEANUP_DAYS=secret-value")
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            with patch("sys.stderr", new_callable=StringIO) as stderr:
                result = main([
                    "workflow", "cleanup", "--serial", "synthetic", "--dry-run",
                ])

        payload = json.loads(stdout.getvalue())
        self.assertEqual(result, 2)
        self.assertEqual(payload["reason"], "settings_invalid")
        self.assertEqual(stderr.getvalue(), "")
        self.assertNotIn("secret-value", stdout.getvalue())
        self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)

    @patch("cli.main.load_settings")
    def test_cleanup_without_mode_fails_before_settings_or_device(self, mock_load_settings):
        """cleanup 必须显式给出 --dry-run 或 --delete，否则在配置/设备前报参数错误。"""

        with patch("cli.commands.cleanup.AndroidAdbDevice") as device_factory:
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                result = main(["workflow", "cleanup", "--serial", "synthetic"])

        payload = json.loads(stdout.getvalue())
        self.assertEqual(result, 2)
        self.assertEqual(payload["reason"], "mode_required")
        self.assertFalse(payload["dry_run"])
        self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)
        mock_load_settings.assert_not_called()
        device_factory.assert_not_called()

    @patch("cli.main.load_settings")
    def test_cleanup_dry_run_and_delete_are_mutually_exclusive(self, mock_load_settings):
        """--dry-run 与 --delete 互斥，同时给出时在配置/设备前报参数错误。"""

        with patch("sys.stdout", new_callable=StringIO) as stdout:
            result = main([
                "workflow", "cleanup", "--serial", "synthetic", "--dry-run", "--delete",
            ])

        payload = json.loads(stdout.getvalue())
        self.assertEqual(result, 2)
        self.assertEqual(payload["reason"], "dry_run_delete_conflict")
        self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)
        mock_load_settings.assert_not_called()

    @patch("cli.main.load_settings")
    def test_dry_run_is_rejected_for_other_workflows_before_settings(self, mock_load_settings):
        """dry-run 只属于 cleanup，其他工作流不得静默忽略该参数。"""

        with patch("sys.stdout", new_callable=StringIO) as stdout:
            result = main([
                "workflow", "new-jobs", "--serial", "synthetic", "--dry-run",
            ])

        payload = json.loads(stdout.getvalue())
        self.assertEqual(result, 2)
        self.assertEqual(payload["reason"], "dry_run_unsupported")
        self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)
        mock_load_settings.assert_not_called()

    def test_keyboard_interrupt_handling(self):
        """测试键盘中断处理。"""
        with patch("cli.main.doctor_command", side_effect=KeyboardInterrupt):
            with patch("sys.stderr", new_callable=StringIO):
                result = main(["doctor"])
                self.assertEqual(result, 130)

    def test_exception_handling(self):
        """测试异常处理。"""
        with patch("cli.main.doctor_command", side_effect=RuntimeError("test error")):
            with patch("sys.stderr", new_callable=StringIO):
                result = main(["doctor"])
                self.assertEqual(result, 1)


if __name__ == "__main__":
    unittest.main()
