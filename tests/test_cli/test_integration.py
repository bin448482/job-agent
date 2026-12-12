"""CLI 集成测试：验证完整的命令行工作流。"""

import os
import subprocess
import sys
import unittest

from ._runner import run_cli_isolated


class TestCLIIntegration(unittest.TestCase):
    """命令行集成测试。"""

    def test_cli_help_command(self):
        """测试 CLI 帮助命令。"""
        result = subprocess.run(
            [sys.executable, "-m", "cli", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("job-agent", result.stdout)
        self.assertIn("doctor", result.stdout)
        self.assertIn("query", result.stdout)
        self.assertIn("workflow", result.stdout)

    def test_cli_doctor_help(self):
        """测试 doctor 命令帮助。"""
        result = run_cli_isolated("doctor", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("status", result.stdout)
        self.assertIn("adb", result.stdout)

    def test_cli_query_help(self):
        """测试 query 命令帮助。"""
        result = subprocess.run(
            [sys.executable, "-m", "cli", "query", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("jobs", result.stdout)
        self.assertNotIn("conversations", result.stdout)

    def test_cli_workflow_help(self):
        """测试 workflow 命令帮助。"""
        result = subprocess.run(
            [sys.executable, "-m", "cli", "workflow", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("workflow", result.stdout)

    def test_cli_doctor_status_no_error(self):
        """测试 doctor status 命令运行。"""
        result = run_cli_isolated("doctor", "status")
        self.assertIsNotNone(result.stdout)

    def test_cli_no_command_shows_help(self):
        """测试无命令时显示帮助。"""
        result = subprocess.run(
            [sys.executable, "-m", "cli"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0)

    def test_cli_help_works_with_ascii_output_encoding(self):
        """确保 ASCII 标准输出编码下帮助文本仍以 UTF-8 写出。"""
        environment = dict(os.environ)
        environment["PYTHONIOENCODING"] = "ascii"
        environment["PYTHONUTF8"] = "0"
        result = subprocess.run(
            [sys.executable, "-m", "cli", "--help"],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("job-agent", result.stdout)


if __name__ == "__main__":
    unittest.main()
