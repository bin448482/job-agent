"""工作流命令单元测试。"""

import argparse
import json
import unittest
from io import StringIO
from unittest.mock import MagicMock, patch

from cli.commands.workflow import _format_result, workflow_command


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


if __name__ == "__main__":
    unittest.main()
