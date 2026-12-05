"""验证 doctor 的只读检查、跨平台路径处理和结果分级。"""

from __future__ import annotations

import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from doctor import checks
from doctor.checks import CheckResult, DoctorSettings


def completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> SimpleNamespace:
    """Create a subprocess-like result for command-runner tests."""
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


class CheckResultTests(unittest.TestCase):
    """Verify check result serialization and exit status precedence."""

    def test_result_has_required_fields_and_serializes(self) -> None:
        """Expose the required result contract as plain values."""
        result = CheckResult("repo.cwd", "PASS", "ok")
        self.assertEqual(result.to_dict()["id"], "repo.cwd")
        self.assertEqual(result.to_dict()["status"], "PASS")
        self.assertIn("summary", result.to_dict())
        self.assertIsNone(result.to_dict()["remediation"])

    def test_exit_code_prioritizes_configuration_errors(self) -> None:
        """Use the documented config-error precedence over ordinary failures."""
        self.assertEqual(checks.exit_code_for((CheckResult("x", "PASS", "ok"),)), 0)
        self.assertEqual(checks.exit_code_for((CheckResult("x", "ERROR", "bad"),)), 1)
        self.assertEqual(checks.exit_code_for((CheckResult("x", "ERROR", "bad"), CheckResult("y", "CONFIG_ERROR", "bad"))), 2)
        self.assertEqual(checks.exit_code_for((CheckResult("x", "SKIP", "skipped"),)), 0)


class HostAndConfigurationChecks(unittest.TestCase):
    """Verify host, repository, and .env inspection."""

    def test_python_pass_and_fail(self) -> None:
        """Compare the active version with the declared minimum."""
        self.assertEqual(checks.check_python((3, 13), version_info=(3, 13, 1), executable="python").status, "PASS")
        result = checks.check_python((3, 13), version_info=(3, 12, 9), executable="python")
        self.assertEqual(result.status, "ERROR")
        self.assertIn("3.13", result.remediation or "")

    def test_cwd_matches_and_mismatch(self) -> None:
        """Compare normalized platform paths and report both locations."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(checks.check_cwd(root, current_directory=root).status, "PASS")
            result = checks.check_cwd(root, current_directory=root / "child")
            self.assertEqual(result.status, "ERROR")
            self.assertIn(str(root), result.summary)

    def test_env_missing_malformed_and_missing_key(self) -> None:
        """Classify unavailable or incomplete settings as configuration errors."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(checks.check_env(project_root=root).status, "CONFIG_ERROR")
            env_file = root / ".env"
            env_file.write_text("BROKEN\n", encoding="utf-8")
            self.assertEqual(checks.check_env(project_root=root).status, "CONFIG_ERROR")
            env_file.write_text("export API_KEY='secret value' # note\n", encoding="utf-8")
            result = checks.check_env(required_keys=("API_KEY", "HOST"), project_root=root)
            self.assertEqual(result.status, "CONFIG_ERROR")
            self.assertIn("HOST", result.summary)
            self.assertNotIn("secret", result.summary)

    def test_env_parses_supported_values_without_echoing_them(self) -> None:
        """Accept comments, exports and quoted values while keeping values private."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".env").write_text("# comment\nA=one # note\nexport B=\"two words\"\n", encoding="utf-8")
            result = checks.check_env(required_keys=("A", "B"), project_root=root)
            self.assertEqual(result.status, "PASS")
            self.assertNotIn("one", result.summary)
            self.assertIn("2 keys", result.summary)

    def test_env_rejects_unclosed_and_extra_quoted_text(self) -> None:
        """Reject malformed quoted values instead of accepting partial settings."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / ".env"
            for content in ('A="unfinished\n', 'A="value"extra\n'):
                env_file.write_text(content, encoding="utf-8")
                self.assertEqual(checks.check_env(project_root=root).status, "CONFIG_ERROR")


