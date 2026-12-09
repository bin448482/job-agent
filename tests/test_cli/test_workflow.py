"""工作流命令单元测试。"""

import argparse
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from actions.boss.messages import (
    ConversationFilterMode,
    ConversationKind,
    ConversationRef,
    ConversationSummary,
)
from cli.commands.workflow import _format_result, workflow_command
from cli.main import main
from config.settings import Settings
from database.queries import open_db
from workflows import monitor
from workflows.boss.message_cleanup import (
    SHANGHAI,
    ConversationTime,
    _target_hash,
    classify_cleanup_candidate,
    cleanup_cutoff,
    cleanup_identity,
    is_cleanup_eligible,
    parse_conversation_time,
    run_message_cleanup_delete,
)


class TestResultFormatting(unittest.TestCase):
    """工作流结果格式化测试。"""

    def test_dict_text_format(self):
        """测试字典文本格式。"""
        result = {"status": "success", "workflow_id": "wf-123", "duration": 2.5}
        formatted = _format_result(result, "text")
        self.assertIn("status", formatted)
        self.assertIn("success", formatted)

    def test_dict_json_format(self):
        """测试字典 JSON 格式。"""
        result = {"status": "success", "workflow_id": "wf-123"}
        formatted = _format_result(result, "json")
        parsed = json.loads(formatted)
        self.assertEqual(parsed, result)

    def test_object_text_format(self):
        """测试对象文本格式。"""

        class Result:
            def __init__(self):
                self.status = "success"
                self.message = "Done"

        result = Result()
        formatted = _format_result(result, "text")
        self.assertIn("status", formatted)
        self.assertIn("success", formatted)

    def test_string_result_format(self):
        """测试字符串结果格式。"""
        result = "Workflow executed successfully"
        formatted = _format_result(result, "text")
        self.assertEqual(formatted, result)

    def test_error_result_text_format(self):
        """测试错误结果文本格式。"""
        result = {"error": "Workflow failed", "reason": "timeout"}
        formatted = _format_result(result, "text")
        self.assertIn("error", formatted)
        self.assertIn("Workflow failed", formatted)


class TestWorkflowCommand(unittest.TestCase):
    """工作流命令测试。"""

    @patch("cli.commands.workflow.get_workflow")
    @patch("cli.commands.workflow.run_workflow")
    def test_workflow_execution_success(self, mock_run, mock_get):
        """测试工作流成功执行。"""
        mock_get.return_value = {"id": "wf-123", "name": "test"}
        mock_run.return_value = {"status": "success"}

        with patch("sys.stdout", new_callable=StringIO):
            args = argparse.Namespace(workflow_id="wf-123", format="text")
            result = workflow_command(args)

        self.assertEqual(result, 0)
        mock_get.assert_called_once_with("wf-123")
        mock_run.assert_called_once_with("wf-123")

    @patch("cli.commands.workflow.get_workflow")
    def test_workflow_not_found(self, mock_get):
        """测试工作流不存在。"""
        mock_get.return_value = None

        with patch("sys.stderr", new_callable=StringIO):
            args = argparse.Namespace(workflow_id="nonexistent", format="text")
            result = workflow_command(args)

        self.assertEqual(result, 1)

    def test_workflow_id_missing(self):
        """测试缺少工作流 ID。"""
        with patch("sys.stderr", new_callable=StringIO):
            args = argparse.Namespace(workflow_id=None, format="text")
            result = workflow_command(args)

        self.assertEqual(result, 1)

    @patch("cli.commands.workflow.get_workflow")
    @patch("cli.commands.workflow.run_workflow")
    def test_workflow_json_output(self, mock_run, mock_get):
        """测试 JSON 格式输出。"""
        mock_get.return_value = {"id": "wf-123"}
        mock_run.return_value = {"status": "success", "duration": 5.2}

        with patch("sys.stdout", new_callable=StringIO) as mock_stdout:
            args = argparse.Namespace(workflow_id="wf-123", format="json")
            result = workflow_command(args)

        self.assertEqual(result, 0)
        output = mock_stdout.getvalue()
        parsed = json.loads(output)
        self.assertEqual(parsed["status"], "success")

    @patch("cli.commands.workflow.get_workflow")
    def test_workflow_execution_exception(self, mock_get):
        """测试工作流执行异常。"""
        mock_get.return_value = {"id": "wf-123"}

        with patch("cli.commands.workflow.run_workflow", side_effect=RuntimeError("execution failed")):
            with patch("sys.stderr", new_callable=StringIO):
                args = argparse.Namespace(workflow_id="wf-123", format="text")
                result = workflow_command(args)

        self.assertEqual(result, 1)

    def test_workflow_module_unavailable(self):
        """测试工作流模块不可用。"""
        with patch("cli.commands.workflow.get_workflow", None):
            with patch("sys.stderr", new_callable=StringIO):
                args = argparse.Namespace(workflow_id="wf-123", format="text")
                result = workflow_command(args)

        self.assertEqual(result, 1)

    @patch("cli.commands.workflow.new_jobs_command")
    def test_new_jobs_explicitly_rejects_database_override(self, mock_new_jobs):
        """new-jobs reports that the unread-only database option is unsupported."""
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            result = workflow_command(argparse.Namespace(
                workflow_id="new-jobs", serial="synthetic", db="acceptance.sqlite3",
            ))

        self.assertEqual(result, 2)
        self.assertEqual(json.loads(stdout.getvalue())["reason"], "db_override_unsupported")
        mock_new_jobs.assert_not_called()

    @patch("cli.commands.workflow.new_jobs_command")
    def test_new_jobs_without_override_preserves_existing_route(self, mock_new_jobs):
        """new-jobs still reaches its existing handler when no override is supplied."""
        mock_new_jobs.return_value = 0
        result = workflow_command(argparse.Namespace(
            workflow_id="new-jobs", serial="synthetic", db=None,
        ))

        self.assertEqual(result, 0)
        mock_new_jobs.assert_called_once()


