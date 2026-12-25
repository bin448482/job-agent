"""工作流命令单元测试。"""

import argparse
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from actions.boss.messages import (
    ConversationKind,
    ConversationRef,
    ConversationSummary,
    conversation_identity,
)
from cli.commands.workflow import _format_result, workflow_command
from cli.main import _capture_authorization_sources, _make_parser, _resolve_authorization_defaults, main
from config.settings import Settings
from database.models import OperationRecord, WorkflowDecision
from database.queries import (
    get_inbox_item,
    insert_decision,
    insert_model,
    insert_operation,
    open_db,
    transaction,
)
from workflows import records
from workflows.boss.message_cleanup import (
    SHANGHAI,
    ConversationTime,
    classify_cleanup_candidate,
    cleanup_cutoff,
    cleanup_identity,
    is_cleanup_eligible,
    parse_conversation_time,
    run_message_cleanup,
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
        """分派保留操作 ID、单行 JSON、业务退出码和设备锁失败返回。"""

        from workflows.records import RecordError

        def invoke(args):
            """用单行合成结果模拟实际命令，验证分派的输入和输出。"""

            print(json.dumps({"operation_id": args.operation_id, "status": "completed"}))
            return 7

        for case in ("new", "existing", "busy", "lock_error"):
            with self.subTest(case=case):
                args = argparse.Namespace(
                    workflow_id="new-jobs", serial=" synthetic ", db=None,
                    operation_id="op-existing" if case == "existing" else None,
                )
                hold = MagicMock()
                mock_new_jobs.reset_mock()
                mock_new_jobs.side_effect = invoke
                with (
                    patch("cli.commands.workflow._new_operation_id", return_value="op-generated") as generate,
                    patch("workflows.records.acquire_device_hold", return_value=None if case == "busy" else hold,
                          side_effect=RecordError("device_lock_unavailable") if case == "lock_error" else None) as acquire,
                    patch("sys.stdout", new_callable=StringIO) as stdout,
                    patch("sys.stderr", new_callable=StringIO) as stderr,
                ):
                    result = workflow_command(args)

                expected_id = "op-existing" if case == "existing" else "op-generated"
                self.assertEqual(args.operation_id, expected_id)
                self.assertEqual(len(stdout.getvalue().splitlines()), 1)
                payload = json.loads(stdout.getvalue())
                self.assertEqual(payload["operation_id"], expected_id)
                self.assertEqual(stderr.getvalue(), "")
                acquire.assert_called_once_with("synthetic")
                if case == "existing":
                    generate.assert_not_called()
                else:
                    generate.assert_called_once_with("new_jobs")
                if case in {"busy", "lock_error"}:
                    self.assertEqual(result, 1)
                    self.assertEqual(payload["status"], "blocked")
                    self.assertEqual(payload["reason"], "device_busy" if case == "busy" else "device_lock_unavailable")
                    self.assertEqual(payload["counts"], {})
                    mock_new_jobs.assert_not_called()
                    hold.release.assert_not_called()
                else:
                    self.assertEqual(result, 7)
                    self.assertEqual(payload["status"], "completed")
                    mock_new_jobs.assert_called_once_with(args)
                    hold.release.assert_called_once_with()


class TestUnreadDatabaseOverride(unittest.TestCase):
    """未读 CLI 数据库路径覆盖及设备创建边界测试。"""

    def test_probe_failure_stops_both_unread_commands_before_resources(self):
        """两个入口强制启用探针；失败仅输出 JSON，数据库、设备和状态图均不启动。"""
        from cli.commands.unread_messages import unread_messages_command
        from cli.commands.unread_reply import unread_reply_command

        for module, handler in (
            ("unread_messages", unread_messages_command),
            ("unread_reply", unread_reply_command),
        ):
            for error in ("llm_http_error", "llm_timeout", "llm_probe_invalid"):
                with self.subTest(module=module, error=error), \
                        patch("llm.preflight.check_llm_preflight", return_value=SimpleNamespace(
                            ok=False, blocking_codes=(error,),
                        )) as preflight, \
                        patch(f"cli.commands.{module}.open_db") as database, \
                        patch(f"cli.commands.{module}.AndroidAdbDevice") as device, \
                        patch("workflows.boss.unread_graph.run_unread_graph") as graph, \
                        patch("llm.preflight.load_profile") as profile, \
                        patch("sys.stdout", new_callable=StringIO) as output:
                    code = handler(argparse.Namespace(
                        settings=Settings(), serial="synthetic", conversation="synthetic-key",
                    ))
                    self.assertEqual(code, 2)
                    self.assertEqual(len(output.getvalue().strip().splitlines()), 1)
                    payload = json.loads(output.getvalue())
                    self.assertEqual(payload["reason"], "preflight_failed")
                    self.assertEqual(payload["preflight_errors"], [error])
                    preflight.assert_called_once()
                    self.assertIs(preflight.call_args.kwargs["probe"], True)
                    database.assert_not_called()
                    device.assert_not_called()
                    graph.assert_not_called()
                    profile.assert_not_called()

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


class TestUnreadActionAuthorizations(unittest.TestCase):
    """未读动作默认全部执行；每个 ``--no-*`` 只关闭对应动作并透传 False。

    打开未读会话本身已消耗未读状态，因此默认执行文本回复、发简历、换微信、换电话
    与拒绝后删除；``--no-*`` 保留给调试，关闭后走既有 ``*_not_authorized`` 路径。
    """

    ACTIONS = (
        ("--no-authorize-replies", "authorize_replies"),
        ("--no-authorize-resume", "authorize_resume"),
        ("--no-authorize-wechat", "authorize_wechat"),
        ("--no-authorize-phone", "authorize_phone"),
        ("--no-authorize-delete-rejected", "authorize_delete_rejected"),
    )
    AUTHORIZATION_ATTRIBUTES = tuple(attribute for _, attribute in ACTIONS)

    def test_parser_accepts_explicit_and_no_flags(self):
        """五个开关都能显式开启或关闭；缺省值与兼容写法都可用。"""

        parser = _make_parser()
        enabled = parser.parse_args([
            "workflow", "unread-messages", "--serial", "synthetic",
            "--authorize-replies", "--authorize-resume", "--authorize-wechat",
            "--authorize-phone", "--authorize-delete-rejected",
        ])
        for attribute in self.AUTHORIZATION_ATTRIBUTES:
            with self.subTest(attribute=attribute, state="enabled"):
                self.assertTrue(getattr(enabled, attribute))
        default = parser.parse_args([
            "workflow", "unread-messages", "--serial", "synthetic",
        ])
        # 前四项保留未设置，由 _resolve_authorization_defaults 按工作流补 True；
        # 删除被拒会话在解析期即为默认开启。
        for attribute in self.AUTHORIZATION_ATTRIBUTES[:-1]:
            with self.subTest(attribute=attribute, state="unset"):
                self.assertIsNone(getattr(default, attribute))
        self.assertTrue(default.authorize_delete_rejected)
        for flag, attribute in self.ACTIONS:
            disabled = parser.parse_args([
                "workflow", "unread-messages", "--serial", "synthetic", flag,
            ])
            with self.subTest(attribute=attribute, state="disabled"):
                self.assertFalse(getattr(disabled, attribute))

    def _invoke(self, extra, *, max_seconds="60"):
        """按显式参数调用未读 CLI，返回退出码与批次调用替身。"""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected_db = root / "acceptance.sqlite3"
            default_db = root / "default.sqlite3"
            connection = open_db(selected_db)
            connection.close()
            with patch(
                "cli.main.load_settings", return_value=Settings(db_path=str(default_db)),
            ), patch(
                "llm.preflight.check_llm_preflight",
                return_value=SimpleNamespace(ok=True, blocking_codes=[]),
            ), patch(
                "llm.preflight.load_profile",
                return_value=SimpleNamespace(valid=True, profile=object(), error_code=None),
            ), patch("cli.commands.unread_messages.AndroidAdbDevice"), \
                    patch("cli.commands.unread_messages.TraceContext.create", return_value=object()), \
                    patch("cli.commands.unread_messages.BossActions"), \
                    patch("cli.commands.unread_messages.RunContext"), \
                    patch(
                        "workflows.boss.unread_messages.run_unread_message_batch",
                        return_value={"status": "completed"},
                    ) as run_batch, \
                    patch("sys.stdout", new_callable=StringIO):
                result = main([
                    "workflow", "unread-messages", "--serial", "synthetic",
                    "--max-seconds", max_seconds, "--db", str(selected_db), *extra,
                ])
            return result, run_batch

    def test_default_invocation_authorizes_all_actions(self):
        """不带任何授权参数时，五个动作全部按默认开启透传给批次入口。"""

        result, run_batch = self._invoke([])

        self.assertEqual(result, 0)
        kwargs = run_batch.call_args.kwargs
        for attribute in self.AUTHORIZATION_ATTRIBUTES:
            with self.subTest(attribute=attribute):
                self.assertTrue(kwargs[attribute])

    def test_no_flag_disables_only_matching_action(self):
        """每个 --no-* 只把对应动作置为 False，其余动作保持默认开启。"""

        for flag, attribute in self.ACTIONS:
            with self.subTest(flag=flag):
                result, run_batch = self._invoke([flag])

                self.assertEqual(result, 0)
                kwargs = run_batch.call_args.kwargs
                self.assertFalse(kwargs[attribute])
                for other in self.AUTHORIZATION_ATTRIBUTES:
                    if other != attribute:
                        self.assertTrue(kwargs[other])

    def test_zero_max_seconds_means_unlimited_and_negative_is_rejected(self):
        """未读 CLI 的 --max-seconds 0 表示无总时效，负数仍是参数错误。"""

        result, run_batch = self._invoke([], max_seconds="0")
        self.assertEqual(result, 0)
        self.assertIsNone(run_batch.call_args.kwargs["max_seconds"])

        result, run_batch = self._invoke([], max_seconds="-1")
        self.assertEqual(result, 2)
        run_batch.assert_not_called()


class TestMessageCleanupWorkflow(unittest.TestCase):
    """消息清理时间、身份和候选的离线合同测试。"""

    NOW = datetime(2026, 12, 8, 12, 34, 56, tzinfo=SHANGHAI)
    CUTOFF = datetime(2026, 12, 1, 12, 34, 56, tzinfo=SHANGHAI)

    def _summary(
        self,
        message_id=None,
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
                message_id=message_id,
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

    def test_identity_uses_company_contact_or_contact_preview_hash(self):
        """定位与清理共用公司+联系人；无公司时依次用联系人+职位、联系人+预览哈希。"""

        fallback = self._summary(
            contact="  Synthetic   Contact ",
            company=" Synthetic Company ",
            job=None,
        )
        self.assertEqual(
            cleanup_identity(fallback),
            ("fields", "Synthetic Company", "Synthetic Contact"),
        )
        digest = sha256(b"Synthetic preview").hexdigest()
        without_company = self._summary(company=None, message_id=digest)
        self.assertEqual(
            cleanup_identity(without_company),
            ("job", "Synthetic Contact", "Synthetic Job"),
        )
        without_job = self._summary(company=None, job=None, message_id=digest)
        self.assertEqual(cleanup_identity(without_job), ("message", "Synthetic Contact", digest))

        missing_cases = (
            {"contact": None},
            {"contact": "   "},
            {"company": None, "job": None},
            {"company": "   ", "job": None},
        )
        for overrides in missing_cases:
            with self.subTest(missing=overrides):
                summary = self._summary(**overrides)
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
            ("identity_incomplete", self._summary(contact=None), False,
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

    def test_dry_run_down_scan_uses_small_step_while_top_seek_keeps_default(self):
        """dry-run 顶部归位保持默认手势，向下连续性扫描使用小步比例。"""

        recent = self._summary(timestamp="2026/11/30", unread=False)
        actions = _FakeCleanupActions(
            reads=[_list([recent], active=False, source="unfiltered", top=False, bottom=False)],
            scrolls=[
                _list([recent], active=False, source="unfiltered", top=True, bottom=False),
                _list([recent], active=False, source="unfiltered", top=True, bottom=True, overlap=True),
            ],
        )

        result = run_message_cleanup(
            actions, deletion_days=7, dry_run=True,
            operation_id="op-cleanup-dry", timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["scan_complete"])
        self.assertEqual(result["scan_reason"], "complete")
        self.assertEqual(actions.scroll_calls, ["up", "down"])
        self.assertEqual(actions.swipe_fractions, [None, 0.25])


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
                 restore_ok=True, restore_page=None, restore_error=None,
                 delete_results=None,
                 original_active=False, clock=None, on_delete=None,
                 on_scroll=None, scroll_error=None):
        """保存显式读取/滚动队列、筛选清除结果页与删除结果队列。"""

        self._reads = list(reads)
        self._scrolls = list(scrolls or [])
        self._applied = applied
        self._filter_ok = filter_ok
        self._restore_ok = restore_ok
        self._restore_page = restore_page
        self._restore_error = restore_error
        self._delete_results = list(delete_results or [])
        self._deleted_keys = set()
        self._clock = clock
        self._on_delete = on_delete
        self._on_scroll = on_scroll
        self._scroll_error = scroll_error
        self.original_active = original_active
        self.delete_calls = []
        self.delete_before = []
        self.filter_calls = []
        self.restore_calls = []
        self.scroll_calls = []
        self.swipe_counts = []
        self.swipe_fractions = []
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

    def scroll_conversations(self, direction, *, timeout_s, before=None, swipe_count=1,
                             swipe_fraction=None):
        """按滚动队列返回新视口；队列耗尽后重复最后一页并剔除已删除会话。"""

        self.scroll_calls.append(direction)
        self.swipe_counts.append(swipe_count)
        self.swipe_fractions.append(swipe_fraction)
        self.call_order.append(f"scroll_{direction}")
        if self._on_scroll is not None:
            self._on_scroll(direction)
        if self._scroll_error is not None:
            raise self._scroll_error
        if not self._scrolls:
            raise AssertionError(f"unexpected scroll_conversations({direction})")
        page = self._scrolls.pop(0) if len(self._scrolls) > 1 else self._scrolls[0]
        return _without_deleted(page, self._deleted_keys)

    def restore_conversation_filter(self, *, original_active, timeout_s):
        """模拟清除已有筛选；restore_ok=False 时仍返回已激活筛选列表。"""

        self.restore_calls.append(original_active)
        self.call_order.append("restore_conversation_filter")
        if self._restore_error is not None:
            raise self._restore_error
        if not self._restore_ok:
            return _list([], active=True, source="read")
        if self._restore_page is not None:
            return self._restore_page
        return _list([], active=False, source="unfiltered")

    def delete_conversation(self, ref, *, timeout_s, before=None):
        """返回队列中的删除结果并记录传入的当前视口；仅 deleted 才从后续读中剔除目标。"""

        self.delete_calls.append(ref)
        self.delete_before.append(before)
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

    return conversation_identity(ref)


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

    from actions.boss.types import ListPage, PageKind, PageState

    return ListPage(
        items=tuple(items),
        changed=changed,
        top_reached=True if top else None,
        bottom_reached=True if bottom else None,
        filter_active=active,
        filter_source=source,
        overlap_refs=("synthetic-anchor",) if overlap else (),
        page=PageState(
            kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin",
            activity=".MainActivity",
        ),
        ui_xml="<hierarchy/>",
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


def _deleted_result_with_after(ref, after_xml: str):
    """构造带删除后紧邻视口证据的成功删除结果，用于验证复用 after 不再重读。"""

    from actions.boss.types import (
        DeleteConversationResult,
        PageKind,
        PageState,
        RecoveryEvidence,
    )

    page = PageState(
        kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin", activity=".MainActivity",
    )
    after = RecoveryEvidence(
        page=page, ui_xml=after_xml, screenshot=None, candidates=(),
    )
    return DeleteConversationResult(
        status="deleted", reason=None, target_key="0123456789abcdef",
        page_before=page, page_after=page, before=after, menu=after,
        confirmation=after, after=after, confirm_clicks=1,
        effect_may_have_occurred=False,
    )


def _conversation_list_xml(*ids: str) -> str:
    """构造一份可解析的合成会话列表 XML：超期 HR 行、已未筛选、带顶部与底部标记。"""

    rows = "".join(
        '<node class="android.view.ViewGroup" resource-id="conversation_row" '
        f'clickable="true" bounds="[0,{370 + index * 200}][1080,{555 + index * 200}]" '
        '>'
        f'<node resource-id="tv_name" text="{contact}" bounds="[228,394][500,453]"/>'
        '<node resource-id="company" text="Synthetic Company"/>'
        '<node resource-id="job" text="Synthetic Job"/>'
        '<node resource-id="tv_msg" text="Synthetic preview"/>'
        '<node resource-id="tv_time_v2" text="2026/11/01"/></node>'
        for index, contact in enumerate(ids)
    )
    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node text="顶部"/>'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,370][1080,2218]">' + rows + '</node>'
        '<node resource-id="tv_foot" text="以上是30天内的联系人"/>'
        '</hierarchy>'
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


def _old_summary(contact, *, unread=False, timestamp="2026/11/01",
                 kind=ConversationKind.HR):
    """构造一个合成会话（默认 HR、超期）。"""

    return ConversationSummary(
        ref=ConversationRef(
            contact=contact,
            company="Synthetic Company", job="Synthetic Job",
        ),
        preview="Synthetic preview must stay private",
        timestamp_text=timestamp,
        timestamp=timestamp,
        unread=unread,
        kind=kind,
        bounds=(0, 0, 100, 100),
    )


class TestMessageCleanupDeleteWorkflow(unittest.TestCase):
    """有删除副作用的清理批次：清筛选、归位最旧端、单遍删除、先审计后删除与停止。"""

    NOW = datetime(2026, 12, 8, 12, 0, tzinfo=SHANGHAI)


    def _ctx(self, operation_id="op-cleanup-delete"):
        """建立内存业务库与 operation 记录，返回 RunContext。"""

        from database.models import OperationRecord
        from database.queries import transaction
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

    def test_deletes_expired_regardless_of_unread_after_seeking_oldest(self):
        """无筛选时零过滤点击：批量上滑归位最旧端，未读超期 HR 照删，单遍向新删除。"""

        old_unread = _old_summary("c-old-unread", unread=True)
        old_read = _old_summary("c-old-read", unread=False)
        mid = _old_summary("c-mid", unread=None)
        recent = _old_summary("c-recent", timestamp="2026/12/08")
        recent2 = _old_summary("c-recent-2", timestamp="2026/12/08")
        oldest_items = [old_unread, old_read, recent]
        actions = _FakeCleanupActions(
            reads=[
                _list([recent], active=False, source="unfiltered", top=False, bottom=False),
                _list(oldest_items, active=False, source="unfiltered", top=False, bottom=True),
                _list([old_read, recent], active=False, source="unfiltered", top=False, bottom=True),
                _list([recent2], active=False, source="unfiltered", top=True, bottom=False),
            ],
            scrolls=[
                _list([recent], active=False, source="unfiltered", top=False, bottom=False),
                _list(oldest_items, active=False, source="unfiltered", top=False, bottom=True),
                _list([mid, recent2], active=False, source="unfiltered", top=True, bottom=False, overlap=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["scan_complete"])
        self.assertEqual(result["scan_reason"], "complete")
        self.assertEqual(result["deleted"], 3)
        self.assertEqual(result["eligible_conversations"], 3)
        self.assertEqual(result["pending_unread"], 0)
        self.assertEqual(result["unread_unknown"], 0)
        self.assertEqual(result["skipped_recent"], 2)
        self.assertFalse(result["filter_applied"])
        self.assertEqual(actions.filter_calls, [])
        self.assertEqual(actions.restore_calls, [])
        self.assertNotIn("set_conversation_filter", actions.call_order)
        self.assertNotIn("restore_conversation_filter", actions.call_order)
        self.assertEqual(actions.scroll_calls, ["down", "down", "up"])
        self.assertEqual(actions.swipe_counts, [4, 4, 1])
        self.assertEqual(actions.swipe_fractions, [None, None, 0.25])
        self.assertEqual(
            [ref.contact for ref in actions.delete_calls],
            ["c-old-unread", "c-old-read", "c-mid"],
        )
        rows = self._cleanup_rows(ctx)
        self.assertEqual([row["action_result"] for row in rows], ["performed"] * 3)
        self.assertEqual([row["action_taken"] for row in rows], [1, 1, 1])
        self.assertFalse(result["filter_restore_failed"])

    def test_deletion_shift_continues_same_viewport(self):
        """删除一条后列表位移：重读当前视口并删除下一条，不重扫全列表。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 2)
        self.assertEqual([ref.contact for ref in actions.delete_calls], ["c-1", "c-2"])
        self.assertEqual(actions.scroll_calls, [])
        self.assertEqual(actions.swipe_counts, [])
        rows = self._cleanup_rows(ctx)
        self.assertEqual([row["action_result"] for row in rows], ["performed", "performed"])

    def test_continues_next_screen_after_scroll(self):
        """本屏没有候选才向较新方向滚一屏，在新屏定位并删除超期会话。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        expired = _old_summary("c-old")
        first_screen = _list(
            [recent], active=False, source="unfiltered", top=False, bottom=True,
        )
        second_screen = _list(
            [expired], active=False, source="unfiltered", top=True, bottom=False,
            overlap=True,
        )
        actions = _FakeCleanupActions(
            reads=[
                first_screen,
                _list([], active=False, source="unfiltered", top=True, bottom=False),
            ],
            scrolls=[second_screen],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(actions.scroll_calls, ["up"])
        self.assertEqual(actions.swipe_counts, [1])
        self.assertEqual(actions.swipe_fractions, [0.25])
        self.assertEqual(actions.delete_calls[0].contact, "c-old")

    def test_no_candidate_reaches_newest_top_and_completes(self):
        """全部视口都没有候选时逐屏滚到显式顶部标记并报告 completed、deleted=0。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        first_screen = _list(
            [recent], active=False, source="unfiltered", top=False, bottom=True,
        )
        last_screen = _list(
            [recent], active=False, source="unfiltered", top=True, bottom=False,
            overlap=True,
        )
        actions = _FakeCleanupActions(
            reads=[first_screen],
            scrolls=[last_screen],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["scan_reason"], "complete")
        self.assertEqual(actions.scroll_calls, ["up"])
        self.assertEqual(actions.swipe_fractions, [0.25])

    def test_up_no_progress_without_top_marker_reports_top_not_verified(self):
        """向较新方向（up）滚不动又无显式顶部标记时报 top_not_verified，已删计数保留。"""

        expired = _old_summary("c-old")
        screen = _list(
            [expired], active=False, source="unfiltered", top=False, bottom=True,
        )
        actions = _FakeCleanupActions(
            reads=[screen, screen],
            scrolls=[
                _list([], active=False, source="unfiltered", top=False, bottom=False, changed=False),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertNotIn("down", actions.scroll_calls)
        self.assertEqual(actions.scroll_calls, ["up"])
        self.assertEqual(actions.swipe_fractions, [0.25])
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reason"], "top_not_verified")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(len(self._cleanup_rows(ctx)), 1)

    def test_active_existing_filter_is_cleared_once_and_read_filter_never_applied(self):
        """运行前已有筛选时只清除一次并核验未筛选，READ 筛选调用次数为 0。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[
                _list([recent], active=True, source="existing_filter", top=False, bottom=False),
                _list([], active=False, source="unfiltered", top=True, bottom=True),
            ],
            scrolls=[
                _list([expired], active=False, source="unfiltered", top=True, bottom=True),
            ],
            restore_page=_list(
                [recent], active=False, source="unfiltered", top=False, bottom=False,
            ),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(actions.restore_calls, [False])
        self.assertEqual(actions.filter_calls, [])
        self.assertFalse(result["filter_applied"])
        self.assertEqual([ref.contact for ref in actions.delete_calls], ["c-old"])
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(actions.scroll_calls, ["down"])
        self.assertEqual(actions.swipe_counts, [4])

    def test_single_screen_with_top_and_bottom_markers_completes_without_seek(self):
        """单屏同时带顶部与底部标记时零归位滚动即可声明完整扫描（当前可见范围）。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        actions = _FakeCleanupActions(
            reads=[_list([recent], active=False, source="unfiltered", top=True, bottom=True)],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(actions.scroll_calls, [])
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["scan_complete"])
        self.assertEqual(result["scan_reason"], "complete")

    def test_filter_reactivated_on_down_scroll_stops_batch(self):
        """向较新滚动后筛选被重新激活时立即停止，不删除也不宣称完整扫描。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        actions = _FakeCleanupActions(
            reads=[
                _list([recent], active=False, source="unfiltered", top=False, bottom=True),
            ],
            scrolls=[
                _list([recent], active=True, source="existing_filter", top=False, bottom=False, overlap=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_active")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(actions.delete_calls, [])

    def test_unverified_oldest_boundary_when_seek_makes_no_progress(self):
        """批量上滑后视口不变又无底部标记时零删除，报 oldest_boundary_unverified。"""

        actions = _FakeCleanupActions(
            reads=[_list([], active=False, source="unfiltered", top=False, bottom=False)],
            scrolls=[
                _list([], active=False, source="unfiltered", top=False, bottom=False, changed=False),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["reason"], "oldest_boundary_unverified")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(actions.scroll_calls, ["down"])
        self.assertEqual(actions.swipe_counts, [4])
        self.assertEqual(self._cleanup_rows(ctx), [])

    def test_unknown_initial_filter_stops_without_any_filter_click(self):
        """运行前筛选状态未知时停止，过滤控件零点击、零预留删除。"""

        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[_list([expired], active=None, source="filter_state_unknown")],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_unknown")
        self.assertFalse(result["filter_applied"])
        self.assertEqual(actions.filter_calls, [])
        self.assertEqual(actions.restore_calls, [])
        self.assertEqual(actions.scroll_calls, [])
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(self._cleanup_rows(ctx), [])

    def test_filter_clear_unconfirmed_stops_without_delete(self):
        """清除筛选后仍无法核验未筛选时停止，零删除。"""

        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[_list([expired], active=True, source="existing_filter")],
            restore_ok=False,
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_clear_failed")
        self.assertTrue(result["filter_restore_failed"])
        self.assertEqual(actions.restore_calls, [False])
        self.assertEqual(actions.filter_calls, [])
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(self._cleanup_rows(ctx), [])

    def test_filter_clear_exception_stops_without_delete(self):
        """清除筛选动作本身失败时停止整批，不删除也不继续滚动。"""

        from actions.boss.types import BossActionError

        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[_list([expired], active=True, source="existing_filter")],
            restore_error=BossActionError(
                reason="filter_restore_unconfirmed", page=None,
                trace_id="synthetic-trace", operation_id="op-synthetic",
            ),
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_restore_unconfirmed")
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(actions.scroll_calls, [])
        self.assertEqual(self._cleanup_rows(ctx), [])

    def test_seek_budget_exhaustion_stops_without_deleting(self):
        """归位阶段预算耗尽（B3 timeout）时零删除并报告 budget_exhausted。"""

        from actions.boss.types import BossActionError

        clock = {"t": 0.0}

        def advance_past_deadline(direction):
            """模拟归位滚动耗尽总预算后才返回 timeout。"""

            clock["t"] = 100.0

        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[_list([expired], active=False, source="unfiltered", top=False, bottom=False)],
            scrolls=[_list([expired], active=False, source="unfiltered", top=False, bottom=False)],
            on_scroll=advance_past_deadline,
            scroll_error=BossActionError(
                reason="timeout", page=None,
                trace_id="synthetic-trace", operation_id="op-synthetic",
            ),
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

        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["reason"], "budget_exhausted")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(actions.swipe_counts, [4])
        self.assertEqual(self._cleanup_rows(ctx), [])

    def test_not_performed_stops_batch_after_recording(self):
        """删除返回 not_performed 时记录并停止整批，不删除下一条。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered", top=True, bottom=True)],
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
            reads=[_list(items, active=False, source="unfiltered", top=True, bottom=True)],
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
            reads=[_list(items, active=False, source="unfiltered", top=True, bottom=True)],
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

    def test_filter_unknown_after_delete_stops_and_preserves_deleted(self):
        """删除后重读发现筛选状态未知时停止整批，已删计数保留、不再派发下一条。"""

        first = _old_summary("c-1")
        second = _old_summary("c-2")
        items = [first, second]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
                _list(items, active=None, source="filter_state_unknown", top=True, bottom=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "filter_unknown")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(len(actions.delete_calls), 1)
        self.assertEqual(len(self._cleanup_rows(ctx)), 1)

    def test_viewport_gap_on_down_scroll_stops_without_deleting_next_screen(self):
        """向较新滚动后相邻视口无重叠时停止，不跳屏删除下一屏候选。"""

        recent = _old_summary("c-recent", timestamp="2026/12/08")
        expired = _old_summary("c-old")
        actions = _FakeCleanupActions(
            reads=[
                _list([recent], active=False, source="unfiltered", top=False, bottom=True),
            ],
            scrolls=[
                _list([expired], active=False, source="unfiltered", top=False, bottom=False, overlap=False),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["reason"], "viewport_gap")
        self.assertFalse(result["scan_complete"])
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(actions.delete_calls, [])
        self.assertEqual(actions.swipe_fractions, [0.25])

    def test_audit_failure_before_delete_stops_without_authority(self):
        """审计预留失败时不派发删除并停止整批。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered", top=True, bottom=True)],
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

    def test_ineligible_rows_are_kept_and_only_eligible_unread_expired_deleted(self):
        """近期/未知时间/系统/身份不完整/歧义仍不删；仅超期未读 HR 被删。"""

        expired_unread = _old_summary("c-old-unread", unread=True)
        recent = _old_summary("c-recent", timestamp="2026/12/08")
        unknown_time = _old_summary("c-unknown-time", timestamp="10:20")
        system = _old_summary("c-system", kind=ConversationKind.SYSTEM)
        incomplete = ConversationSummary(
            ref=ConversationRef(contact="Synthetic Contact"),
            timestamp_text="2026/11/01", timestamp="2026/11/01",
            unread=False, kind=ConversationKind.HR,
        )
        duplicate_a = _old_summary("c-dup")
        duplicate_b = _old_summary("c-dup")
        items = [expired_unread, recent, unknown_time, system, incomplete, duplicate_a, duplicate_b]
        screen = _list(items, active=False, source="unfiltered", top=True, bottom=True)
        actions = _FakeCleanupActions(reads=[screen, screen])
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual([ref.contact for ref in actions.delete_calls], ["c-old-unread"])
        self.assertEqual(result["pending_unread"], 0)
        self.assertEqual(result["unread_unknown"], 0)
        self.assertEqual(result["skipped_recent"], 1)
        self.assertEqual(result["skipped_timestamp_unknown"], 1)
        self.assertEqual(result["skipped_unsupported_kind"], 1)
        self.assertEqual(result["skipped_identity_incomplete"], 1)
        self.assertEqual(result["skipped_identity_ambiguous"], 1)
        self.assertEqual(result["eligible_conversations"], 1)

    def test_output_is_sanitized(self):
        """正常工作流结果不含联系人、公司、职位、预览或本机路径。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
                _list([], active=False, source="unfiltered", top=True, bottom=True),
            ],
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
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
                _list([], active=False, source="unfiltered", top=True, bottom=True),
            ],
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


    def test_candidate_deletion_persists_audit(self):
        """超期候选只删除一次并落库审计，保持未筛选且不恢复筛选。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[
                _list(items, active=False, source="unfiltered", top=False, bottom=False),
                _list([], active=False, source="unfiltered", top=True, bottom=True),
            ],
            scrolls=[
                _list(items, active=False, source="unfiltered", top=True, bottom=True),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual([ref.contact for ref in actions.delete_calls], ["c-old"])
        self.assertEqual(actions.filter_calls, [])
        self.assertEqual(actions.restore_calls, [])
        rows = self._cleanup_rows(ctx)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_result"], "performed")
        self.assertTrue(rows[0]["action_taken"])


    def test_unknown_stop_persists_delete_audit(self):
        """删除返回 unknown 时停止整批，保留未决审计且不重放。"""

        expired = _old_summary("c-old")
        items = [expired]
        actions = _FakeCleanupActions(
            reads=[_list(items, active=False, source="unfiltered", top=True, bottom=True)],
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
        self.assertEqual(result["reason"], "target_still_present")
        self.assertEqual([ref.contact for ref in actions.delete_calls], ["c-old"])
        rows = self._cleanup_rows(ctx)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action_result"], "unknown")
        self.assertTrue(rows[0]["action_taken"])


    def test_delete_reuses_after_snapshot_and_continues_without_rereading(self):
        """删除成功后用动作返回的 after 证据重建视口，不再重读列表并继续下一条。"""

        first = _old_summary("c-old-a")
        second = _old_summary("c-old-b")
        actions = _FakeCleanupActions(
            reads=[
                _list(
                    [first, second], active=False, source="unfiltered",
                    top=True, bottom=True,
                ),
            ],
            delete_results=[
                _deleted_result_with_after(first, _conversation_list_xml("c-old-b")),
                _deleted_result_with_after(second, _conversation_list_xml()),
            ],
        )
        ctx = self._ctx()

        result = run_message_cleanup_delete(
            ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
            timeout_s=60, now=self.NOW,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(
            [ref.contact for ref in actions.delete_calls],
            ["c-old-a", "c-old-b"],
        )
        # 两次删除后的视口都来自 after 证据：整页读取只发生在批次开始那一次。
        self.assertEqual(actions.call_order.count("read_conversation_list"), 1)
        self.assertNotIn(
            "read_conversation_list",
            actions.call_order[actions.call_order.index("delete_conversation"):],
        )
        # 每条删除都传入刚消费的当前视口，并带有可复用 XML。
        self.assertEqual(len(actions.delete_before), 2)
        for view in actions.delete_before:
            self.assertIsNotNone(view)
            self.assertTrue(view.ui_xml)

    def test_delete_falls_back_to_read_when_after_evidence_unusable(self):
        """after 缺失或页面不是消息列表时仍回退 read_conversation_list，结果不变。"""

        from actions.boss.types import (
            DeleteConversationResult,
            PageKind,
            PageState,
            RecoveryEvidence,
        )

        expired = _old_summary("c-old")
        chat_page = PageState(
            kind=PageKind.CHAT, package="com.hpbr.bosszhipin", activity=".ChatRoomActivity",
        )
        wrong_page = DeleteConversationResult(
            status="deleted", reason=None, target_key="0123456789abcdef",
            page_before=chat_page, page_after=chat_page, before=None, menu=None,
            confirmation=None,
            after=RecoveryEvidence(
                page=chat_page, ui_xml=_conversation_list_xml(), screenshot=None,
                candidates=(),
            ),
            confirm_clicks=1, effect_may_have_occurred=False,
        )
        cases = (
            ("missing", _deleted_result(expired)),
            ("wrong_page", wrong_page),
        )
        for name, delete_result in cases:
            with self.subTest(name=name):
                actions = _FakeCleanupActions(
                    reads=[
                        _list([expired], active=False, source="unfiltered",
                              top=True, bottom=True),
                        _list([], active=False, source="unfiltered",
                              top=True, bottom=True),
                    ],
                    delete_results=[delete_result],
                )
                ctx = self._ctx()

                result = run_message_cleanup_delete(
                    ctx, actions, cleanup_days=7, operation_id="op-cleanup-delete",
                    timeout_s=60, now=self.NOW,
                )

                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["deleted"], 1)
                self.assertIn("read_conversation_list", actions.call_order)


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

    def test_finalize_records_decision_and_action_counts(self):
        """清理终态写回决定数与已执行动作数，不再保持 0/0。"""

        from cli.commands import cleanup as cleanup_command

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        with transaction(connection):
            insert_operation(connection, OperationRecord(
                operation_id="op-clean", platform="boss", workflow_id="message_cleanup",
                started_at="2026-12-11T10:00:00+08:00",
            ))
            for index, taken in enumerate((True, True, False)):
                insert_decision(connection, WorkflowDecision(
                    operation_id="op-clean",
                    workflow_id="message_cleanup",
                    decision_type="message_cleanup",
                    subject_type="conversation",
                    subject_key=f"subject-{index}",
                    action_taken=taken,
                    action_result="performed" if taken else "not_performed",
                ))

        cleanup_command._finalize(connection, "op-clean", {"status": "completed", "reason": None})

        row = connection.execute(
            "SELECT action_count, decisions_count, final_status FROM operation_records"
            " WHERE operation_id = 'op-clean'"
        ).fetchone()
        self.assertEqual((row[0], row[1], row[2]), (2, 3, "completed"))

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


class TestUnreadReplyCommand(unittest.TestCase):
    """单会话回复 CLI：解析、路由、--db 隔离、参数校验与退出码映射。"""

    CONVERSATION = "boss:contact:synthetic"

    def _invoke(self, *, status="sent", extra=(), conversation=None, graph_error=None,
                graph_result=None):
        """用隔离的临时业务库与合成边界运行正式 CLI 路由。"""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "business.sqlite3"
            connection = open_db(db_path)
            from database.models import HRConversation
            from database.queries import insert_model, transaction
            with transaction(connection):
                insert_model(connection, HRConversation(
                    conversation_key=self.CONVERSATION, platform="boss",
                    contact_name="合成联系人", company="合成公司",
                ))
            connection.close()
            settings = Settings(
                db_path=str(db_path), trace_log_dir=str(root / "logs"),
            )
            with patch("cli.main.load_settings", return_value=settings), patch(
                "llm.preflight.check_llm_preflight",
                return_value=SimpleNamespace(ok=True, blocking_codes=[]),
            ), patch(
                "llm.preflight.load_profile",
                return_value=SimpleNamespace(valid=True, profile=object(), error_code=None),
            ), patch("cli.commands.unread_reply.AndroidAdbDevice"), patch(
                "cli.commands.unread_reply.TraceContext.create", return_value=object(),
            ), patch("cli.commands.unread_reply.BossActions"), patch(
                "cli.commands.unread_reply.RunContext",
            ), patch(
                "workflows.boss.unread_graph.run_unread_graph",
                return_value={
                    "status": "completed", "stage": "finalized", "reason": None,
                    "response_mode": "draft", "intent": "interested",
                    "conversation_key": self.CONVERSATION,
                    "message_key": "synthetic-key", "phase_timings": {},
                    "counts": {"replies_sent": int(status == "sent"),
                               "resume_performed": 1, "wechat_performed": 1,
                               "phone_performed": 1},
                    **(graph_result or {}),
                },
                side_effect=graph_error,
            ) as runner, patch("sys.stdout", new_callable=StringIO) as stdout:
                result = main([
                    "workflow", "unread-reply", "--serial", "synthetic",
                    "--conversation", conversation or self.CONVERSATION,
                    "--db", str(db_path), *extra,
                ])
            return result, stdout.getvalue(), runner

    def test_parser_defaults_unset_and_accepts_conversation(self):
        """解析器接受 --conversation；--authorize-replies 未指定时留空待按工作流补默认值。"""

        parser = _make_parser()
        default = parser.parse_args([
            "workflow", "unread-reply", "--serial", "synthetic",
            "--conversation", self.CONVERSATION,
        ])
        self.assertEqual(default.conversation, self.CONVERSATION)
        self.assertIsNone(default.authorize_replies)
        enabled = parser.parse_args([
            "workflow", "unread-reply", "--serial", "synthetic",
            "--conversation", self.CONVERSATION, "--authorize-replies",
        ])
        self.assertTrue(enabled.authorize_replies)
        disabled = parser.parse_args([
            "workflow", "unread-reply", "--serial", "synthetic",
            "--conversation", self.CONVERSATION, "--no-authorize-replies",
        ])
        self.assertFalse(disabled.authorize_replies)

    def test_authorization_source_distinguishes_explicit_default_and_disabled(self):
        """授权来源按原始开关区分用户显式开启、策略默认与关闭。"""

        cases = (
            ([], "policy_default"),
            (["--authorize-replies"], "user_explicit"),
            (["--no-authorize-replies"], "none"),
        )
        for flags, expected in cases:
            with self.subTest(flags=flags):
                argv = ["workflow", "unread-reply", "--serial", "synthetic",
                        "--conversation", self.CONVERSATION, *flags]
                args = _make_parser().parse_args(argv)
                _resolve_authorization_defaults(args)
                _capture_authorization_sources(args, argv)
                self.assertEqual(args.authorization_sources["replies"], expected)

    def test_omitted_authorization_allows_single_conversation_reply(self):
        """单会话入口未显式给出授权时按默认开启把 True 透传给编排入口。"""

        result, _output, runner = self._invoke(status="sent")

        self.assertEqual(result, 0)
        self.assertTrue(runner.call_args.kwargs["authorize_replies"])

    def test_no_authorization_disables_single_conversation_reply(self):
        """显式 --no-authorize-replies 时透传 False，并以 no_reply 结束。"""

        result, output, runner = self._invoke(
            status="not_authorized", extra=("--no-authorize-replies",))

        self.assertEqual(result, 0)
        self.assertFalse(runner.call_args.kwargs["authorize_replies"])
        self.assertEqual(json.loads(output)["status"], "no_reply")

    def test_sent_emits_single_json_line_and_passes_authorization(self):
        """已发送结果输出单行 JSON、退出码 0，并把授权透传给编排入口。"""

        result, output, runner = self._invoke(status="sent", extra=("--authorize-replies",))

        self.assertEqual(result, 0)
        self.assertEqual(len(output.strip().splitlines()), 1)
        payload = json.loads(output)
        self.assertEqual(payload["status"], "sent")
        self.assertEqual(payload["conversation_key"], self.CONVERSATION)
        self.assertTrue(runner.call_args.kwargs["authorize_replies"])
        self.assertEqual(len(runner.call_args.args), 1)
        self.assertIn("ctx", runner.call_args.kwargs)
        self.assertEqual(runner.call_args.kwargs["target_conversation"], self.CONVERSATION)
        self.assertEqual(payload["actions"], {
            "resume": "performed", "wechat": "performed",
            "phone": "performed", "reply": "performed",
        })
        self.assertIsNone(payload["recover_stage"])
        self.assertIsNone(payload["recovery_reason"])
        self.assertEqual(payload["recovery_attempts"], 0)

    def test_recovery_fields_survive_graph_result_projection(self):
        """CLI 保留恢复触发阶段/稳定原因/次数，拒绝投影正文与证据路径。"""

        result, output, _ = self._invoke(graph_result={
            "status": "paused", "reason": "recovery_plan_no_action", "counts": {},
            "recover_stage": "open_capture", "recovery_reason": "timeout",
            "recovery_attempts": 1, "checkpoint_path": "synthetic-private-path",
            "runtime_recovery": {"private": "synthetic-private-body"},
        })
        payload = json.loads(output)
        self.assertEqual(result, 1)
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["recover_stage"], "open_capture")
        self.assertEqual(payload["recovery_reason"], "timeout")
        self.assertEqual(payload["recovery_attempts"], 1)
        self.assertNotIn("synthetic-private", output)

    def test_not_authorized_maps_exit_one(self):
        """动作完成但没有回复时输出单行 no_reply JSON。"""

        result, output, _ = self._invoke(status="not_authorized")

        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output)["status"], "no_reply")

    def test_unknown_conversation_key_maps_to_not_found_without_running_graph(self):
        """无法解析的会话键返回 not_found 与跳过动作摘要，不启动图。"""

        result, output, runner = self._invoke(conversation="boss:contact:missing")

        payload = json.loads(output)
        self.assertEqual(result, 1)
        self.assertEqual(payload["status"], "not_found")
        self.assertEqual(payload["reason"], "conversation_not_found")
        self.assertIsNone(payload["recover_stage"])
        self.assertIsNone(payload["recovery_reason"])
        self.assertEqual(payload["recovery_attempts"], 0)
        self.assertEqual(payload["actions"], {
            "resume": "skipped", "wechat": "skipped",
            "phone": "skipped", "reply": "skipped",
        })
        runner.assert_not_called()

    def test_graph_exception_reports_only_exception_class(self):
        """图调用失败时输出脱敏异常类名，不泄漏异常正文。"""

        result, output, _ = self._invoke(
            graph_error=ValueError("synthetic private exception detail"),
        )

        payload = json.loads(output)
        self.assertEqual(result, 1)
        self.assertEqual(payload["reason"], "workflow_setup_failed:ValueError")
        self.assertIsNone(payload["recover_stage"])
        self.assertIsNone(payload["recovery_reason"])
        self.assertEqual(payload["recovery_attempts"], 0)
        self.assertNotIn("synthetic private exception detail", output)
        self.assertEqual(set(payload["actions"].values()), {"skipped"})

    def test_missing_conversation_exits_two_before_device(self):
        """缺少 --conversation 时在任何设备/数据库工作前返回退出码 2。"""

        from cli.commands.unread_reply import unread_reply_command

        args = argparse.Namespace(
            operation_id="op-synthetic", settings=Settings(), db=None,
            max_seconds=120, serial="synthetic", conversation=None,
            authorize_replies=False,
        )
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            result = unread_reply_command(args)

        self.assertEqual(result, 2)
        self.assertEqual(json.loads(stdout.getvalue())["reason"], "conversation_required")

    def test_missing_serial_exits_two(self):
        """缺少 --serial 时返回退出码 2 与稳定原因码。"""

        from cli.commands.unread_reply import unread_reply_command

        args = argparse.Namespace(
            operation_id="op-synthetic", settings=Settings(), db=None,
            max_seconds=120, serial=None, conversation=self.CONVERSATION,
            authorize_replies=False,
        )
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            result = unread_reply_command(args)

        self.assertEqual(result, 2)
        self.assertEqual(json.loads(stdout.getvalue())["reason"], "serial_required")


class TestInboxSupplement(unittest.TestCase):
    """Inbox supplement CLI remains local and persists only confirmed synthetic facts."""

    def _profile(self) -> dict:
        """Return a synthetic profile fixture with one already answerable fact."""
        return {
            "schema_version": 1,
            "source": {"kind": "fact_list_markdown", "revision": 3},
            "identity": {"disclosure": "合成测试", "first_reply_order": "answer_then_disclose"},
            "keeps_contact": False,
            "facts": [{
                "id": "known_fact", "topic": "已有事实", "text": "合成可答事实",
                "handling": "answerable", "kind": "fact",
                "source": None, "verified_at": None,
                "source_revision": 3, "section": "experience", "order": 0,
            }],
        }

    def _database(self, path: Path, *, two: bool = False, missing_keys: list[str] | None = None) -> None:
        """Create a synthetic seven-table database with pending Inbox followups."""
        connection = open_db(path)
        key_sets = (
            (missing_keys,)
            if missing_keys is not None
            else (
                (["years_experience", "known_fact", "custom_metric"], ["custom_metric"])
                if two else (["years_experience", "known_fact", "custom_metric"],)
            )
        )
        for index, keys in enumerate(key_sets):
            key = f"conv-{index}"
            operation = f"op-{index}"
            message = f"message-{index}"
            now = f"2026-12-10T10:0{index}:00+08:00"
            connection.execute(
                "INSERT INTO hr_conversations (conversation_key, platform, contact_name, created_at, updated_at) VALUES (?, 'boss', ?, ?, ?)",
                (key, f"合成人员{index}", now, now),
            )
            connection.execute(
                "INSERT INTO hr_messages (message_key, conversation_key, platform, direction, message_type, content, observed_at) VALUES (?, ?, 'boss', 'inbound', 'text', '合成聊天正文不可输出', ?)",
                (message, key, now),
            )
            connection.execute(
                "INSERT INTO operation_records (operation_id, platform, workflow_id, started_at) VALUES (?, 'boss', 'unread_hr', ?)",
                (operation, now),
            )
            connection.execute(
                "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type, subject_key, decision_value, action_result, created_at, updated_at) VALUES (?, 'unread_hr', 'hr_followup', 'message', ?, ?, 'pending', ?, ?)",
                (operation, message, json.dumps({"missing_fact_keys": keys}), now, now),
            )
        connection.commit()
        connection.close()

    def _run(self, arguments: list[str], db_path: Path) -> tuple[int, str]:
        """Run the public CLI against a synthetic configured database."""
        with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))):
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                code = main(["inbox", "supplement", *arguments])
                return code, stdout.getvalue()

    def _write_profile(self, path: Path) -> None:
        """Write the synthetic local profile fixture."""
        path.write_text(json.dumps(self._profile(), ensure_ascii=False), encoding="utf-8")

    def _rich_profile(self) -> dict:
        """Return a synthetic profile covering answerable, pending, internal and pointer facts."""
        return {
            "schema_version": 1,
            "source": {"kind": "fact_list_markdown", "revision": 5},
            "identity": {"disclosure": "合成测试", "first_reply_order": "answer_then_disclose"},
            "keeps_contact": False,
            "new_job_greeting": "合成招呼",
            "salary_floor_k": 20,
            "facts": [
                {
                    "id": "old_answer", "topic": "旧可答", "text": "合成旧可答事实",
                    "handling": "answerable", "source": "human_confirmed",
                    "verified_at": "2026-12-01T09:00:00+08:00",
                    "source_revision": 4, "section": "experience", "order": 1, "kind": "fact",
                },
                {
                    "id": "old_transfer", "topic": "旧可迁移", "text": "合成旧可迁移事实",
                    "handling": "answerable", "source": "human_confirmed",
                    "verified_at": "2026-12-02T09:00:00+08:00",
                    "source_revision": 5, "section": "skill", "order": 0, "kind": "transfer",
                },
                {
                    "id": "pending_human", "topic": "待人工确认", "text": "合成待人工事实",
                    "handling": "needs_human", "kind": "fact",
                    "source": None, "verified_at": None,
                    "source_revision": 5, "section": "other", "order": 2,
                },
                {
                    "id": "internal_note", "topic": "内部备注", "text": "合成内部事实",
                    "handling": "internal_only", "kind": "fact",
                    "source": None, "verified_at": None,
                    "source_revision": 5, "section": "other", "order": 3,
                },
                {
                    "id": "resume_pointer", "topic": "简历指针", "text": "详见附件中的合成经历",
                    "handling": "answerable", "kind": "fact", "source": "human_confirmed",
                    "verified_at": "2026-12-03T09:00:00+08:00",
                    "source_revision": 4, "section": "experience", "order": 4,
                },
            ],
        }

    def _write_answers(self, path: Path, answers: list[dict]) -> None:
        """Write a synthetic supplement answers document."""
        path.write_text(json.dumps({"answers": answers}, ensure_ascii=False), encoding="utf-8")

    def test_supplement_preserves_unmodified_facts_when_adding_confirmed_answer(self):
        """Only answered facts change; old answerable/needs_human/internal_only/pointer stay intact."""
        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
            self._database(db_path, missing_keys=["interview_availability"])
            profile_path.write_text(json.dumps(self._rich_profile(), ensure_ascii=False), encoding="utf-8")
            before = {
                fact["id"]: fact
                for fact in json.loads(profile_path.read_text(encoding="utf-8"))["facts"]
            }
            answers_path = root / "answers.json"
            self._write_answers(answers_path, [{
                "fact_id": "interview_availability", "text": "合成可面试时段为工作日晚上",
                "confirmed": True,
            }])
            code, result = self._run([
                "--profile", str(profile_path), "--answers-file", str(answers_path),
                "--resume-json", str(root / "resume.json"),
            ], db_path)
            self.assertEqual(code, 0, result)
            payload = json.loads(result)
            self.assertEqual(payload["handling"], {"interview_availability": "answerable"})
            self.assertEqual(payload["counts"], {"applied": 1, "confirmed": 1})
            updated = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["source"]["revision"], 6)
            self.assertEqual(updated["new_job_greeting"], "合成招呼")
            self.assertEqual(updated["salary_floor_k"], 20)
            facts = {fact["id"]: fact for fact in updated["facts"]}
            for fact_id, original in before.items():
                self.assertEqual(facts[fact_id], original, fact_id)
            self.assertEqual(facts["interview_availability"]["handling"], "answerable")
            self.assertEqual(facts["interview_availability"]["source"], "human_confirmed")
            self.assertTrue(facts["interview_availability"]["verified_at"])
            self.assertEqual(facts["interview_availability"]["source_revision"], 6)
            self.assertEqual(
                sorted(fact["handling"] for fact in updated["facts"]),
                ["answerable", "answerable", "answerable", "answerable", "internal_only", "needs_human"],
            )
            canonical = json.loads((root / "resume.json").read_text(encoding="utf-8"))
            self.assertEqual(canonical["revision"], 6)
            self.assertEqual(
                [entry["id"] for entry in canonical["entries"]],
                ["old_answer", "old_transfer", "interview_availability"],
            )

    def test_supplement_mixed_answers_keep_confirmation_state(self):
        """Multiple new answers persist true as answerable, false as needs_human and preserve old facts."""
        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
            self._database(db_path, missing_keys=[
                "years_experience", "salary_expectation", "interview_availability",
            ])
            profile_path.write_text(json.dumps(self._rich_profile(), ensure_ascii=False), encoding="utf-8")
            before = {
                fact["id"]: fact
                for fact in json.loads(profile_path.read_text(encoding="utf-8"))["facts"]
            }
            answers_path = root / "answers.json"
            self._write_answers(answers_path, [
                {"fact_id": "years_experience", "text": "合成五年经验", "confirmed": True},
                {"fact_id": "salary_expectation", "text": "合成期望薪资", "confirmed": False},
                {"fact_id": "interview_availability", "text": "合成可面试时段", "confirmed": True},
            ])
            code, result = self._run([
                "--profile", str(profile_path), "--answers-file", str(answers_path),
                "--resume-json", str(root / "resume.json"),
            ], db_path)
            self.assertEqual(code, 0, result)
            payload = json.loads(result)
            self.assertEqual(payload["handling"], {
                "years_experience": "answerable",
                "salary_expectation": "needs_human",
                "interview_availability": "answerable",
            })
            self.assertEqual(payload["counts"], {"applied": 3, "confirmed": 2})
            updated = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["source"]["revision"], 6)
            facts = {fact["id"]: fact for fact in updated["facts"]}
            for fact_id, original in before.items():
                self.assertEqual(facts[fact_id], original, fact_id)
            self.assertEqual(facts["years_experience"]["handling"], "answerable")
            self.assertEqual(facts["years_experience"]["source"], "human_confirmed")
            self.assertTrue(facts["years_experience"]["verified_at"])
            self.assertEqual(facts["interview_availability"]["handling"], "answerable")
            self.assertEqual(facts["salary_expectation"]["handling"], "needs_human")
            self.assertIsNone(facts["salary_expectation"].get("source"))
            self.assertIsNone(facts["salary_expectation"].get("verified_at"))
            self.assertEqual(facts["salary_expectation"]["source_revision"], 6)

    def test_supplement_empty_existing_answerable_and_unconfirmed_answer(self):
        """Profiles without existing answerable facts add answers without resurrecting old states."""
        (Path.cwd() / "data").mkdir(exist_ok=True)
        base = self._rich_profile()
        non_answerable = [
            fact for fact in base["facts"] if fact["handling"] != "answerable"
        ]
        for label, facts in (("empty", []), ("non_answerable", non_answerable)):
            with self.subTest(label=label), tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
                root = Path(directory)
                db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
                self._database(db_path, missing_keys=["years_experience", "salary_expectation"])
                document = {**base, "facts": facts}
                profile_path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
                before = {fact["id"]: fact for fact in facts}
                answers_path = root / "answers.json"
                self._write_answers(answers_path, [
                    {"fact_id": "years_experience", "text": "合成五年经验", "confirmed": True},
                    {"fact_id": "salary_expectation", "text": "合成期望薪资", "confirmed": False},
                ])
                code, result = self._run([
                    "--profile", str(profile_path), "--answers-file", str(answers_path),
                    "--resume-json", str(root / "resume.json"),
                ], db_path)
                self.assertEqual(code, 0, result)
                payload = json.loads(result)
                self.assertEqual(payload["handling"], {
                    "years_experience": "answerable", "salary_expectation": "needs_human",
                })
                self.assertEqual(payload["counts"], {"applied": 2, "confirmed": 1})
                updated = json.loads(profile_path.read_text(encoding="utf-8"))
                self.assertEqual(updated["source"]["revision"], 6)
                facts_by_id = {fact["id"]: fact for fact in updated["facts"]}
                self.assertEqual(len(updated["facts"]), len(facts) + 2)
                for fact_id, original in before.items():
                    self.assertEqual(facts_by_id[fact_id], original, fact_id)
                self.assertEqual(facts_by_id["years_experience"]["handling"], "answerable")
                self.assertEqual(facts_by_id["years_experience"]["source"], "human_confirmed")
                self.assertTrue(facts_by_id["years_experience"]["verified_at"])
                self.assertEqual(facts_by_id["salary_expectation"]["handling"], "needs_human")
                self.assertIsNone(facts_by_id["salary_expectation"].get("source"))
                self.assertIsNone(facts_by_id["salary_expectation"].get("verified_at"))

    def test_exports_all_and_exact_item_questions_without_device_or_llm(self):
        """Bulk and targeted exports use the question helper without touching devices or models."""
        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
            self._database(db_path, two=True)
            self._write_profile(profile_path)
            original_mtime = db_path.stat().st_mtime_ns
            connection = open_db(db_path, initialize=False, create=False)
            original_counts = tuple(connection.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("operation_records", "workflow_decisions", "hr_messages")
            )
            connection.close()
            profile_path.write_text("{bad profile", encoding="utf-8")
            code, invalid = self._run(["--profile", str(profile_path), "--format", "json"], db_path)
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(invalid)["reason"], "profile_invalid")
            self._write_profile(profile_path)
            with patch("actions.device.AndroidAdbDevice", side_effect=AssertionError("device constructed")), patch(
                "llm.preflight.check_llm_preflight", side_effect=AssertionError("preflight called"),
            ):
                code, output = self._run(["--profile", str(profile_path), "--format", "json"], db_path)
                self.assertEqual(code, 0)
                payload = json.loads(output)
                self.assertEqual(payload["counts"], {"items": 2, "questions": 3})
                questions = [q for item in payload["items"] for q in item["questions"]]
                by_fact = {question["fact_id"]: question for question in questions}
                self.assertIn("起止时间", by_fact["years_experience"]["question"])
                self.assertEqual(by_fact["custom_metric"]["section"], "other")
                self.assertNotIn("known_fact", by_fact)
                self.assertNotIn("合成聊天正文", output)
                code, targeted = self._run(["--profile", str(profile_path), "--item", "conv-1", "--format", "json"], db_path)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(targeted)["counts"], {"items": 1, "questions": 1})
                code, missing = self._run(["--profile", str(profile_path), "--item", "missing", "--format", "json"], db_path)
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(missing)["reason"], "inbox_item_not_found")
            self.assertEqual(db_path.stat().st_mtime_ns, original_mtime)
            connection = open_db(db_path, initialize=False, create=False)
            current_counts = tuple(connection.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("operation_records", "workflow_decisions", "hr_messages")
            )
            connection.close()
            self.assertEqual(current_counts, original_counts)

    def test_empty_and_answer_write_handling_and_unknown_key(self):
        """Empty exports complete; confirmed and unconfirmed answers preserve handling rules."""
        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            root = Path(directory)
            db_path, profile_path = root / "synthetic.sqlite3", root / "profile.local.json"
            self._database(db_path)
            self._write_profile(profile_path)
            connection = open_db(db_path, initialize=False, create=False)
            connection.execute("UPDATE workflow_decisions SET action_result='dismissed'")
            connection.commit()
            connection.close()
            code, empty = self._run(["--profile", str(profile_path), "--format", "json"], db_path)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(empty)["counts"], {"items": 0, "questions": 0})
            connection = open_db(db_path, initialize=False, create=False)
            connection.execute("UPDATE workflow_decisions SET action_result='pending'")
            connection.commit()
            connection.close()
            original = profile_path.read_bytes()
            original_facts = {
                fact["id"]: fact
                for fact in json.loads(original.decode("utf-8"))["facts"]
            }
            answers_path = root / "answers.json"
            answers_path.write_text(json.dumps({"answers": [
                {"fact_id": "years_experience", "text": "合成经验五年", "confirmed": True},
                {"fact_id": "custom_metric", "text": "合成指标", "confirmed": False},
            ]}, ensure_ascii=False), encoding="utf-8")
            code, result = self._run([
                "--profile", str(profile_path), "--answers-file", str(answers_path),
                "--resume-json", str(root / "resume.json"),
            ], db_path)
            self.assertEqual(code, 0)
            payload = json.loads(result)
            self.assertEqual(payload["handling"], {"years_experience": "answerable", "custom_metric": "needs_human"})
            updated = json.loads(profile_path.read_text(encoding="utf-8"))
            facts = {fact["id"]: fact for fact in updated["facts"]}
            self.assertEqual(facts["known_fact"], original_facts["known_fact"])
            self.assertEqual(facts["years_experience"]["source"], "human_confirmed")
            self.assertEqual(facts["custom_metric"]["handling"], "needs_human")
            self.assertEqual(updated["source"]["revision"], 4)
            resume = root / "resume.json"
            self.assertTrue(resume.exists())
            self.assertEqual(json.loads(resume.read_text(encoding="utf-8"))["revision"], 4)
            after = profile_path.read_bytes()
            answers_path.write_text(json.dumps({"answers": [{"fact_id": "not_allowed", "text": "x", "confirmed": True}]}), encoding="utf-8")
            code, unknown = self._run([
                "--profile", str(profile_path), "--answers-file", str(answers_path),
                "--resume-json", str(root / "resume.json"),
            ], db_path)
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(unknown)["reason"], "supplement_answer_unknown_fact")
            self.assertEqual(profile_path.read_bytes(), after)
            self.assertNotEqual(original, after)
            answers_path.write_text(json.dumps({"answers": [
                {"fact_id": "custom_metric", "text": "回滚测试", "confirmed": True},
            ]}, ensure_ascii=False), encoding="utf-8")
            bad_resume_path = root / "resume-target-directory"
            bad_resume_path.mkdir()
            code, failed_write = self._run([
                "--profile", str(profile_path), "--answers-file", str(answers_path),
                "--resume-json", str(bad_resume_path),
            ], db_path)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(failed_write)["reason"], "profile_write_failed")
            self.assertEqual(profile_path.read_bytes(), after)

            illegal_documents = (
                {"answers": {}},
                {"answers": [{"text": "缺少事实键", "confirmed": True}]},
                {"answers": [{"fact_id": "custom_metric", "text": "非法确认值", "confirmed": "yes"}]},
                {"answers": [
                    {"fact_id": "custom_metric", "text": "重复一", "confirmed": True},
                    {"fact_id": "custom_metric", "text": "重复二", "confirmed": True},
                ]},
                {"answers": [{"fact_id": "custom_metric", "text": "", "confirmed": True}]},
            )
            for document in illegal_documents:
                answers_path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
                code, invalid = self._run([
                    "--profile", str(profile_path), "--answers-file", str(answers_path),
                    "--resume-json", str(root / "resume.json"),
                ], db_path)
                self.assertEqual(code, 2, document)
                self.assertEqual(json.loads(invalid)["reason"], "supplement_answers_invalid")
                self.assertEqual(profile_path.read_bytes(), after)

            answers_path.write_text(json.dumps({"answers": [
                {"fact_id": "custom_metric", "text": "权限失败测试", "confirmed": True},
            ]}, ensure_ascii=False), encoding="utf-8")
            with patch("cli.commands._profile_store.shutil.copyfile",
                       side_effect=PermissionError("synthetic permission failure")):
                code, failed_permission = self._run([
                    "--profile", str(profile_path), "--answers-file", str(answers_path),
                    "--resume-json", str(root / "resume.json"),
                ], db_path)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(failed_permission)["reason"], "profile_write_failed")
            self.assertEqual(profile_path.read_bytes(), after)


