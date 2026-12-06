"""工作流命令单元测试。"""

import argparse
import json
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from cli.commands.workflow import _format_result, workflow_command
from cli.main import main
from config.settings import Settings
from database.queries import open_db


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


if __name__ == "__main__":
    unittest.main()
