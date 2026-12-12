"""验证 doctor CLI 的子命令、JSON 契约和退出码一致性。"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.commands.doctor import _environment_settings, run_doctor
from cli.main import main
from doctor import CheckResult, DoctorSettings
from doctor.checks import (
    _resolve_adb_executable,
    check_adb_ime,
    check_llm_probe,
    check_node,
    check_promptfoo,
    check_unread_workflow_preflight,
)
from doctor.fixer import FixReport, FixStep, fix_unread_templates

from ._runner import run_cli_isolated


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
        completed = run_cli_isolated("doctor", "check", "--json")
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["command"], "doctor check")
        self.assertEqual(payload["exit_code"], completed.returncode)

    def test_module_entrypoint_reports_missing_pydantic_without_import_failure(self) -> None:
        """Doctor must still emit its report when runtime packages are hidden from Python."""
        completed = run_cli_isolated(
            "doctor", "check", "--workflow", "unread-messages", "--json", no_site=True,
        )
        payload = json.loads(completed.stdout)
        unread_check = next(check for check in payload["checks"] if check["id"] == "workflow.unread_messages")
        self.assertEqual(unread_check["status"], "CONFIG_ERROR")
        self.assertIn("Pydantic is unavailable", unread_check["summary"])
        self.assertIn("smoke.imports", {check["id"] for check in payload["checks"]})

    def test_missing_pydantic_is_reported_as_workflow_configuration_error(self) -> None:
        """The shared workflow check should report a stable dependency result."""
        from importlib.metadata import PackageNotFoundError

        with patch("doctor.checks.importlib.metadata.version", side_effect=PackageNotFoundError):
            result = check_unread_workflow_preflight(self.settings)
        self.assertEqual(result.id, "workflow.unread_messages")
        self.assertEqual(result.status, "CONFIG_ERROR")
        self.assertIn("Pydantic is unavailable", result.summary)

    def test_invalid_project_env_is_reported_without_echoing_values(self) -> None:
        """Invalid selected-project configuration becomes a doctor result without exposing values."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text("UNKNOWN_SYNTHETIC_KEY=synthetic-private-value\n", encoding="utf-8")
            settings = _environment_settings(root)
        self.assertIsNotNone(settings.settings_error)
        self.assertNotIn("synthetic-private-value", settings.settings_error or "")
        result = check_unread_workflow_preflight(settings)
        self.assertEqual(result.status, "CONFIG_ERROR")
        self.assertNotIn("synthetic-private-value", result.summary)

    def test_environment_settings_uses_keyboard_package_and_configured_adb(self) -> None:
        """The default doctor entry maps the configured IME package and keeps ADB paths intact."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text(
                "ADB_PATH=tools/adb\nADB_KEYBOARD_PACKAGE=example.keyboard\n",
                encoding="utf-8",
            )
            settings = _environment_settings(root)
        self.assertEqual(str(settings.adb_path), "tools/adb")
        self.assertEqual(settings.ime_package, "example.keyboard")
        self.assertIsNone(settings.ime_component)

    def test_adb_command_and_relative_path_resolution(self) -> None:
        """ADB command names resolve on PATH while configured relative paths root at the project."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            relative_binary = root / "tools" / "adb"
            relative_binary.parent.mkdir()
            relative_binary.touch()
            self.assertEqual(
                _resolve_adb_executable("tools/adb", project_root=root, environ={}),
                relative_binary.resolve(),
            )
            with patch("doctor.checks.shutil.which", return_value="/synthetic/path/adb") as which:
                self.assertEqual(
                    _resolve_adb_executable("adb-custom", project_root=root, environ={"PATH": "synthetic"}),
                    Path("/synthetic/path/adb").resolve(),
                )
            which.assert_called_once_with("adb-custom", path="synthetic")

    def test_package_based_ime_check_verifies_registration_without_default_query(self) -> None:
        """Default doctor validates a registered component without requiring it as default IME."""
        calls: list[list[str]] = []

        def runner(command, **_kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, "example.keyboard/.ImeService\n", "")

        result = check_adb_ime(None, "synthetic-device", "adb", keyboard_package="example.keyboard", runner=runner)
        self.assertEqual(result.status, "PASS")
        self.assertIn("ime", calls[0])
        self.assertIn("list", calls[0])

    def test_explicit_ime_component_keeps_default_component_contract(self) -> None:
        """An explicit IME component still compares against the device's current default."""
        def runner(command, **_kwargs):
            return subprocess.CompletedProcess(command, 0, "example.keyboard/.ImeService\n", "")

        result = check_adb_ime(
            "example.keyboard/.ImeService", "synthetic-device", "adb",
            keyboard_package="another.package", runner=runner,
        )
        self.assertEqual(result.status, "PASS")

    def test_optional_evaluation_checks_and_default_probe_are_nonblocking(self) -> None:
        """Missing Node/promptfoo and a disabled model probe are explicit skips without requests."""
        with tempfile.TemporaryDirectory() as directory:
            with patch("doctor.checks.shutil.which", return_value=None):
                self.assertEqual(check_node().status, "SKIP")
                self.assertEqual(check_promptfoo(directory).status, "SKIP")
        with patch("llm.preflight.probe_llm_connectivity") as request:
            result = check_llm_probe(self.settings)
        self.assertEqual(result.status, "SKIP")
        request.assert_not_called()

    def test_local_promptfoo_install_is_detected_without_running_it(self) -> None:
        """The optional promptfoo dependency may be installed under the planned eval project."""
        with tempfile.TemporaryDirectory() as directory:
            bin_directory = Path(directory) / "evals" / "promptfoo" / "node_modules" / ".bin"
            bin_directory.mkdir(parents=True)
            (bin_directory / "promptfoo").touch()
            (bin_directory / "promptfoo.cmd").touch()
            with patch("doctor.checks.shutil.which", return_value=None):
                result = check_promptfoo(directory)
        self.assertEqual(result.status, "PASS")

    def test_explicit_llm_probe_uses_only_fixed_synthetic_payload(self) -> None:
        """doctor 复用共享合成探针并保留通过/稳定错误码摘要。"""
        from config import Settings
        from doctor import DoctorSettings

        options = DoctorSettings(
            llm_settings=Settings(
                llm_base_url="https://model.example/v1", llm_model="synthetic-model",
                llm_api_key="synthetic-key",
            ),
            probe_llm=True,
        )
        for error, status in ((None, "PASS"), ("llm_timeout", "ERROR"), ("llm_probe_invalid", "ERROR")):
            with self.subTest(error=error), patch("llm.preflight.probe_llm_connectivity", return_value=error) as request:
                result = check_llm_probe(options)
            self.assertEqual(result.status, status)
            request.assert_called_once_with(options.llm_settings)
            if error:
                self.assertIn(error, result.summary)

    def test_probe_default_and_explicit_switches(self) -> None:
        """指定未读检查默认探测，显式开关覆盖；普通检查及修复不默认探测。"""
        cases = (
            ("check", "unread-messages", None, True),
            ("check", "unread-messages", False, False),
            ("check", None, None, False),
            ("check", None, True, True),
            ("fix", "unread-messages", None, False),
            ("fix", None, None, False),
        )
        fix_report = FixReport((), self.checks, 0)
        for command, workflow, flag, expected in cases:
            with self.subTest(command=command, workflow=workflow, flag=flag), \
                    patch("cli.commands.doctor.run_checks", return_value=self.checks) as check, \
                    patch("cli.commands.doctor.run_fixes", return_value=fix_report) as fix:
                run_doctor(command, settings=self.settings, workflow=workflow, probe_llm=flag, output=io.StringIO())
                invoked = check if command == "check" else fix
                self.assertIs(invoked.call_args.args[0].probe_llm, expected)
        with patch("cli.commands.doctor.run_fixes") as fix, self.assertRaises(ValueError):
            run_doctor("fix", settings=self.settings, probe_llm=True)
        fix.assert_not_called()

    def test_unread_fix_creates_empty_profile_idempotently(self) -> None:
        """Unread onboarding creates an empty-facts profile once and preserves later edits."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "llm" / "profile").mkdir(parents=True)
            (root / "llm" / "prompts").mkdir(parents=True)
            (root / ".env.example").write_text("LLM_BASE_URL=\nLLM_MODEL=\nLLM_API_KEY=\n", encoding="utf-8")
            shutil.copyfile(
                Path.cwd() / "llm" / "profile" / "profile.example.json",
                root / "llm" / "profile" / "profile.example.json",
            )
            settings = DoctorSettings(project_root=root, import_modules=(), environ={})

            first_steps = fix_unread_templates(settings)
            profile_path = root / "llm" / "profile" / "profile.local.json"
            first_bytes = profile_path.read_bytes()
            profile = json.loads(first_bytes)
            self.assertEqual(profile["facts"], [])
            self.assertIsNone(profile.get("new_job_greeting"))
            self.assertEqual((root / ".env").read_text(encoding="utf-8"), (root / ".env.example").read_text(encoding="utf-8"))
            self.assertTrue((root / "data" / "evals").is_dir())
            self.assertIn("changed", {step.status for step in first_steps})

            second_steps = fix_unread_templates(settings)
            self.assertEqual(profile_path.read_bytes(), first_bytes)
            self.assertIn("already_satisfied", {step.status for step in second_steps})
            profile_path.write_text("caller edit\n", encoding="utf-8")
            fix_unread_templates(settings)
            self.assertEqual(profile_path.read_text(encoding="utf-8"), "caller edit\n")

    def test_main_dispatches_fix(self) -> None:
        """顶层参数解析器应把 doctor fix 交给命令实现。"""
        with patch("cli.main.run_doctor", return_value=0) as runner:
            self.assertEqual(main(["doctor", "fix", "--json"]), 0)
        runner.assert_called_once_with(
            "fix", json_output=True, workflow=None, probe_llm=None, profile_path=None,
        )
