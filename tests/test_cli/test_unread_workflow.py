"""未读工作流命令参数、数据库覆盖与授权单元测试。"""

import argparse
import json
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from cli.main import _capture_authorization_sources, _make_parser, _resolve_authorization_defaults, main
from config.settings import Settings
from tests.support.database import initialized_db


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
            connection = initialized_db(selected_db)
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
            connection = initialized_db(selected_db)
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


class TestUnreadReplyCommand(unittest.TestCase):
    """单会话回复 CLI：解析、路由、--db 隔离、参数校验与退出码映射。"""

    CONVERSATION = "boss:contact:synthetic"

    def _invoke(self, *, status="sent", extra=(), conversation=None, graph_error=None,
                graph_result=None):
        """用隔离的临时业务库与合成边界运行正式 CLI 路由。"""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "business.sqlite3"
            connection = initialized_db(db_path)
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