class TestInboxDismissByFollowupId(unittest.TestCase):
    """Inbox dismiss 可按待办主键精确关闭同会话中的单条待办。"""

    def _database(self, path: Path) -> tuple[int, int]:
        """建立同一入站消息上的两条 pending 待办，返回两条待办主键。"""
        connection = open_db(path)
        now = "2026-12-11T10:00:00+08:00"
        connection.execute(
            "INSERT INTO hr_conversations (conversation_key, platform, contact_name, created_at, updated_at) VALUES ('conv-1', 'boss', '合成人员', ?, ?)",
            (now, now))
        connection.execute(
            "INSERT INTO hr_messages (message_key, conversation_key, platform, direction, message_type, content, observed_at) VALUES ('message-1', 'conv-1', 'boss', 'inbound', 'text', '合成聊天正文不可输出', ?)",
            (now,))
        connection.execute(
            "INSERT INTO operation_records (operation_id, platform, workflow_id, started_at) VALUES ('op-1', 'boss', 'unread_hr', ?)",
            (now,))
        first = connection.execute(
            "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type, subject_key, decision_value, action_result, created_at, updated_at) VALUES ('op-1', 'unread_hr', 'hr_followup', 'message', 'message-1', ?, 'pending', ?, ?)",
            (json.dumps({"version": 1, "state": "pending", "reason_codes": ["attachment_action_requires_todo"]}), now, now)).lastrowid
        second = connection.execute(
            "INSERT INTO workflow_decisions (operation_id, workflow_id, decision_type, subject_type, subject_key, decision_value, action_result, created_at, updated_at) VALUES ('op-1', 'unread_hr', 'hr_followup', 'message', 'message-1', ?, 'pending', ?, ?)",
            (json.dumps({"version": 1, "state": "pending", "reason_codes": ["unknown_action"], "unknown_action_type": "unread_wechat_entry"}), now, now)).lastrowid
        connection.commit()
        connection.close()
        return int(first), int(second)

    def _state(self, path: Path) -> dict[int, str]:
        """读取两条待办当前状态，不含正文。"""
        connection = open_db(path, initialize=False, create=False)
        rows = {int(row[0]): str(row[1]) for row in connection.execute(
            "SELECT id, action_result FROM workflow_decisions WHERE decision_type='hr_followup'")}
        connection.close()
        return rows

    def test_dismiss_followup_id_closes_only_that_followup(self):
        """指定 followup_id 只关闭目标待办，同会话另一条仍保持 pending。"""

        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            db_path = Path(directory) / "synthetic.sqlite3"
            first, second = self._database(db_path)
            with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    code = main([
                        "inbox", "dismiss", "--followup-id", str(first),
                        "--reason", "附件待办核对关闭",
                    ])
            self.assertEqual(code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["followup_id"], first)
            self.assertEqual(payload["counts"], {"selected": 1, "dismissed": 1})
            self.assertEqual(self._state(db_path), {first: "dismissed", second: "pending"})

            with patch("cli.main.load_settings", return_value=Settings(db_path=str(db_path))):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    code = main(["inbox", "dismiss", "--followup-id", str(first), "--note", "重复关闭"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(stdout.getvalue())["reason"], "inbox_followup_unavailable")
            self.assertEqual(self._state(db_path), {first: "dismissed", second: "pending"})

    def test_dismiss_requires_exactly_one_target(self):
        """item 与 followup_id 同时给出或都不给出时按参数错误拒绝。"""

        (Path.cwd() / "data").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "data") as directory:
            db_path = Path(directory) / "synthetic.sqlite3"
            first, _second = self._database(db_path)
            for arguments in (
                ["inbox", "dismiss", "conv-1", "--followup-id", str(first), "--note", "歧义"],
                ["inbox", "dismiss", "--note", "缺少目标"],
            ):
                with self.subTest(arguments=arguments), patch(
                    "cli.main.load_settings", return_value=Settings(db_path=str(db_path))), patch(
                    "sys.stdout", new_callable=StringIO) as stdout:
                    code = main(arguments)
                self.assertEqual(code, 2)
                self.assertEqual(
                    json.loads(stdout.getvalue())["reason"], "inbox_dismiss_target_invalid")