class AdbChecks(unittest.TestCase):
    """Verify ADB discovery, endpoint probing, device parsing and read-only queries."""

    def setUp(self) -> None:
        """Create an executable placeholder for mocked adb commands."""
        self.temporary = tempfile.TemporaryDirectory()
        self.adb = Path(self.temporary.name) / "adb"
        self.adb.write_text("", encoding="utf-8")

    def tearDown(self) -> None:
        """Remove the temporary executable placeholder."""
        self.temporary.cleanup()

    def test_locate_adb_uses_path_and_platform_sdk_paths(self) -> None:
        """Find PATH and SDK locations without hard-coded separators."""
        with patch.object(checks.shutil, "which", side_effect=(None, None)):
            located = checks.locate_adb({"ANDROID_SDK_ROOT": self.temporary.name, "PATH": ""}, system="linux", home=self.temporary.name)
            self.assertIsNone(located)
        sdk_adb = Path(self.temporary.name) / "platform-tools" / "adb"
        sdk_adb.parent.mkdir()
        sdk_adb.write_text("", encoding="utf-8")
        if os.name != "nt":
            sdk_adb.chmod(0o755)
            with patch.object(checks.shutil, "which", return_value=None):
                self.assertEqual(checks.locate_adb({"ANDROID_SDK_ROOT": self.temporary.name, "PATH": ""}, system="linux", home=self.temporary.name), sdk_adb.resolve())

    def test_adb_binary_success_failure_and_missing(self) -> None:
        """Parse adb version output and report launch, exit, and lookup errors."""
        runner = lambda *args, **kwargs: completed("Android Debug Bridge version 1.0.41\n")
        self.assertEqual(checks.check_adb_binary(self.adb, runner=runner, environ={}).status, "PASS")
        self.assertEqual(checks.check_adb_binary(self.adb, runner=lambda *a, **k: completed(returncode=1), environ={}).status, "ERROR")
        self.assertEqual(checks.check_adb_binary(self.adb, runner=lambda *a, **k: completed("unexpected"), environ={}).status, "ERROR")
        self.assertEqual(checks.check_adb_binary(self.adb.with_name("missing"), environ={}).status, "ERROR")

    def test_adb_binary_handles_process_start_exception(self) -> None:
        """Translate subprocess launch failures to a safe check result."""
        def runner(*args: object, **kwargs: object) -> object:
            """Raise the same error a missing or blocked executable can produce."""
            raise OSError("sensitive-path")

        result = checks.check_adb_binary(self.adb, runner=runner, environ={})
        self.assertEqual(result.status, "ERROR")
        self.assertNotIn("sensitive-path", result.summary)

    def test_server_endpoint_config_and_missing_adb(self) -> None:
        """Honor endpoint environment variables and skip when adb is unavailable."""
        self.assertEqual(checks.check_adb_server(self.adb.with_name("missing"), environ={}).status, "SKIP")
        self.assertEqual(checks.check_adb_server(self.adb, environ={"ADB_SERVER_SOCKET": "invalid"}).status, "CONFIG_ERROR")
        self.assertEqual(checks.check_adb_server(self.adb, environ={"ADB_SERVER_SOCKET": "tcp:localhost:70000"}).status, "CONFIG_ERROR")
        self.assertEqual(checks.check_adb_server(self.adb, environ={"ANDROID_ADB_SERVER_PORT": "bad"}).status, "CONFIG_ERROR")
        with patch.object(checks, "_probe_adb_server", return_value=True):
            result = checks.check_adb_server(self.adb, environ={"ADB_SERVER_SOCKET": "tcp:localhost:1234"})
            self.assertEqual(result.status, "PASS")

    def test_server_protocol_probe_with_local_socket_pair(self) -> None:
        """Verify the host:version handshake using a local socket pair only."""
        client, server = socket.socketpair()

        def serve() -> None:
            """Respond to one ADB host protocol version request."""
            length = int(server.recv(4), 16)
            server.recv(length)
            server.sendall(b"OKAY00041.0.41")
            server.close()

        worker = threading.Thread(target=serve)
        worker.start()
        self.assertTrue(checks._probe_adb_server(("tcp", ("localhost", 5037)), connector=lambda *a, **k: client))
        worker.join(timeout=2)

    def test_devices_passes_only_one_ready_device_and_hides_serial(self) -> None:
        """Require exactly one ready device and never place its serial in output."""
        runner = lambda *args, **kwargs: completed("List of devices attached\nsecret-serial device product:phone\n")
        result = checks.check_adb_devices(self.adb, server_available=True, runner=runner, environ={})
        self.assertEqual(result.status, "PASS")
        self.assertNotIn("secret-serial", result.summary)

    def test_devices_errors_and_dependencies(self) -> None:
        """Classify missing, invalid-state, multiple, command-failed and skipped cases."""
        for output in ("List of devices attached\n", "x unauthorized\n", "x offline\n", "x device\ny device\n"):
            self.assertEqual(checks.check_adb_devices(self.adb, server_available=True, runner=lambda *a, _o=output, **k: completed(_o), environ={}).status, "ERROR")
        self.assertEqual(checks.check_adb_devices(self.adb, server_available=False).status, "SKIP")
        self.assertEqual(checks.check_adb_devices(self.adb, server_available=True, runner=lambda *a, **k: completed(returncode=1), environ={}).status, "ERROR")

    def test_app_and_ime_configuration_dependencies_and_results(self) -> None:
        """Check package and IME state only for an identified device."""
        self.assertEqual(checks.check_adb_app(None, "serial", self.adb).status, "CONFIG_ERROR")
        self.assertEqual(checks.check_adb_app("pkg", None, self.adb).status, "SKIP")
        good_app = lambda *a, **k: completed("package:/data/app/pkg/base.apk\n")
        self.assertEqual(checks.check_adb_app("pkg", "private-serial", self.adb, runner=good_app, environ={}).status, "PASS")
        self.assertNotIn("private-serial", checks.check_adb_app("pkg", "private-serial", self.adb, runner=good_app, environ={}).summary)
        self.assertEqual(checks.check_adb_app("pkg", "serial", self.adb, runner=lambda *a, **k: completed(), environ={}).status, "ERROR")
        self.assertEqual(checks.check_adb_ime(None, "serial", self.adb).status, "CONFIG_ERROR")
        self.assertEqual(checks.check_adb_ime("pkg/.Ime", None, self.adb).status, "SKIP")
        ime_runner = lambda *a, **k: completed("pkg/.Ime\n")
        self.assertEqual(checks.check_adb_ime("pkg/.Ime", "serial", self.adb, runner=ime_runner, environ={}).status, "PASS")
        mismatch = checks.check_adb_ime("pkg/.Other", "serial", self.adb, runner=ime_runner, environ={})
        self.assertEqual(mismatch.status, "ERROR")
        self.assertNotIn("pkg/.Ime", mismatch.summary)