class TestUnreadDatabaseOverride(unittest.TestCase):
    """未读 CLI 数据库路径覆盖及设备创建边界测试。"""

    def _invoke_cli(self, db_path: str, default_db: str) -> int:
        """Invoke the production CLI route with isolated settings and a synthetic path."""
        with patch("cli.main.load_settings", return_value=Settings(db_path=default_db)):
            return main([
                "workflow", "unread-messages", "--serial", "synthetic", "--max-seconds", "60",
                "--db", db_path,
            ])

    def _successful_preflight(self):
        """Return a synthetic profile and passing preflight result for local database tests."""
        return (
            patch(
                "llm.preflight.check_llm_preflight",
                return_value=SimpleNamespace(ok=True, blocking_codes=[]),
            ),
            patch(
                "llm.preflight.load_profile",
                return_value=SimpleNamespace(valid=True, profile=object(), error_code=None),
            ),
        )

    def test_override_opens_only_existing_complete_database(self):
        """The selected synthetic database opens and the configured fallback stays untouched."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected_db = root / "acceptance.sqlite3"
            default_db = root / "default.sqlite3"
            connection = open_db(selected_db)
            connection.close()
            check_preflight, load_profile = self._successful_preflight()
            with check_preflight, load_profile:
                with patch("cli.commands.unread_messages.AndroidAdbDevice") as device_factory:
                    with patch("cli.commands.unread_messages.TraceContext.create", return_value=object()):
                        with patch("cli.commands.unread_messages.BossActions"):
                            with patch("cli.commands.unread_messages.RunContext"):
                                with patch(
                                    "workflows.boss.unread_messages.run_unread_message_batch",
                                    return_value={"status": "completed"},
                                ) as run_batch:
                                    with patch("sys.stdout", new_callable=StringIO) as stdout:
                                        result = self._invoke_cli(str(selected_db), str(default_db))

            self.assertEqual(result, 0)
            self.assertEqual(json.loads(stdout.getvalue())["status"], "completed")
            device_factory.assert_called_once()
            batch_kwargs = run_batch.call_args.kwargs
            self.assertIsNotNone(batch_kwargs["profile"])
            self.assertIsNone(batch_kwargs["max_conversations"])
            self.assertNotIn("capture_only", batch_kwargs)
            self.assertTrue(selected_db.is_file())
            self.assertFalse(default_db.exists())

    def test_missing_empty_and_corrupt_databases_fail_before_device_creation(self):
        """Invalid paths return one JSON result without creating a database or device."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing_db = root / "missing.sqlite3"
            empty_db = root / "empty.sqlite3"
            empty_db.touch()
            corrupt_db = root / "corrupt.sqlite3"
            corrupt_contents = b"synthetic corrupt sqlite bytes"
            corrupt_db.write_bytes(corrupt_contents)
            check_preflight, load_profile = self._successful_preflight()
            with check_preflight, load_profile:
                with patch("cli.commands.unread_messages.AndroidAdbDevice") as device_factory:
                    for database_path in (missing_db, empty_db, corrupt_db):
                        with self.subTest(path=database_path.name):
                            with patch("sys.stdout", new_callable=StringIO) as stdout:
                                result = self._invoke_cli(
                                    str(database_path), str(root / "default.sqlite3")
                                )

                            self.assertEqual(result, 1)
                            payload = json.loads(stdout.getvalue())
                            self.assertEqual(payload["status"], "failed")
                            self.assertIn(payload["reason"], {
                                "database_unavailable", "database_schema_invalid",
                            })
                            self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)
                            device_factory.assert_not_called()

            self.assertFalse(missing_db.exists())
            self.assertEqual(empty_db.stat().st_size, 0)
            self.assertEqual(corrupt_db.read_bytes(), corrupt_contents)