class TestInboxReplyConversationScope(unittest.TestCase):
    """Inbox reply 对已关闭待办/历史消息键仍按会话级手动回复处理。"""

    def _database(self, path: Path, *, resolution: str | None = "answered") -> str:
        """建立指定待办状态的合成会话，返回会话键。"""

        from database.models import HRConversation, HRMessage, OperationRecord
        from database.queries import insert_model, transaction

        key = "conv-reply"
        connection = open_db(path)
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
        from workflows import records
        from workflows.context import RunContext

        key = "conv-reconcile-reply"
        connection = open_db(path)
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


class TestInboxVerifyUnknownAction(unittest.TestCase):
    """Inbox verify 可只读核对顶部入口 unknown 待办并安全结清或保持 pending。"""

    CONVERSATION = "boss:contact:synthetic-verify-wechat"
    MESSAGE = "boss:unread:synthetic-verify-wechat"
    OBSERVATION = "boss:observation:synthetic-verify-wechat"

    def _seed(self, path: Path, *, reply_reservation: bool = False) -> None:
        """建立 status=reconcile 的合成待办及对应 discovery/graph/followup。"""

        connection = open_db(path)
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

        from database.models import HRConversation, HRMessage

        target_key = self._target_key(self._base_messages())
        connection = open_db(path)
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


