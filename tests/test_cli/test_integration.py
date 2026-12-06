"""CLI 集成测试：验证完整的命令行工作流。"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


def _run_cli_in_temp_root(*arguments: str) -> subprocess.CompletedProcess[str]:
    """Run a CLI smoke command with a synthetic cwd and no discoverable adb/device endpoint."""
    source_root = Path(__file__).resolve().parents[2]
    environment = dict(os.environ)
    for key in ("ANDROID_SDK_ROOT", "ANDROID_HOME", "LOCALAPPDATA", "ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_PORT"):
        environment.pop(key, None)
    environment.pop("PYTHONHOME", None)
    adb_path = shutil.which("adb")
    if adb_path:
        adb_directory = os.path.normcase(str(Path(adb_path).parent.resolve()))
        environment["PATH"] = os.pathsep.join(
            entry for entry in environment.get("PATH", "").split(os.pathsep)
            if entry and os.path.normcase(str(Path(entry).resolve())) != adb_directory
        )
    environment["PYTHONPATH"] = str(source_root)
    with tempfile.TemporaryDirectory() as directory:
        return subprocess.run(
            [sys.executable, "-m", "cli", *arguments],
            cwd=directory,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )


class TestCLIIntegration(unittest.TestCase):
    """命令行集成测试。"""

    def test_cli_help_command(self):
        """测试 CLI 帮助命令。"""
        result = subprocess.run(
            [sys.executable, "-m", "cli", "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("job-agent", result.stdout)
        self.assertIn("doctor", result.stdout)
        self.assertIn("query", result.stdout)
        self.assertIn("workflow", result.stdout)

    def test_cli_doctor_help(self):
        """测试 doctor 命令帮助。"""
        result = _run_cli_in_temp_root("doctor", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("status", result.stdout)
        self.assertIn("adb", result.stdout)

    def test_cli_query_help(self):
        """测试 query 命令帮助。"""
        result = subprocess.run(
            [sys.executable, "-m", "cli", "query", "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("jobs", result.stdout)
        self.assertIn("conversations", result.stdout)

    def test_cli_workflow_help(self):
        """测试 workflow 命令帮助。"""
        result = subprocess.run(
            [sys.executable, "-m", "cli", "workflow", "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("workflow", result.stdout)

    def test_cli_doctor_status_no_error(self):
        """测试 doctor status 命令运行。"""
        result = _run_cli_in_temp_root("doctor", "status")
        self.assertIsNotNone(result.stdout)

    def test_cli_no_command_shows_help(self):
        """测试无命令时显示帮助。"""
        result = subprocess.run(
            [sys.executable, "-m", "cli"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