class TestMessageCleanupWorkflow(unittest.TestCase):
    """消息清理时间、身份和候选的离线合同测试。"""

    NOW = datetime(2026, 12, 8, 12, 34, 56, tzinfo=SHANGHAI)
    CUTOFF = datetime(2026, 12, 1, 12, 34, 56, tzinfo=SHANGHAI)

    def _summary(
        self,
        stable_id="stable-synthetic",
        *,
        contact="Synthetic Contact",
        company="Synthetic Company",
        job="Synthetic Job",
        timestamp="2026/11/30",
        kind=ConversationKind.HR,
        unread=False,
        identity_ambiguous=False,
    ):
        """构造不含真实身份的会话摘要。"""

        return ConversationSummary(
            ref=ConversationRef(
                stable_id=stable_id,
                contact=contact,
                company=company,
                job=job,
                identity_ambiguous=identity_ambiguous,
            ),
            preview="Synthetic preview must stay private",
            timestamp_text=timestamp,
            timestamp=timestamp,
            unread=unread,
            kind=kind,
            bounds=(0, 0, 100, 100),
        )

    def test_conversation_time_parser_covers_supported_and_unknown_forms(self):
        """时间解析器对相对、星期、月日和绝对日期均给出保守上界。"""

        cases = (
            (None, None, "unknown", "timestamp_text_missing"),
            ("", None, "unknown", "timestamp_text_empty"),
            ("   ", None, "unknown", "timestamp_text_empty"),
            ("刚刚", self.NOW, "instant", "just_now"),
            ("10:30", None, "unknown", "time_without_date"),
            ("今天", datetime(2026, 12, 8, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "relative_today"),
            ("昨天", datetime(2026, 12, 7, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "relative_1d"),
            ("前天", datetime(2026, 12, 6, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "relative_2d"),
            ("今天 10:30", datetime(2026, 12, 8, 10, 30, 59, tzinfo=SHANGHAI),
             "minute", "relative_day_with_time"),
            ("  昨天   10:30  ", datetime(2026, 12, 7, 10, 30, 59, tzinfo=SHANGHAI),
             "minute", "relative_day_with_time"),
            ("前天 23:59", datetime(2026, 12, 6, 23, 59, 59, tzinfo=SHANGHAI),
             "minute", "relative_day_with_time"),
            ("星期一", datetime(2026, 12, 7, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "weekday"),
            ("星期二", datetime(2026, 12, 8, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "weekday"),
            ("星期日", datetime(2026, 12, 6, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "weekday"),
            ("周日", datetime(2026, 12, 6, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "weekday"),
            ("周天", datetime(2026, 12, 6, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "weekday"),
            ("12月7日", datetime(2026, 12, 7, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "month_day"),
            ("12月9日", datetime(2025, 12, 9, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "month_day"),
            ("2月30日", None, "unknown", "month_day_invalid_or_future"),
            ("2026/12/07", datetime(2026, 12, 7, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "absolute_date"),
            ("2026-12-08", datetime(2026, 12, 8, 23, 59, 59, tzinfo=SHANGHAI),
             "day", "absolute_date"),
            ("2026/12/09", None, "unknown", "date_future"),
            ("2026-02-30", None, "unknown", "date_invalid"),
            ("未知时间", None, "unknown", "timestamp_unsupported"),
            ("今天25:00", None, "unknown", "timestamp_unsupported"),
        )
        for text, upper_bound, precision, evidence in cases:
            with self.subTest(text=text, evidence=evidence):
                parsed = parse_conversation_time(text, now=self.NOW)
                self.assertEqual(parsed.upper_bound, upper_bound)
                self.assertEqual(parsed.precision, precision)
                self.assertEqual(parsed.evidence, evidence)

        converted = parse_conversation_time(
            "今天", now=datetime(2026, 12, 7, 16, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(
            converted.upper_bound,
            datetime(2026, 12, 8, 23, 59, 59, tzinfo=SHANGHAI),
        )

    def test_cutoff_is_strict_24_hour_window_in_shanghai(self):
        """截止时间换算上海时区，并且等于截止时间的上界仍视为未超期。"""

        cutoff = cleanup_cutoff(
            datetime(2026, 12, 1, 16, 0, tzinfo=timezone.utc), 7,
        )
        expected = datetime(2026, 11, 25, 0, 0, tzinfo=SHANGHAI)
        self.assertEqual(cutoff, expected)
        self.assertEqual(cutoff.utcoffset(), timedelta(hours=8))
        self.assertFalse(is_cleanup_eligible(ConversationTime(expected, "instant", "test"), cutoff))
        self.assertTrue(is_cleanup_eligible(
            ConversationTime(expected - timedelta(microseconds=1), "instant", "test"),
            cutoff,
        ))
        self.assertEqual(
            cleanup_cutoff(datetime(2026, 12, 1, 16, 0), 7),
            datetime(2026, 11, 24, 16, 0, tzinfo=SHANGHAI),
        )
        for invalid in (0, -1, True, 1.0, "7"):
            with self.subTest(days=invalid):
                with self.assertRaises(ValueError):
                    cleanup_cutoff(self.NOW, invalid)

    def test_identity_prefers_stable_id_and_requires_complete_fallback(self):
        """稳定会话 ID 优先；字段回退必须有类型、联系人、公司和职位。"""

        stable = self._summary(stable_id="  stable-alpha  ")
        self.assertEqual(cleanup_identity(stable), ("stable_id", "stable-alpha"))

        fallback = self._summary(
            stable_id=None,
            contact="  Synthetic   Contact ",
            company=" Synthetic Company ",
            job=" Synthetic Job ",
        )
        self.assertEqual(
            cleanup_identity(fallback),
            ("fields", "hr", "Synthetic Contact", "Synthetic Company", "Synthetic Job"),
        )

        missing_cases = (
            {"contact": None},
            {"contact": "   "},
            {"company": None},
            {"company": "   "},
            {"job": None},
            {"job": "   "},
        )
        for overrides in missing_cases:
            with self.subTest(missing=overrides):
                summary = self._summary(stable_id=None, **overrides)
                self.assertIsNone(cleanup_identity(summary))

    def test_candidate_status_precedence_covers_all_safe_outcomes(self):
        """超期 HR 仅在时间、身份和未读证据完整且已读时进入 eligible。"""

        cases = (
            ("unsupported_system", self._summary(
                timestamp="2026/11/30", kind=ConversationKind.SYSTEM,
            ), False, "unsupported_kind"),
            ("unsupported_unknown", self._summary(
                timestamp="2026/11/30", kind=ConversationKind.UNKNOWN,
            ), False, "unsupported_kind"),
            ("timestamp_unknown", self._summary(timestamp="10:30"), False,
             "timestamp_unknown"),
            ("too_recent", self._summary(timestamp="2026/12/07"), False, "too_recent"),
            ("identity_incomplete", self._summary(stable_id=None, job=None), False,
             "identity_incomplete"),
            ("identity_ambiguous_argument", self._summary(), True, "identity_ambiguous"),
            ("identity_ambiguous_reference", self._summary(identity_ambiguous=True), False,
             "identity_ambiguous"),
            ("unread_unknown", self._summary(unread=None), False, "unread_unknown"),
            ("pending_unread", self._summary(unread=True), False, "pending_unread"),
            ("eligible", self._summary(timestamp="2026/11/30", unread=False), False,
             "eligible"),
        )
        for name, summary, ambiguous, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(
                    classify_cleanup_candidate(
                        summary,
                        now=self.NOW,
                        cutoff=self.CUTOFF,
                        identity_ambiguous=ambiguous,
                    ),
                    expected,
                )


class TestMessageCleanupCommand(unittest.TestCase):
    """消息清理 dry-run、参数隔离和未校准删除边界测试。"""

    def _args(self, **overrides):
        """构造清理命令的完整合成参数命名空间。"""

        values = {
            "workflow_id": "cleanup",
            "serial": "synthetic",
            "action": None,
            "db": None,
            "max_conversations": None,
            "manual": False,
            "authorize_replies": False,
            "authorize_resume": False,
            "authorize_wechat": False,
            "authorize_phone": False,
            "evidence_dir": None,
            "format": "json",
            "expect_conversation": None,
            "max_seconds": 60,
            "dry_run": True,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_dry_run_builds_only_scan_dependencies_and_emits_one_safe_line(self):
        """dry-run 只执行扫描路径，并只输出不含身份或路径的计数摘要。"""

        payload = {
            "workflow": "message_cleanup",
            "operation_id": "message-cleanup-synthetic",
            "status": "completed",
            "reason": None,
            "dry_run": True,
            "cleanup_days": 7,
            "scan_complete": True,
            "scanned_conversations": 2,
            "eligible_conversations": 1,
            "deleted": 0,
            "skipped_recent": 1,
            "skipped_timestamp_unknown": 0,
            "skipped_identity_incomplete": 0,
            "skipped_identity_ambiguous": 0,
            "skipped_unsupported_kind": 0,
            "pending_unread": 0,
            "unread_unknown": 0,
            "not_performed": 1,
            "unknown": 0,
            "filter_active": False,
            "final_page": "messages",
        }
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(trace_log_dir=directory)
            with patch("cli.commands.cleanup.TraceContext.create", return_value=object()):
                with patch("cli.commands.cleanup.AndroidAdbDevice") as device_factory:
                    with patch("cli.commands.cleanup.BossActions"):
                        with patch(
                            "cli.commands.cleanup.run_message_cleanup",
                            return_value=payload,
                        ) as runner:
                            with patch("sys.stdout", new_callable=StringIO) as stdout:
                                result = workflow_command(self._args(settings=settings))

        self.assertEqual(result, 0)
        device_factory.assert_called_once()
        self.assertTrue(runner.call_args.kwargs["dry_run"])
        self.assertEqual(runner.call_args.kwargs["deletion_days"], 7)
        self.assertEqual(runner.call_args.kwargs["timeout_s"], 60.0)
        output = stdout.getvalue()
        self.assertEqual(len(output.strip().splitlines()), 1)
        self.assertEqual(json.loads(output)["deleted"], 0)
        for forbidden in ("张三", "示例公司", "后端工程师", "你好，最近怎么样", directory, "data/"):
            self.assertNotIn(forbidden, output)

    def test_cleanup_rejects_options_owned_by_other_workflows(self):
        """清理入口拒绝数据库、会话上限、顶部动作、取证和其他授权选项。"""

        cases = (
            ({"db": "synthetic.sqlite3"}, "db_unsupported"),
            ({"max_conversations": "1"}, "max_conversations_unsupported"),
            ({"action": "wechat"}, "action_unsupported"),
            ({"evidence_dir": "data/acceptance/synthetic"}, "evidence_dir_unsupported"),
            ({"authorize_phone": True}, "authorize_phone_unsupported"),
        )
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(trace_log_dir=directory)
            with patch("cli.commands.cleanup.AndroidAdbDevice") as device_factory:
                with patch("cli.commands.cleanup.run_message_cleanup") as runner:
                    for overrides, reason in cases:
                        with self.subTest(reason=reason):
                            with patch("sys.stdout", new_callable=StringIO) as stdout:
                                result = workflow_command(self._args(
                                    settings=settings, **overrides,
                                ))
                            self.assertEqual(result, 2)
                            self.assertEqual(json.loads(stdout.getvalue())["reason"], reason)
        device_factory.assert_not_called()
        runner.assert_not_called()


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


class _FakeCleanupActions:
    """合成清理设备动作：按显式读取/滚动队列返回列表页，记录筛选、滚动与删除顺序。"""

    def __init__(self, *, reads, scrolls=None, applied=None, filter_ok=True,
                 restore_ok=True, restore_page=None, delete_results=None,
                 original_active=False, clock=None, on_delete=None):
        """保存显式读取/滚动队列、已读筛选结果页与删除结果队列。"""

        self._reads = list(reads)
        self._scrolls = list(scrolls or [])
        self._applied = applied
        self._filter_ok = filter_ok
        self._restore_ok = restore_ok
        self._restore_page = restore_page
        self._delete_results = list(delete_results or [])
        self._deleted_keys = set()
        self._clock = clock
        self._on_delete = on_delete
        self.original_active = original_active
        self.delete_calls = []
        self.filter_calls = []
        self.restore_calls = []
        self.scroll_calls = []
        self.call_order = []
        self.device = SimpleNamespace(trace=SimpleNamespace(trace_id="synthetic-trace"))

    def open_messages(self, *, timeout_s):
        """返回合成消息列表页面状态。"""

        from actions.boss.types import PageKind, PageState

        self.call_order.append("open_messages")
        return PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin")

    def read_conversation_list(self, *, timeout_s):
        """按队列弹出下一页；队列耗尽后重复最后一页并剔除已删除会话。"""

        self.call_order.append("read_conversation_list")
        if not self._reads:
            raise AssertionError("unexpected read_conversation_list")
        page = self._reads.pop(0) if len(self._reads) > 1 else self._reads[0]
        return _without_deleted(page, self._deleted_keys)

    def set_conversation_filter(self, mode, *, timeout_s):
        """模拟应用已读筛选；filter_ok=False 时返回未确认结果。"""

        self.filter_calls.append(mode)
        self.call_order.append("set_conversation_filter")
        if not self._filter_ok:
            return _list([], active=False, source="filter_state_unknown")
        return self._applied if self._applied is not None else _list(
            [], active=True, source="read",
        )

    def scroll_conversations(self, direction, *, timeout_s, before=None):
        """按滚动队列返回新视口；队列耗尽后重复最后一页并剔除已删除会话。"""

        self.scroll_calls.append(direction)
        self.call_order.append(f"scroll_{direction}")
        if not self._scrolls:
            raise AssertionError(f"unexpected scroll_conversations({direction})")
        page = self._scrolls.pop(0) if len(self._scrolls) > 1 else self._scrolls[0]
        return _without_deleted(page, self._deleted_keys)

    def restore_conversation_filter(self, *, original_active, timeout_s):
        """模拟恢复筛选；restore_ok=False 时仍返回已读筛选列表。"""

        self.restore_calls.append(original_active)
        self.call_order.append("restore_conversation_filter")
        if not self._restore_ok:
            return _list([], active=True, source="read")
        if self._restore_page is not None:
            return self._restore_page
        return _list([], active=False, source="unfiltered")

    def delete_conversation(self, ref, *, timeout_s):
        """返回队列中的删除结果并记录；仅 deleted 才从后续读中剔除目标。"""

        self.delete_calls.append(ref)
        self.call_order.append("delete_conversation")
        if self._delete_results:
            result = self._delete_results.pop(0)
        else:
            result = _deleted_result(ref)
        if result.status == "deleted":
            self._deleted_keys.add(_ref_key(ref))
        if self._clock is not None:
            self._clock["t"] += 100.0
        if self._on_delete is not None:
            self._on_delete(ref)
        return result


def _ref_key(ref):
    """由引用生成比较用身份键。"""

    if ref.stable_id:
        return ("stable_id", ref.stable_id)
    return ("fields", "hr", ref.contact, ref.company, ref.job)


def _without_deleted(page, deleted_keys):
    """复制列表页并剔除已删除会话。"""

    if not deleted_keys:
        return page
    from dataclasses import replace

    remaining = tuple(
        item for item in page.items if _ref_key(item.ref) not in deleted_keys
    )
    return replace(page, items=remaining)


def _list(items, *, active, source, top=True, bottom=True, changed=True,
          overlap=False):
    """构造一个可指定顶部/底部/位移和重叠证据的合成列表页。"""

    from actions.boss.types import ListPage

    return ListPage(
        items=tuple(items),
        changed=changed,
        top_reached=True if top else None,
        bottom_reached=True if bottom else None,
        filter_active=active,
        filter_source=source,
        overlap_refs=("synthetic-anchor",) if overlap else (),
    )


def _deleted_result(ref):
    """构造成功的 BOSS 删除结果。"""

    from actions.boss.types import DeleteConversationResult, PageKind, PageState

    page = PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin")
    return DeleteConversationResult(
        status="deleted", reason=None, target_key="0123456789abcdef",
        page_before=page, page_after=page, before=None, menu=None,
        confirmation=None, after=None, confirm_clicks=1,
        effect_may_have_occurred=False,
    )


def _status_result(status, reason):
    """构造指定状态的 BOSS 删除结果。"""

    from actions.boss.types import DeleteConversationResult, PageKind, PageState

    page = PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin")
    return DeleteConversationResult(
        status=status, reason=reason, target_key="0123456789abcdef",
        page_before=page, page_after=page, before=None, menu=None,
        confirmation=None, after=None,
        confirm_clicks=0 if status == "not_performed" else 1,
        effect_may_have_occurred=status == "unknown",
    )


def _result_with_evidence(ref):
    """构造一个带四阶段配对证据、状态为 deleted 的删除结果。"""

    from actions.boss.types import (
        DeleteConversationResult,
        PageKind,
        PageState,
        RecoveryEvidence,
    )

    page = PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin")
    evidence = RecoveryEvidence(
        page=page, ui_xml="<hierarchy/>", screenshot=b"PNG", candidates=(),
    )
    return DeleteConversationResult(
        status="deleted", reason=None, target_key="0123456789abcdef",
        page_before=page, page_after=page, before=evidence, menu=evidence,
        confirmation=evidence, after=evidence, confirm_clicks=1,
        effect_may_have_occurred=False,
    )


def _old_summary(stable_id, *, unread=False, timestamp="2026/11/01"):
    """构造一个合成 HR 会话（默认已读、超期）。"""

    return ConversationSummary(
        ref=ConversationRef(
            stable_id=stable_id, contact="Synthetic Contact",
            company="Synthetic Company", job="Synthetic Job",
        ),
        preview="Synthetic preview must stay private",
        timestamp_text=timestamp,
        timestamp=timestamp,
        unread=unread,
        kind=ConversationKind.HR,
        bounds=(0, 0, 100, 100),
    )


class TestMessageCleanupDeleteWorkflow(unittest.TestCase):
    """有删除副作用的清理批次：筛选、候选、先审计后删除、停止与恢复。"""

    NOW = datetime(2026, 12, 8, 12, 0, tzinfo=SHANGHAI)

    def setUp(self):
        """把监控事件与停止哨兵隔离到临时目录，避免污染本机忽略目录。"""

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.monitor_dir = Path(temporary.name)
        patcher = patch(
            "workflows.monitor.default_monitor_root", return_value=self.monitor_dir,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _ctx(self, operation_id="op-cleanup-delete"):
        """建立内存业务库与 operation 记录，返回 RunContext。"""

        from database.models import OperationRecord
        from database.queries import insert_model, transaction
        from workflows.context import RunContext

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_model(connection, OperationRecord(
                operation_id=operation_id, platform="boss",
                workflow_id="message_cleanup", started_at=self.NOW.isoformat(),
            ))
        return RunContext(connection=connection, operation_id=operation_id, max_seconds=120)

    def _cleanup_rows(self, ctx):
        """读取本次运行写入的清理决定行。"""

        return ctx.connection.execute(
            """SELECT subject_key, action_result, action_taken
               FROM workflow_decisions WHERE workflow_id = 'message_cleanup'
               ORDER BY id"""
        ).fetchall()

    def test_deletes_read_expired_and_keeps_unread_and_recent(self):
        """已读超期会话删除一次；未读与过近会话跳过并计数；先审计后删除。"""

        expired = _old_summary("c-old")
        unread = _old_summary("c-unread", unread=True)
        recent = _old_summary("c-recent", timestamp="2026/12/08")
        items = [expired, unread, recent]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered"),  # 运行前筛选
                _list(items, active=True, source="read"),         # 删除后重读视口
            ],
            applied=_list(items, active=True, source="read"),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["scan_complete"])
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["pending_unread"], 1)
        self.assertEqual(result["skipped_recent"], 1)
        self.assertEqual(result["eligible_conversations"], 1)
        self.assertTrue(result["filter_applied"])
        self.assertEqual(len(actions.delete_calls), 1)
        self.assertEqual(actions.delete_calls[0].stable_id, "c-old")
        self.assertLess(
            actions.call_order.index("set_conversation_filter"),
            actions.call_order.index("delete_conversation"),
        )
        last_read = max(
            index for index, name in enumerate(actions.call_order)
            if name == "read_conversation_list"
        )
        self.assertLess(
            actions.call_order.index("delete_conversation"), last_read,
        )
        rows = self._cleanup_rows(ctx)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_result"], "performed")
        self.assertEqual(rows[0]["action_taken"], 1)
        self.assertEqual(actions.restore_calls, [False])
        self.assertFalse(result["filter_restore_failed"])

    def test_deletion_shift_continues_same_viewport(self):
        """删除一条后列表位移：重读当前视口并删除下一条，不重扫全列表。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered"),
                _list(items, active=True, source="read"),  # 删除第一条后重读
            ],
            applied=_list(items, active=True, source="read"),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 2)
        self.assertEqual([ref.stable_id for ref in actions.delete_calls], ["c-1", "c-2"])
        self.assertEqual(actions.scroll_calls, [])
        rows = self._cleanup_rows(ctx)
        self.assertEqual([row["action_result"] for row in rows], ["performed", "performed"])

    def test_continues_next_screen_after_scroll(self):
        """本屏没有候选才向下滚一屏，在新屏定位并删除超期会话。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        expired = _old_summary("c-old")
        first_screen = _list([recent], active=True, source="read", bottom=False)
        second_screen = _list([expired], active=True, source="read", overlap=True)
        actions = _FakeCleanupActions(
            reads=[
                _list([recent], active=False, source="unfiltered"),
                _list([], active=True, source="read"),  # 删除后第二屏已无目标
            ],
            scrolls=[second_screen],
            applied=first_screen,
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(actions.scroll_calls, ["down"])
        self.assertEqual(actions.delete_calls[0].stable_id, "c-old")

    def test_no_candidate_scrolls_to_bottom_and_completes(self):
        """全部视口都没有候选时逐屏滚到底并报告 completed、deleted=0。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        first_screen = _list([recent], active=True, source="read", bottom=False)
        last_screen = _list([recent], active=True, source="read", overlap=True)
        actions = _FakeCleanupActions(
            reads=[_list([recent], active=False, source="unfiltered")],
            scrolls=[last_screen],
            applied=first_screen,
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["scan_reason"], "complete")
        self.assertEqual(actions.scroll_calls, ["down"])

    def test_delete_does_not_scroll_up_and_reports_top_not_verified(self):
        """删除批次不再上滑：起始页无顶部标记时直接向下处理，边界报 top_not_verified。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        actions = _FakeCleanupActions(
            reads=[_list([recent], active=False, source="unfiltered")],
            applied=_list([recent], active=True, source="read", top=False, bottom=True),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertNotIn("up", actions.scroll_calls)
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["reason"], "top_not_verified")
        self.assertFalse(result["scan_complete"])

    def test_delete_from_applied_viewport_scrolls_down_only(self):
        """起始页无顶部标记时从当前视口直接向下删除，全程不出现向上滚动。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        expired = _old_summary("c-old")
        first_screen = _list(
            [recent], active=True, source="read", top=False, bottom=False,
        )
        second_screen = _list(
            [expired], active=True, source="read", bottom=True, overlap=True,
        )
        actions = _FakeCleanupActions(
            reads=[
                _list([recent], active=False, source="unfiltered"),
                _list([], active=True, source="read"),  # 删除后重读当前视口
            ],
            scrolls=[second_screen],
            applied=first_screen,
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertNotIn("up", actions.scroll_calls)
        self.assertEqual(actions.scroll_calls, ["down"])
        self.assertEqual(actions.filter_calls, [ConversationFilterMode.READ])
        self.assertEqual([ref.stable_id for ref in actions.delete_calls], ["c-old"])
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["reason"], "top_not_verified")
        self.assertFalse(result["scan_complete"])

    def test_explicit_top_marker_still_completes_without_scroll_up(self):
        """起始页带显式顶部标记时仍可声明完整扫描，且不调用向上滚动。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        actions = _FakeCleanupActions(
            reads=[_list([recent], active=False, source="unfiltered")],
            applied=_list([recent], active=True, source="read", top=True, bottom=True),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertNotIn("up", actions.scroll_calls)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["scan_complete"])
        self.assertEqual(result["scan_reason"], "complete")

    def test_filter_lost_on_downward_scroll_stops_batch(self):
        """向下滚动后已读筛选丢失时立即停止，不删除也不宣称完整扫描。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        actions = _FakeCleanupActions(
            reads=[_list([recent], active=False, source="unfiltered")],
            scrolls=[_list([recent], active=False, source="unfiltered")],
            applied=_list([recent], active=True, source="read", top=True, bottom=False),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_lost")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(actions.delete_calls, [])

    def test_no_progress_scroll_stops_without_delete(self):
        """向下滚动不再移动视口时在边界停止，不删除也不谎报完整扫描。"""

        screen = _list([], active=True, source="read", bottom=False)
        unchanged = _list(
            [], active=True, source="read", bottom=False, changed=False,
        )
        actions = _FakeCleanupActions(
            reads=[_list([], active=False, source="unfiltered")],
            scrolls=[unchanged],
            applied=screen,
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["reason"], "no_progress")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(actions.delete_calls, [])

    def test_filter_application_unconfirmed_does_not_delete(self):
        """无法确认已读筛选时不删除并报告 filter_application_unconfirmed。"""

        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[_list([expired], active=False, source="unfiltered")],
            filter_ok=False,
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_application_unconfirmed")
        self.assertFalse(result["filter_applied"])
        self.assertEqual(actions.delete_calls, [])

    def test_not_performed_stops_batch_after_recording(self):
        """删除返回 not_performed 时记录并停止整批，不删除下一条。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered")],
            applied=_list(items, active=True, source="read"),
            delete_results=[_status_result("not_performed", "target_unavailable")],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["reason"], "target_unavailable")
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["not_performed"], 1)
        self.assertEqual(len(actions.delete_calls), 1)
        rows = self._cleanup_rows(ctx)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_result"], "not_performed")

    def test_unknown_stops_batch_and_does_not_delete_second(self):
        """删除返回 unknown 时记录 unknown 并立即停止，不重试也不删第二条。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered")],
            applied=_list(items, active=True, source="read"),
            delete_results=[_status_result("unknown", "target_still_present")],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["unknown"], 1)
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(len(actions.delete_calls), 1)
        rows = self._cleanup_rows(ctx)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_result"], "unknown")
        self.assertEqual(rows[0]["action_taken"], 1)

    def test_budget_exhaustion_keeps_deleted_count(self):
        """预算在删除后耗尽时停止并保留已删除计数，不继续派发第二条。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        clock = {"t": 0.0}
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered")],
            applied=_list(items, active=True, source="read"),
            clock=clock,
        )
        ctx = self._ctx()

        with patch(
            "workflows.boss.message_cleanup.time.monotonic",
            side_effect=lambda: clock["t"],
        ):
            result = run_message_cleanup_delete(
                ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
                timeout_s=60, now=self.NOW,
            )

        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reason"], "budget_exhausted")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(len(actions.delete_calls), 1)
        self.assertEqual(len(self._cleanup_rows(ctx)), 1)

    def test_filter_restore_failure_is_reported_but_deletion_stands(self):
        """筛选恢复失败标记 filter_restore_failed，但已发生的删除事实不变。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered"),
                _list([], active=True, source="read"),
            ],
            applied=_list(items, active=True, source="read"),
            restore_ok=False,
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["deleted"], 1)
        self.assertTrue(result["filter_restore_failed"])

    def test_filter_restore_success_does_not_misreport_unknown_original(self):
        """运行前筛选未知但恢复后列表已无筛选时不得误报 filter_restore_failed。"""

        expired = _old_summary("c-old")
        items = [expired]
        unknown_filter = _list(
            items, active=None, source="filter_state_unknown",
        )
        actions = _FakeCleanupActions(
            reads=[unknown_filter, _list([], active=True, source="read")],
            applied=_list(items, active=True, source="read"),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["deleted"], 1)
        self.assertFalse(result["filter_restore_failed"])

    def test_audit_failure_before_delete_stops_without_authority(self):
        """审计预留失败时不派发删除并停止整批。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered")],
            applied=_list(items, active=True, source="read"),
        )
        ctx = self._ctx()

        with patch(
            "workflows.records.reserve_message_cleanup",
            side_effect=RuntimeError("audit unavailable"),
        ):
            result = run_message_cleanup_delete(
                ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
                timeout_s=60, now=self.NOW,
            )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "audit_failed")
        self.assertEqual(result["audit_failed"], 1)
        self.assertEqual(actions.delete_calls, [])

    def test_filter_lost_after_delete_stops_batch(self):
        """删除后重读发现已读筛选丢失时停止整批，不继续下一条。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered"),
                _list(items, active=False, source="unfiltered"),  # 筛选丢失
            ],
            applied=_list(items, active=True, source="read"),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_lost")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(len(actions.delete_calls), 1)

    def test_output_is_sanitized(self):
        """正常工作流结果不含联系人、公司、职位、预览或本机路径。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered"),
                _list([], active=True, source="read"),
            ],
            applied=_list(items, active=True, source="read"),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )
        serialized = json.dumps(result, ensure_ascii=False)
        for forbidden in ("Synthetic Contact", "Synthetic Company", "Synthetic Job",
                          "Synthetic preview", "data/", "data\\"):
            self.assertNotIn(forbidden, serialized)

    def test_evidence_written_to_ignored_dir_with_relative_ref(self):
        """带证据的删除把 before/menu/confirm/after 写入证据目录并给出相对引用。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered"),
                _list([], active=True, source="read"),
            ],
            applied=_list(items, active=True, source="read"),
            delete_results=[_result_with_evidence(expired)],
        )
        ctx = self._ctx()

        with tempfile.TemporaryDirectory() as directory:
            result = run_message_cleanup_delete(
                ctx, actions, cleanup_days=7, operation_id="op-cleanup-abcd1234",
                timeout_s=60, evidence_root=directory, now=self.NOW,
            )
            evidence_ref = result["evidence_ref"]
            self.assertIsNotNone(evidence_ref)
            target_dir = Path(directory) / evidence_ref
            self.assertTrue((target_dir / "before-ui.xml").is_file())
            self.assertTrue((target_dir / "after-screen.png").is_file())
            self.assertTrue((Path(directory) / evidence_ref.split("/")[0]
                             / "manifest.json").is_file())

        self.assertEqual(result["deleted"], 1)
        # 相对引用不含绝对路径前缀。
        self.assertNotIn(directory, json.dumps(result, ensure_ascii=False))

    def _read_events(self, operation_id="op-cleanup-delete"):
        """读取本次运行写入临时监控目录的事件。"""

        return monitor.read_events(self.monitor_dir / f"{operation_id}.jsonl")

    def test_candidate_events_are_ordered_and_sanitized(self):
        """候选级事件候选→预留→删除开始→删除结果有序，且不含身份/正文/路径。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered"),
                _list([], active=True, source="read"),
            ],
            applied=_list(items, active=True, source="read"),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        events = self._read_events()
        names = [event["event"] for event in events]
        for required in ("open_messages", "filter_apply", "scan.screen",
                         "candidate", "reserve", "delete.start", "delete.result",
                         "restore_filter", "run.end"):
            self.assertIn(required, names)

        target = _target_hash(("stable_id", "c-old"))
        ordered = [
            event for event in events
            if event.get("action") == target
            and event["event"] in {"candidate", "reserve", "delete.start", "delete.result"}
        ]
        self.assertEqual(
            [event["event"] for event in ordered],
            ["candidate", "reserve", "delete.start", "delete.result"],
        )
        self.assertEqual(ordered[0]["status"], "expired")
        self.assertEqual(ordered[3]["status"], "deleted")

        raw = (self.monitor_dir / "op-cleanup-delete.jsonl").read_text(encoding="utf-8")
        for forbidden in ("Synthetic Contact", "Synthetic Company", "Synthetic Job",
                          "Synthetic preview", str(self.monitor_dir)):
            self.assertNotIn(forbidden, raw)

    def test_unknown_stop_still_emits_delete_result(self):
        """删除返回 unknown 时停止整批，但已派发的 delete.result 仍被记录。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered")],
            applied=_list(items, active=True, source="read"),
            delete_results=[_status_result("unknown", "target_still_present")],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["unknown"], 1)
        results = [
            event for event in self._read_events()
            if event["event"] == "delete.result"
        ]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "unknown")
        self.assertEqual(results[0]["action"], _target_hash(("stable_id", "c-old")))

    def test_stop_sentinel_between_deletes_skips_second(self):
        """哨兵在两条删除之间命中时不再派发第二条，已删除的保留计数。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]

        def stop_after_first(ref):
            """第一条删除完成后写入停止哨兵，模拟外部停止请求。"""

            monitor.request_stop("op-cleanup-delete", root=self.monitor_dir)

        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered"),
                _list(items, active=True, source="read"),
            ],
            applied=_list(items, active=True, source="read"),
            on_delete=stop_after_first,
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["reason"], "stop_requested")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual([ref.stable_id for ref in actions.delete_calls], ["c-1"])
        events = self._read_events()
        self.assertTrue(any(event["event"] == "guard.stop" for event in events))
        starts = [event for event in events if event["event"] == "delete.start"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["action"], _target_hash(("stable_id", "c-1")))
        self.assertNotEqual(starts[0]["action"], _target_hash(("stable_id", "c-2")))

    def test_event_write_failure_does_not_change_deletion(self):
        """事件写入抛错时清理结果与删除计数不受影响。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered"),
                _list([], active=True, source="read"),
            ],
            applied=_list(items, active=True, source="read"),
        )
        ctx = self._ctx()

        with patch.object(monitor.Journal, "emit", side_effect=RuntimeError("boom")):
            result = run_message_cleanup_delete(
                ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
                timeout_s=60, now=self.NOW,
            )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(len(actions.delete_calls), 1)


class TestMessageCleanupDeleteCommand(unittest.TestCase):
    """正式删除 CLI 的参数互斥、退出码与路由。"""

    def _args(self, **overrides):
        """构造含 --delete 的清理参数命名空间。"""

        values = {
            "workflow_id": "cleanup",
            "serial": "synthetic",
            "action": None,
            "db": None,
            "max_conversations": None,
            "manual": False,
            "authorize_replies": False,
            "authorize_resume": False,
            "authorize_wechat": False,
            "authorize_phone": False,
            "evidence_dir": None,
            "format": "json",
            "expect_conversation": None,
            "max_seconds": 60,
            "dry_run": False,
            "delete": True,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_dry_run_and_delete_conflict_exits_two(self):
        """同时给出 --dry-run 与 --delete 时在设备前返回参数错误退出码 2。"""

        with patch("cli.commands.cleanup.AndroidAdbDevice") as device_factory:
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                result = workflow_command(self._args(dry_run=True, delete=True))

        self.assertEqual(result, 2)
        self.assertEqual(json.loads(stdout.getvalue())["reason"], "dry_run_delete_conflict")
        device_factory.assert_not_called()

    def test_delete_runs_delete_workflow_and_maps_exit(self):
        """--delete 走进正式删除工作流；completed 映射退出码 0。"""

        payload = {
            "workflow": "message_cleanup", "operation_id": "message-cleanup-x",
            "status": "completed", "reason": None, "dry_run": False,
            "cleanup_days": 7, "deleted": 1, "evidence_ref": None,
        }
        with patch("cli.commands.cleanup._run_delete", return_value=payload) as runner:
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                result = workflow_command(self._args(settings=Settings()))

        self.assertEqual(result, 0)
        runner.assert_called_once()
        self.assertEqual(json.loads(stdout.getvalue())["deleted"], 1)

    def test_delete_stopped_maps_exit_one(self):
        """删除批次非 completed（如 stopped/unknown）映射退出码 1。"""

        payload = {"workflow": "message_cleanup", "status": "stopped",
                   "reason": "target_still_present", "dry_run": False, "deleted": 0}
        with patch("cli.commands.cleanup._run_delete", return_value=payload):
            with patch("sys.stdout", new_callable=StringIO):
                result = workflow_command(self._args(settings=Settings()))

        self.assertEqual(result, 1)

    def test_delete_unsupported_for_other_workflows(self):
        """--delete 只属于 cleanup，其他工作流不得静默接受。"""

        with patch("cli.main.load_settings") as load_settings:
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                result = main([
                    "workflow", "new-jobs", "--serial", "synthetic", "--delete",
                ])

        self.assertEqual(result, 2)
        self.assertEqual(json.loads(stdout.getvalue())["reason"], "delete_unsupported")
        load_settings.assert_not_called()


if __name__ == "__main__":
    unittest.main()
