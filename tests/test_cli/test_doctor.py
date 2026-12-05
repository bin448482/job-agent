"""验证 doctor CLI 的子命令、JSON 契约和退出码一致性。"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.commands.doctor import run_doctor
from cli.main import main
from doctor import CheckResult, DoctorSettings
from doctor.fixer import FixReport, FixStep


class DoctorCliTests(unittest.TestCase):
    """覆盖 doctor check/fix 的文本和 JSON 执行路径。"""

    def setUp(self) -> None:
        """构建固定的设置，避免测试依赖真实设备或本机配置。"""
        self.settings = DoctorSettings(project_root=Path.cwd(), import_modules=(), environ={})
        self.checks = (CheckResult("host.python", "PASS", "supported", category="host"),)

    def test_check_json_has_contract_and_exit_code(self) -> None:
        """check JSON 应包含稳定顶层字段并返回汇总退出码。"""
        output = io.StringIO()
        with patch("cli.commands.doctor.run_checks", return_value=self.checks):
            code = run_doctor("check", json_output=True, settings=self.settings, output=output)
        payload = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(payload["command"], "doctor check")
        self.assertEqual(payload["exit_code"], code)
        self.assertEqual(payload["status"], "ok")
        self.assertIn("schema_version", payload)
        self.assertIn("platform", payload)
        self.assertEqual(payload["checks"][0]["id"], "host.python")

    def test_fix_json_includes_steps_and_exit_code(self) -> None:
        """fix JSON 应保留修复步骤并使用最终复查退出码。"""
        output = io.StringIO()
        fix_report = FixReport((FixStep("fix.env", "already_satisfied", "valid"),), self.checks, 0)
        with patch("cli.commands.doctor.run_fixes", return_value=fix_report):
            code = run_doctor("fix", json_output=True, settings=self.settings, output=output)
        payload = json.loads(output.getvalue())
        self.assertEqual(code, payload["exit_code"])
        self.assertEqual(payload["command"], "doctor fix")
        self.assertEqual(payload["steps"][0]["id"], "fix.env")

    def test_text_and_json_exit_codes_match(self) -> None:
        """成功、普通失败和配置错误在两种输出模式下退出码一致。"""
        for status, expected_code in (("PASS", 0), ("ERROR", 1), ("CONFIG_ERROR", 2)):
            with self.subTest(status=status):
                checks = (CheckResult("config.env", status, "synthetic result", category="config"),)
                text_output = io.StringIO()
                json_output = io.StringIO()
                with patch("cli.commands.doctor.run_checks", return_value=checks):
                    text_code = run_doctor("check", settings=self.settings, output=text_output)
                with patch("cli.commands.doctor.run_checks", return_value=checks):
                    json_code = run_doctor("check", json_output=True, settings=self.settings, output=json_output)
                self.assertEqual(text_code, expected_code)
                self.assertEqual(text_code, json_code)
                self.assertIn(f"exit_code={expected_code}", text_output.getvalue())
                self.assertEqual(json.loads(json_output.getvalue())["exit_code"], expected_code)

    def test_module_entrypoint_emits_valid_json(self) -> None:
        """真实模块入口应执行 doctor check 并仅向 stdout 写 JSON。"""
        completed = subprocess.run(
            [sys.executable, "-m", "cli", "doctor", "check", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["command"], "doctor check")
        self.assertEqual(payload["exit_code"], completed.returncode)

    def test_main_dispatches_fix(self) -> None:
        """顶层参数解析器应把 doctor fix 交给命令实现。"""
        with patch("cli.main.run_doctor", return_value=0) as runner:
            self.assertEqual(main(["doctor", "fix", "--json"]), 0)
        runner.assert_called_once_with("fix", json_output=True)

\n