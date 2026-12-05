"""验证 doctor 修复步骤的幂等性、数据保全和最终复查。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from doctor.checks import CheckResult, DoctorSettings
from doctor import fixer


def completed(returncode: int = 0) -> SimpleNamespace:
    """Create a subprocess-like result for mocked repair commands."""
    return SimpleNamespace(stdout="", stderr="", returncode=returncode)


class EnvironmentAndDirectoryFixTests(unittest.TestCase):
    """Verify atomic environment creation and idempotent path setup."""

    def test_env_creation_and_repeat_are_idempotent(self) -> None:
        """Create a missing .env once and preserve it on later repair attempts."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = DoctorSettings(project_root=root, env_template="API_URL=https://example.test\n")
            first = fixer.fix_env(settings)
            self.assertEqual(first.status, "changed")
            env_file = root / ".env"
            self.assertEqual(env_file.read_text(encoding="utf-8"), settings.env_template)
            self.assertEqual(fixer.fix_env(settings).status, "already_satisfied")
            self.assertFalse(list(root.glob(".env.*.tmp")))

    def test_env_created_from_incomplete_template_fails_revalidation(self) -> None:
        """Preserve newly created content but report when required keys remain absent."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = DoctorSettings(project_root=root, env_template="OTHER=value\n", required_env_keys=("REQUIRED",))
            result = fixer.fix_env(settings)
            self.assertEqual(result.status, "failed")
            self.assertTrue((root / ".env").is_file())

    def test_env_preserves_invalid_existing_file_and_handles_directory(self) -> None:
        """Never overwrite invalid user configuration or a same-named directory."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / ".env"
            env_file.write_text("BROKEN\n", encoding="utf-8")
            result = fixer.fix_env(DoctorSettings(project_root=root, env_template="KEY=default\n"))
            self.assertEqual(result.status, "failed")
            self.assertEqual(env_file.read_text(encoding="utf-8"), "BROKEN\n")
            env_file.unlink()
            env_file.mkdir()
            self.assertEqual(fixer.fix_env(DoctorSettings(project_root=root)).status, "failed")

    def test_env_atomic_creation_failure_cleans_temporary_file(self) -> None:
        """Report a failed no-clobber publication and remove its temporary file."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(fixer.os, "link", side_effect=OSError("denied")), patch.object(fixer.os, "rename", side_effect=OSError("denied")):
                result = fixer.fix_env(DoctorSettings(project_root=root, env_template="KEY=value\n"))
            self.assertEqual(result.status, "failed")
            self.assertFalse((root / ".env").exists())
            self.assertFalse(list(root.glob(".env.*.tmp")))

    def test_env_uses_atomic_rename_when_windows_rejects_hard_links(self) -> None:
        """Use Windows' no-replace rename semantics when hard links are unavailable."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(fixer.os, "name", "nt"), patch.object(fixer.os, "link", side_effect=OSError("unsupported")):
                result = fixer.fix_env(DoctorSettings(project_root=root, env_template="KEY=value\n"))
            self.assertEqual(result.status, "changed")
            self.assertEqual((root / ".env").read_text(encoding="utf-8"), "KEY=value\n")

    def test_env_link_race_preserves_new_file(self) -> None:
        """Treat a concurrently created .env as already satisfied without replacement."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            def race(source: str | Path, target: str | Path) -> None:
                """Simulate another process winning the exclusive publication race."""
                Path(target).write_text("FROM_OTHER=value\n", encoding="utf-8")
                raise FileExistsError

            with patch.object(fixer.os, "link", side_effect=race):
                result = fixer.fix_env(DoctorSettings(project_root=root, env_template="LOCAL=value\n"))
            self.assertEqual(result.status, "already_satisfied")
            self.assertEqual((root / ".env").read_text(encoding="utf-8"), "FROM_OTHER=value\n")

    def test_directory_creation_and_repeat(self) -> None:
        """Create configured relative database and trace directories once."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = DoctorSettings(project_root=root, database_path=Path("data/db.sqlite"), trace_directory=Path("logs/trace"))
            first = fixer.fix_directories(settings)
            self.assertEqual(first.status, "changed")
            self.assertTrue((root / "data").is_dir())
            self.assertTrue((root / "logs/trace").is_dir())
            self.assertEqual(fixer.fix_directories(settings).status, "already_satisfied")

    def test_directory_collision_and_unconfigured_paths(self) -> None:
        """Report a file blocking a configured directory and skip absent settings."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            blocker = root / "blocker"
            blocker.write_text("data", encoding="utf-8")
            settings = DoctorSettings(project_root=root, trace_directory=Path("blocker/trace"))
            self.assertEqual(fixer.fix_directories(settings).status, "failed")
            self.assertEqual(fixer.fix_directories(DoctorSettings(project_root=root)).status, "skipped")


class DatabaseFixTests(unittest.TestCase):
    """Verify database initialization only for missing files with shared validation."""

    def test_existing_valid_database_is_unchanged(self) -> None:
        """Recognize a valid existing file without invoking the initializer."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "db.sqlite"
            database.write_bytes(b"original")
            initializer = lambda path: self.fail("existing file must not be initialized")
            step = fixer.fix_database(DoctorSettings(project_root=root, database_path=database, schema_validator=lambda _: True, database_initializer=initializer))
            self.assertEqual(step.status, "already_satisfied")
            self.assertEqual(database.read_bytes(), b"original")

    def test_existing_invalid_database_is_preserved(self) -> None:
        """Refuse to replace existing files when validation is absent or fails."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "db.sqlite"
            database.write_bytes(b"keep")
            no_validator = fixer.fix_database(DoctorSettings(project_root=root, database_path=database))
            invalid = fixer.fix_database(DoctorSettings(project_root=root, database_path=database, schema_validator=lambda _: False))
            self.assertEqual(no_validator.status, "failed")
            self.assertEqual(invalid.status, "failed")
            self.assertEqual(database.read_bytes(), b"keep")

    def test_missing_database_requires_shared_initializer_and_validator(self) -> None:
        """Avoid inventing an initializer or schema when the project defines neither."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "data/db.sqlite"
            database.parent.mkdir()
            step = fixer.fix_database(DoctorSettings(project_root=root, database_path=database))
            self.assertEqual(step.status, "failed")
            self.assertFalse(database.exists())

    def test_missing_database_initializes_then_revalidates(self) -> None:
        """Pass only after the initializer creates a file accepted by the schema checker."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "data/db.sqlite"
            database.parent.mkdir()

            def initialize(path: Path) -> None:
                """Create the test database without touching any real database."""
                path.write_bytes(b"schema-v1")

            validator = lambda path: path.read_bytes() == b"schema-v1"
            step = fixer.fix_database(DoctorSettings(project_root=root, database_path=database, schema_validator=validator, database_initializer=initialize))
            self.assertEqual(step.status, "changed")
            self.assertTrue(database.is_file())

    def test_database_failure_preserves_created_file_for_inspection(self) -> None:
        """Keep initializer output when validation fails rather than deleting data."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "db.sqlite"
            def initialize(path: Path) -> None:
                """Write an intentionally invalid test database."""
                path.write_bytes(b"unknown")

            step = fixer.fix_database(DoctorSettings(project_root=root, database_path=database, schema_validator=lambda _: False, database_initializer=initialize))
            self.assertEqual(step.status, "failed")
            self.assertEqual(database.read_bytes(), b"unknown")

    def test_initializer_exception_and_missing_parent(self) -> None:
        """Report initializer errors and avoid running it before parent creation."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            missing_parent = root / "nested/db.sqlite"
            initialize = lambda path: path.write_bytes(b"db")
            settings = DoctorSettings(project_root=root, database_path=missing_parent, schema_validator=lambda _: True, database_initializer=initialize)
            self.assertEqual(fixer.fix_database(settings).status, "failed")
            missing_parent.parent.mkdir()

            def explode(path: Path) -> None:
                """Raise a database-layer error without exposing its message."""
                raise RuntimeError("credential")

            result = fixer.fix_database(DoctorSettings(project_root=root, database_path=missing_parent, schema_validator=lambda _: True, database_initializer=explode))
            self.assertEqual(result.status, "failed")
            self.assertNotIn("credential", result.summary)

    def test_symlink_database_path_is_preserved(self) -> None:
        """Avoid initializing through a configured symbolic-link path."""
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "db.sqlite"
            initializer = lambda path: self.fail("a symbolic-link database must not be initialized")
            settings = DoctorSettings(project_root=Path(temporary), database_path=database, schema_validator=lambda _: True, database_initializer=initializer)
            with patch.object(fixer.Path, "is_symlink", return_value=True):
                result = fixer.fix_database(settings)
            self.assertEqual(result.status, "failed")


class AdbFixTests(unittest.TestCase):
    """Verify ADB server repair is gated by a valid executable and endpoint."""

    def setUp(self) -> None:
        """Create a fake adb executable path used only by mocked commands."""
        self.temporary = tempfile.TemporaryDirectory()
        self.adb = Path(self.temporary.name) / "adb.exe"
        self.adb.write_text("", encoding="utf-8")

    def tearDown(self) -> None:
        """Remove the fake executable path."""
        self.temporary.cleanup()

    def test_server_already_running(self) -> None:
        """Skip startup when the endpoint probe already passes."""
        settings = DoctorSettings(adb_path=self.adb, environ={})
        with patch.object(fixer, "check_adb_binary", return_value=CheckResult("adb.binary", "PASS", "ok")), patch.object(fixer, "check_adb_server", return_value=CheckResult("adb.server", "PASS", "ok")):
            step = fixer.fix_adb_server(settings)
        self.assertEqual(step.status, "already_satisfied")

    def test_server_starts_then_rechecks(self) -> None:
        """Start adb with an argument vector and verify the endpoint afterward."""
        server_results = [CheckResult("adb.server", "ERROR", "down"), CheckResult("adb.server", "PASS", "up")]
        commands: list[list[str]] = []

        def runner(command: list[str], **kwargs: object) -> SimpleNamespace:
            """Capture the argument vector without starting a process."""
            commands.append(command)
            return completed()

        settings = DoctorSettings(adb_path=self.adb, environ={"ANDROID_ADB_SERVER_PORT": "5038"}, runner=runner)
        with patch.object(fixer, "check_adb_binary", return_value=CheckResult("adb.binary", "PASS", "ok")), patch.object(fixer, "check_adb_server", side_effect=server_results):
            step = fixer.fix_adb_server(settings)
        self.assertEqual(step.status, "changed")
        self.assertEqual(commands[0], [str(self.adb), "-H", "127.0.0.1", "-P", "5038", "start-server"])

    def test_server_does_not_start_when_binary_or_endpoint_is_bad(self) -> None:
        """Leave server state alone when adb is unavailable or endpoint settings are invalid."""
        failed_binary = CheckResult("adb.binary", "ERROR", "missing")
        with patch.object(fixer, "check_adb_binary", return_value=failed_binary):
            self.assertEqual(fixer.fix_adb_server(DoctorSettings(adb_path=self.adb)).status, "failed")
        with patch.object(fixer, "check_adb_binary", return_value=CheckResult("adb.binary", "PASS", "ok")), patch.object(fixer, "check_adb_server", return_value=CheckResult("adb.server", "CONFIG_ERROR", "bad")):
            self.assertEqual(fixer.fix_adb_server(DoctorSettings(adb_path=self.adb)).status, "failed")

    def test_startup_command_failures_and_failed_recheck(self) -> None:
        """Report command launch, exit-code and verification failures."""
        settings = DoctorSettings(adb_path=self.adb, environ={}, runner=lambda *a, **k: completed(1))
        down = CheckResult("adb.server", "ERROR", "down")
        with patch.object(fixer, "check_adb_binary", return_value=CheckResult("adb.binary", "PASS", "ok")), patch.object(fixer, "check_adb_server", return_value=down):
            self.assertEqual(fixer.fix_adb_server(settings).status, "failed")
        settings = DoctorSettings(adb_path=self.adb, environ={}, runner=lambda *a, **k: (_ for _ in ()).throw(OSError("path")))
        with patch.object(fixer, "check_adb_binary", return_value=CheckResult("adb.binary", "PASS", "ok")), patch.object(fixer, "check_adb_server", return_value=down):
            self.assertEqual(fixer.fix_adb_server(settings).status, "failed")
        settings = DoctorSettings(adb_path=self.adb, environ={}, runner=lambda *a, **k: completed())
        with patch.object(fixer, "check_adb_binary", return_value=CheckResult("adb.binary", "PASS", "ok")), patch.object(fixer, "check_adb_server", side_effect=(down, down)):
            self.assertEqual(fixer.fix_adb_server(settings).status, "failed")


class FixOrchestrationTests(unittest.TestCase):
    """Verify ordered repair dependencies and unconditional final reinspection."""

    def test_run_fixes_records_all_steps_and_rechecks(self) -> None:
        """Return repair history and exactly thirteen final check results."""
        settings = DoctorSettings()
        expected_checks = tuple(CheckResult(str(index), "PASS", "ok") for index in range(13))
        with patch.object(fixer, "fix_env", return_value=fixer.FixStep("fix.env", "changed", "created")), patch.object(fixer, "fix_directories", return_value=fixer.FixStep("fix.directories", "changed", "created")), patch.object(fixer, "fix_database", return_value=fixer.FixStep("fix.database", "changed", "created")), patch.object(fixer, "fix_adb_server", return_value=fixer.FixStep("fix.adb_server", "already_satisfied", "running")), patch.object(fixer, "run_checks", return_value=expected_checks) as check_call:
            report = fixer.run_fixes(settings)
        self.assertEqual([step.id for step in report.steps], ["fix.env", "fix.directories", "fix.database", "fix.adb_server"])
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(len(report.checks), 13)
        check_call.assert_called_once_with(settings)
        self.assertEqual(report.to_dict()["exit_code"], 0)

    def test_failed_env_skips_dependent_steps_but_attempts_adb(self) -> None:
        """Stop local file initialization after env failure while attempting independent adb repair."""
        env_failure = fixer.FixStep("fix.env", "failed", "no config")
        dirs = fixer.FixStep("fix.directories", "changed", "dirs")
        adb = fixer.FixStep("fix.adb_server", "already_satisfied", "running")
        checks = (CheckResult("config.env", "CONFIG_ERROR", "missing"),)
        with patch.object(fixer, "fix_env", return_value=env_failure), patch.object(fixer, "fix_directories", return_value=dirs) as directories, patch.object(fixer, "fix_database") as database, patch.object(fixer, "fix_adb_server", return_value=adb) as adb_fix, patch.object(fixer, "run_checks", return_value=checks):
            report = fixer.run_fixes(DoctorSettings())
        self.assertEqual(report.steps[1].status, "skipped")
        self.assertEqual(report.steps[2].status, "skipped")
        database.assert_not_called()
        directories.assert_not_called()
        adb_fix.assert_called_once()
        self.assertEqual(report.exit_code, 2)

    def test_directory_failure_skips_database_but_rechecks(self) -> None:
        """Retain directory failure, skip dependent DB setup, and still run final checks."""
        with patch.object(fixer, "fix_env", return_value=fixer.FixStep("fix.env", "already_satisfied", "ok")), patch.object(fixer, "fix_directories", return_value=fixer.FixStep("fix.directories", "failed", "bad")), patch.object(fixer, "fix_database") as database, patch.object(fixer, "fix_adb_server", return_value=fixer.FixStep("fix.adb_server", "already_satisfied", "ok")), patch.object(fixer, "run_checks", return_value=()) as recheck:
            fixer.run_fixes(DoctorSettings())
        database.assert_not_called()
        recheck.assert_called_once()


if __name__ == "__main__":
    unittest.main()
