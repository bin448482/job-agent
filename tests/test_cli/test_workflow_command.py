"""工作流命令参数校验与分派单元测试。"""

import argparse
import json
import unittest
from io import StringIO
from unittest.mock import MagicMock, patch
from cli.commands.workflow import workflow_command


class TestWorkflowCommand(unittest.TestCase):
    """工作流命令测试。"""

    def _dispatch_args(self, workflow_id, **overrides):
        """构造可进入真实分派分支的最小参数命名空间。"""

        values = {
            "workflow_id": workflow_id,
            "serial": " synthetic ",
            "db": None,
            "profile": None,
            "dry_run": False,
            "max_conversations": None,
            "action": None,
            "operation_id": None,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    def _assert_device_route(self, args, module, command_name, log_id):
        """断言路由注入 operation ID、持有 serial 设备锁并调用对应命令。"""

        hold = MagicMock()
        with (
            patch(f"{module}.{command_name}", return_value=5) as command,
            patch("cli.commands.workflow._new_operation_id", return_value="op-route") as generate,
            patch("workflows.records.acquire_device_hold", return_value=hold) as acquire,
            patch("sys.stdout", new_callable=StringIO) as stdout,
            patch("sys.stderr", new_callable=StringIO) as stderr,
        ):
            result = workflow_command(args)

        self.assertEqual(result, 5)
        self.assertEqual(args.operation_id, "op-route")
        command.assert_called_once_with(args)
        generate.assert_called_once_with(log_id)
        acquire.assert_called_once_with("synthetic")
        hold.release.assert_called_once_with()
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    def test_workflow_id_missing(self):
        """测试缺少工作流 ID。"""
        with patch("sys.stderr", new_callable=StringIO):
            args = argparse.Namespace(workflow_id=None, format="text")
            result = workflow_command(args)

        self.assertEqual(result, 1)

    def test_new_jobs_explicitly_rejects_database_override(self):
        """new-jobs reports that the unread-only database option is unsupported."""
        with patch("cli.commands.workflow.new_jobs_command") as mock_new_jobs:
            with patch("sys.stdout", new_callable=StringIO) as stdout:
                result = workflow_command(argparse.Namespace(
                    workflow_id="new-jobs", serial="synthetic", db="acceptance.sqlite3",
                ))

        self.assertEqual(result, 2)
        self.assertEqual(json.loads(stdout.getvalue())["reason"], "db_override_unsupported")
        mock_new_jobs.assert_not_called()

    def test_new_jobs_without_override_preserves_existing_route(self):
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
                with (
                    patch("cli.commands.workflow.new_jobs_command") as mock_new_jobs,
                    patch("cli.commands.workflow._new_operation_id", return_value="op-generated") as generate,
                    patch("workflows.records.acquire_device_hold", return_value=None if case == "busy" else hold,
                          side_effect=RecordError("device_lock_unavailable") if case == "lock_error" else None) as acquire,
                    patch("sys.stdout", new_callable=StringIO) as stdout,
                    patch("sys.stderr", new_callable=StringIO) as stderr,
                ):
                    mock_new_jobs.side_effect = invoke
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

    def test_new_jobs_requires_serial_before_dispatch(self):
        """new-jobs 缺少或空白 serial 时不创建命令或设备并返回参数错误。"""

        for serial in (None, "", "   "):
            with self.subTest(serial=serial):
                args = self._dispatch_args("new-jobs", serial=serial)
                with (
                    patch("cli.commands.workflow.new_jobs_command") as mock_new_jobs,
                    patch("cli.commands.workflow._dispatch_logged") as dispatch,
                    patch("sys.stdout", new_callable=StringIO) as stdout,
                ):
                    result = workflow_command(args)

                self.assertEqual(result, 2)
                self.assertEqual(json.loads(stdout.getvalue())["reason"], "serial_required")
                mock_new_jobs.assert_not_called()
                dispatch.assert_not_called()

    def test_cleanup_route_dispatches_with_log_and_device_hold(self):
        """cleanup 路由以 message_cleanup 操作 ID 进入共享设备锁分派。"""

        self._assert_device_route(
            self._dispatch_args("cleanup", dry_run=True),
            "cli.commands.cleanup", "cleanup_command", "message_cleanup",
        )

    def test_chat_shortcut_route_dispatches_with_log_and_device_hold(self):
        """chat-shortcut 路由以 chat_shortcut 操作 ID 进入共享设备锁分派。"""

        self._assert_device_route(
            self._dispatch_args("chat-shortcut", action="wechat"),
            "cli.commands.chat_shortcut", "chat_shortcut_command", "chat_shortcut",
        )

    def test_unread_messages_route_dispatches_with_log_and_device_hold(self):
        """unread-messages 路由接受 --db 与 --profile 并以共享分派执行。"""

        self._assert_device_route(
            self._dispatch_args(
                "unread-messages", db="override.sqlite3", profile="profile.json", max_conversations=1,
            ),
            "cli.commands.unread_messages", "unread_messages_command", "unread_messages",
        )

    def test_unread_reply_route_dispatches_with_log_and_device_hold(self):
        """unread-reply 路由接受 --db 并以共享分派执行。"""

        self._assert_device_route(
            self._dispatch_args("unread-reply", db="override.sqlite3"),
            "cli.commands.unread_reply", "unread_reply_command", "unread_reply",
        )

    def test_unknown_workflow_reports_module_unavailable(self):
        """无法识别的 workflow_id 保持原 stderr 错误与退出码 1。"""

        args = argparse.Namespace(workflow_id="legacy-generic", format="json", serial="synthetic")
        with (
            patch("sys.stdout", new_callable=StringIO) as stdout,
            patch("sys.stderr", new_callable=StringIO) as stderr,
        ):
            result = workflow_command(args)

        self.assertEqual(result, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "Error: workflows module not available\n")

    def test_profile_rejected_for_unlisted_workflow(self):
        """--profile 只允许 new-jobs/unread-messages/unread-reply。"""

        args = self._dispatch_args("chat-shortcut", profile="profile.json")
        with (
            patch("cli.commands.workflow._dispatch_logged") as dispatch,
            patch("sys.stdout", new_callable=StringIO) as stdout,
        ):
            result = workflow_command(args)

        self.assertEqual(result, 2)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["reason"], "profile_unsupported")
        dispatch.assert_not_called()

    def test_dry_run_rejected_for_non_cleanup_workflow(self):
        """--dry-run 只允许 cleanup，其他工作流明确拒绝。"""

        args = self._dispatch_args("new-jobs", dry_run=True)
        with (
            patch("cli.commands.workflow._dispatch_logged") as dispatch,
            patch("sys.stdout", new_callable=StringIO) as stdout,
        ):
            result = workflow_command(args)

        self.assertEqual(result, 2)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["reason"], "dry_run_unsupported")
        dispatch.assert_not_called()

    def test_unread_options_rejected_for_other_workflow(self):
        """--max-conversations 只允许 unread-messages，其他工作流明确拒绝。"""

        args = self._dispatch_args("new-jobs", max_conversations=2)
        with (
            patch("cli.commands.workflow._dispatch_logged") as dispatch,
            patch("sys.stdout", new_callable=StringIO) as stdout,
        ):
            result = workflow_command(args)

        self.assertEqual(result, 2)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["reason"], "unread_options_unsupported")
        dispatch.assert_not_called()

    def test_db_override_rejected_with_stderr_for_other_workflow(self):
        """非 new-jobs 的 --db 误用保持原 stderr 提示与退出码 2。"""

        args = self._dispatch_args("chat-shortcut", db="acceptance.sqlite3", action="wechat")
        with (
            patch("cli.commands.workflow._dispatch_logged") as dispatch,
            patch("sys.stdout", new_callable=StringIO) as stdout,
            patch("sys.stderr", new_callable=StringIO) as stderr,
        ):
            result = workflow_command(args)

        self.assertEqual(result, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(
            stderr.getvalue(),
            "Error: --db is only supported with unread-messages and unread-reply\n",
        )
        dispatch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