class TestInboxReviewItems(unittest.TestCase):
    """持久 unread_review 审核项在 inbox list/show/dismiss 中的可见与幂等关闭。"""

    def _database(self, path: Path) -> int:
        """建立一条 pending 审核项，返回决策主键。"""

        connection = open_db(path)
        now = "2026-12-22T10:00:00+08:00"
        with transaction(connection):
            insert_operation(connection, OperationRecord(
                operation_id="op-review", platform="boss", workflow_id="auto_supervisor",
                started_at=now,
            ))
            decision_id = int(insert_model(connection, WorkflowDecision(
                operation_id="op-review", workflow_id="auto_supervisor",
                decision_type="unread_review", subject_type="operation",
                subject_key="unread-review:synthetic-auto-hash",
                decision_value=json.dumps({
                    "version": 1, "state": "pending", "kind": "retry_exhausted",
                    "category": "A", "reason": "list_coverage_unproven",
                    "created_at": now,
                }),
                action_result="pending", authorized=True,
                created_at=now, updated_at=now,
            )))
        connection.close()
        return decision_id

    def test_list_show_and_dismiss_review_item(self) -> None:
        """审核项可在 --needs-review 与 show 查看，dismiss 后保留审计且不可重复关闭。"""

        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "review.sqlite3"
            decision_id = self._database(db_path)
            item_id = f"review:{decision_id}"
            settings = Settings(db_path=str(db_path))
            with patch("cli.main.load_settings", return_value=settings):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    code = main(["inbox", "list", "--needs-review", "--format", "json"])
                listed = json.loads(stdout.getvalue())
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    show_code = main(["inbox", "show", item_id, "--format", "json"])
                shown = json.loads(stdout.getvalue())
            self.assertEqual(code, 0)
            self.assertEqual(show_code, 0)
            self.assertEqual([row["item_id"] for row in listed["items"]], [item_id])
            self.assertEqual(listed["items"][0]["status"], "needs_review")
            self.assertIsNone(listed["items"][0]["contact_name"])
            self.assertFalse(shown["contains_chat_body"])
            self.assertEqual(shown["item"]["context"], [])

            with patch("cli.main.load_settings", return_value=settings):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    dismiss_code = main([
                        "inbox", "dismiss", item_id, "--note", "用户已确认关闭",
                    ])
                dismissed = json.loads(stdout.getvalue())
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    repeat_code = main([
                        "inbox", "dismiss", item_id, "--note", "重复关闭",
                    ])
                repeated = json.loads(stdout.getvalue())
            self.assertEqual(dismiss_code, 0)
            self.assertEqual(dismissed["status"], "completed")
            self.assertEqual(dismissed["review_decision_id"], decision_id)
            self.assertEqual(dismissed["counts"], {"selected": 1, "dismissed": 1})
            self.assertEqual(repeat_code, 1)
            self.assertEqual(repeated["reason"], "inbox_item_not_found")

            connection = open_db(db_path, initialize=False, create=False)
            try:
                row = connection.execute(
                    "SELECT action_result, decision_value FROM workflow_decisions"
                    " WHERE id = ?", (decision_id,),
                ).fetchone()
            finally:
                connection.close()
            self.assertEqual(row["action_result"], "dismissed")
            value = json.loads(row["decision_value"])
            self.assertEqual(value["resolution"], "dismissed")
            self.assertEqual(value["audit"]["note"], "用户已确认关闭")


if __name__ == "__main__":
    unittest.main()