class FilesystemAndImportChecks(unittest.TestCase):
    """Verify read-only database, trace, import, and aggregate checks."""

    def test_database_file_cases(self) -> None:
        """Require a readable regular file and classify absent configuration."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(checks.check_database_file(None, project_root=root).status, "CONFIG_ERROR")
            self.assertEqual(checks.check_database_file("db.sqlite", project_root=root).status, "ERROR")
            database = root / "db.sqlite"
            database.write_bytes(b"db")
            self.assertEqual(checks.check_database_file(database, project_root=root).status, "PASS")
            database.unlink()
            database.mkdir()
            self.assertEqual(checks.check_database_file(database, project_root=root).status, "ERROR")

    def test_database_schema_cases(self) -> None:
        """Use a supplied shared validator and never treat an absent schema as valid."""
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "db.sqlite"
            self.assertEqual(checks.check_database_schema(database, None, project_root=temporary).status, "SKIP")
            database.write_bytes(b"db")
            self.assertEqual(checks.check_database_schema(database, None, project_root=temporary).status, "CONFIG_ERROR")
            self.assertEqual(checks.check_database_schema(database, lambda _: True, project_root=temporary).status, "PASS")
            self.assertEqual(checks.check_database_schema(database, lambda _: False, project_root=temporary).status, "ERROR")
            self.assertEqual(checks.check_database_schema(database, lambda _: 1 / 0, project_root=temporary).status, "ERROR")

    def test_database_writable_cases(self) -> None:
        """Check filesystem permissions through OS access APIs without creating probes."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(checks.check_database_writable(None, project_root=root).status, "CONFIG_ERROR")
            self.assertEqual(checks.check_database_writable("missing/db.sqlite", project_root=root).status, "SKIP")
            database = root / "db.sqlite"
            self.assertEqual(checks.check_database_writable(database, project_root=root).status, "PASS")
            database.write_bytes(b"db")
            self.assertEqual(checks.check_database_writable(database, project_root=root).status, "PASS")
            with patch.object(checks.os, "access", return_value=False):
                self.assertEqual(checks.check_database_writable(database, project_root=root).status, "ERROR")
            database.unlink()
            database.mkdir()
            self.assertEqual(checks.check_database_writable(database, project_root=root).status, "ERROR")

    def test_trace_directory_cases(self) -> None:
        """Check configured trace paths without creating or writing them."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(checks.check_trace_directory(None, project_root=root).status, "CONFIG_ERROR")
            self.assertEqual(checks.check_trace_directory("traces", project_root=root).status, "ERROR")
            trace = root / "traces"
            trace.mkdir()
            self.assertEqual(checks.check_trace_directory(trace, project_root=root).status, "PASS")
            with patch.object(checks.os, "access", return_value=False):
                self.assertEqual(checks.check_trace_directory(trace, project_root=root).status, "ERROR")
            trace.rmdir()
            trace.write_text("file", encoding="utf-8")
            self.assertEqual(checks.check_trace_directory(trace, project_root=root).status, "ERROR")

    def test_imports_pass_and_fail_without_exception_details(self) -> None:
        """Report core module availability by module and exception type only."""
        self.assertEqual(checks.check_imports(("doctor",)).status, "PASS")
        self.assertEqual(checks.check_imports(("missing_doctor_module_for_test",)).status, "ERROR")
        with patch.object(checks.importlib, "import_module", side_effect=RuntimeError("secret value")):
            result = checks.check_imports(("doctor",))
            self.assertEqual(result.status, "ERROR")
            self.assertIn("doctor (RuntimeError)", result.summary)
            self.assertNotIn("secret value", result.summary)

    def test_run_checks_collects_thirteen_results(self) -> None:
        """Run every check in stable order while mocking adb and imports."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".env").write_text("KEY=value\n", encoding="utf-8")
            database = root / "db.sqlite"
            database.write_bytes(b"db")
            trace = root / "trace"
            trace.mkdir()
            adb = root / "adb.exe"
            adb.write_text("", encoding="utf-8")
            runner = lambda command, **kwargs: completed(
                "List of devices attached\nserial device\n" if "devices" in command else "package:/app/base.apk\n" if "pm" in command else "ime/.Default\n"
            )
            settings = DoctorSettings(
                project_root=root,
                minimum_python=(3, 0),
                required_env_keys=("KEY",),
                adb_path=adb,
                database_path=database,
                trace_directory=trace,
                app_package="pkg",
                ime_component="ime/.Default",
                schema_validator=lambda _: True,
                import_modules=(),
                environ={},
                runner=runner,
            )
            with patch.object(checks, "check_cwd", return_value=CheckResult("repo.cwd", "PASS", "ok")), patch.object(checks, "check_adb_binary", return_value=CheckResult("adb.binary", "PASS", "ok")), patch.object(checks, "check_adb_server", return_value=CheckResult("adb.server", "PASS", "ok")):
                results = checks.run_checks(settings)
            self.assertEqual(len(results), 13)
            self.assertEqual(len({result.id for result in results}), 13)
            self.assertEqual(checks.exit_code_for(results), 0)

    def test_run_checks_loads_shared_database_validator(self) -> None:
        """Use the validator owned by scripts.init_database when settings omit one."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".env").write_text("", encoding="utf-8")
            database = root / "db.sqlite"
            database.write_bytes(b"db")
            module = SimpleNamespace(validate_schema=lambda path: True)
            settings = DoctorSettings(project_root=root, database_path=database, minimum_python=(3, 0), import_modules=(), environ={})
            with patch.object(checks, "check_cwd", return_value=CheckResult("repo.cwd", "PASS", "ok")), patch.object(checks, "check_adb_binary", return_value=CheckResult("adb.binary", "ERROR", "missing")), patch.object(checks.importlib, "import_module", return_value=module):
                results = checks.run_checks(settings)
            schema_result = next(result for result in results if result.id == "database.schema")
            self.assertEqual(schema_result.status, "PASS")


if __name__ == "__main__":
    unittest.main()
