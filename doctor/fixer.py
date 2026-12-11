"""执行 doctor 设计允许的本地初始化修复，并在结束后重新检查。"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Sequence

from .checks import (
    CheckResult,
    DoctorSettings,
    _root_path,
    _server_address,
    _effective_runner,
    _resolve_adb_executable,
    check_adb_binary,
    check_adb_server,
    check_database_schema,
    check_env,
    exit_code_for,
    run_checks,
)


@dataclass(frozen=True)
class FixStep:
    """记录一个修复步骤是否改变状态、已满足或失败。"""

    id: str
    status: str
    summary: str
    remediation: str | None = None

    def to_dict(self) -> dict[str, object]:
        """转换为 JSON 友好的普通字典。"""
        return asdict(self)


@dataclass(frozen=True)
class FixReport:
    """返回有序修复记录、复查结果和 doctor 退出码。"""

    steps: tuple[FixStep, ...]
    checks: tuple[CheckResult, ...]
    exit_code: int

    def to_dict(self) -> dict[str, object]:
        """转换为 JSON 友好的普通字典。"""
        return {
            "steps": [step.to_dict() for step in self.steps],
            "checks": [check.to_dict() for check in self.checks],
            "exit_code": self.exit_code,
        }


def _step(step_id: str, status: str, summary: str, remediation: str | None = None) -> FixStep:
    """Create a consistently shaped repair step."""
    return FixStep(step_id, status, summary, remediation)


def fix_env(settings: DoctorSettings) -> FixStep:
    """Create a missing .env atomically without overwriting a pre-existing file."""
    root = _root_path(settings.project_root)
    target = root / ".env"
    if target.exists():
        result = check_env(project_root=root, required_keys=settings.required_env_keys)
        if result.status == "PASS":
            return _step("fix.env", "already_satisfied", f"Existing configuration file {target} is valid.")
        return _step("fix.env", "failed", f"Existing configuration file {target} was preserved but is invalid.", result.remediation)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(settings.env_template)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        try:
            os.link(temporary_path, target)
        except FileExistsError:
            validation = check_env(project_root=root, required_keys=settings.required_env_keys)
            if validation.status == "PASS":
                return _step("fix.env", "already_satisfied", f"Another process created a valid configuration file {target}; it was preserved.")
            return _step("fix.env", "failed", f"Another process created an invalid configuration file {target}; it was preserved.", validation.remediation)
        except OSError:
            if os.name != "nt":
                raise
            try:
                os.rename(temporary_path, target)
            except FileExistsError:
                validation = check_env(project_root=root, required_keys=settings.required_env_keys)
                if validation.status == "PASS":
                    return _step("fix.env", "already_satisfied", f"Another process created a valid configuration file {target}; it was preserved.")
                return _step("fix.env", "failed", f"Another process created an invalid configuration file {target}; it was preserved.", validation.remediation)
        validation = check_env(project_root=root, required_keys=settings.required_env_keys)
        if validation.status != "PASS":
            return _step("fix.env", "failed", f"Created configuration file {target} failed validation and was preserved.", validation.remediation)
        return _step("fix.env", "changed", f"Created missing configuration file {target}.")
    except OSError as exc:
        return _step("fix.env", "failed", f"Could not atomically create {target} ({type(exc).__name__}).", "Check project-directory permissions and retry.")
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def _configured_directory(path: str | Path, root: Path) -> Path:
    """Resolve a configured directory relative to the project root when needed."""
    candidate = Path(path).expanduser()
    return (candidate if candidate.is_absolute() else root / candidate).resolve()


def fix_directories(settings: DoctorSettings) -> FixStep:
    """Create only configured database-parent and trace directories idempotently."""
    root = _root_path(settings.project_root)
    targets: list[Path] = []
    if settings.database_path is not None:
        targets.append(_configured_directory(settings.database_path, root).parent)
    if settings.trace_directory is not None:
        targets.append(_configured_directory(settings.trace_directory, root))
    targets = list(dict.fromkeys(targets))
    if not targets:
        return _step("fix.directories", "skipped", "No database or trace directories are configured.", "Set paths in project configuration before directory repair.")
    created: list[Path] = []
    try:
        for target in targets:
            if target.exists():
                if not target.is_dir():
                    return _step("fix.directories", "failed", f"Configured directory path {target} is not a directory.", "Choose a valid directory path; existing files were preserved.")
                continue
            target.mkdir(parents=True, exist_ok=True)
            created.append(target)
    except OSError as exc:
        return _step("fix.directories", "failed", f"Could not create a configured directory ({type(exc).__name__}).", "Check the parent path and current-user permissions.")
    missing = [target for target in targets if not target.is_dir()]
    if missing:
        return _step("fix.directories", "failed", f"Directory revalidation failed for: {', '.join(str(path) for path in missing)}.", "Inspect the configured paths and retry.")
    if created:
        return _step("fix.directories", "changed", f"Created configured directories: {', '.join(str(path) for path in created)}.")
    return _step("fix.directories", "already_satisfied", "Configured database and trace directories already exist.")


def _database_hooks(settings: DoctorSettings) -> tuple[Callable[[Path], object] | None, Callable[[Path], bool] | None]:
    """Resolve explicit database hooks or the shared hooks from the initializer module."""
    initializer = settings.database_initializer
    validator = settings.schema_validator
    if initializer is not None and validator is not None:
        return initializer, validator
    try:
        module = importlib.import_module("scripts.init_database")
    except Exception:
        return initializer, validator
    if initializer is None:
        candidate = getattr(module, "initialize_database", None)
        if callable(candidate):
            initializer = candidate
    if validator is None:
        candidate = getattr(module, "validate_schema", None)
        if callable(candidate):
            validator = candidate
    return initializer, validator


def fix_database(settings: DoctorSettings) -> FixStep:
    """Initialize only a missing database and verify it using the shared schema validator."""
    if settings.database_path is None:
        return _step("fix.database", "skipped", "Database initialization skipped because no path is configured.", "Set the database path in project configuration.")
    root = _root_path(settings.project_root)
    configured_path = Path(settings.database_path).expanduser()
    if not configured_path.is_absolute():
        configured_path = root / configured_path
    if configured_path.is_symlink():
        return _step("fix.database", "failed", f"Database path {configured_path} is a symbolic link and was preserved.", "Resolve the configured database path explicitly before initialization.")
    path = _configured_directory(settings.database_path, root)
    initializer, validator = _database_hooks(settings)
    if path.exists():
        validation = check_database_schema(path, validator, project_root=root)
        if validation.status == "PASS":
            return _step("fix.database", "already_satisfied", f"Existing database {path} matches the configured schema.")
        return _step("fix.database", "failed", f"Existing database {path} was preserved because it could not be validated.", validation.remediation or "Inspect the existing database; it was not modified.")
    if initializer is None or validator is None:
        return _step("fix.database", "failed", "Database initialization is unavailable because shared initializer or schema validation is not configured.", "Provide the initializer and validator from the database module; doctor will not invent a schema.")
    if not path.parent.is_dir():
        return _step("fix.database", "failed", f"Database parent directory {path.parent} is unavailable.", "Run the directory repair step before database initialization.")
    try:
        initializer(path)
    except Exception as exc:
        return _step("fix.database", "failed", f"Database initialization failed ({type(exc).__name__}); existing data was not removed.", "Inspect the initializer and database path, then retry.")
    if not path.is_file():
        return _step("fix.database", "failed", "The initializer returned without creating a database file.", "Check the database initializer's output path.")
    validation = check_database_schema(path, validator, project_root=root)
    if validation.status != "PASS":
        return _step("fix.database", "failed", f"Initialized database {path} failed schema revalidation.", validation.remediation or "Inspect the new database before retrying.")
    return _step("fix.database", "changed", f"Initialized and verified database {path}.")


def fix_adb_server(settings: DoctorSettings) -> FixStep:
    """Start adb server only when adb exists and its configured endpoint is unavailable."""
    environment = os.environ if settings.environ is None else settings.environ
    adb_path = _resolve_adb_executable(
        settings.adb_path,
        project_root=_root_path(settings.project_root),
        environ=environment,
    )
    binary = check_adb_binary(adb_path, environ=environment, runner=settings.runner)
    if binary.status != "PASS":
        return _step("fix.adb_server", "failed", "ADB server could not be repaired because adb is unavailable.", binary.remediation)
    server = check_adb_server(adb_path, environ=environment)
    if server.status == "PASS":
        return _step("fix.adb_server", "already_satisfied", "The configured ADB server is already running.")
    if server.status == "CONFIG_ERROR":
        return _step("fix.adb_server", "failed", "ADB server was not started because its endpoint configuration is invalid.", server.remediation)
    endpoint_kind, endpoint = _server_address(environment)
    if endpoint_kind is None:
        return _step("fix.adb_server", "failed", "ADB server was not started because its endpoint configuration is invalid.", "Correct ADB_SERVER_SOCKET or ANDROID_ADB_SERVER_PORT.")
    command: list[str | Path] = [adb_path]
    if endpoint_kind == "tcp" and endpoint != ("127.0.0.1", 5037):
        host, port = endpoint  # type: ignore[misc]
        command.extend(("-H", str(host), "-P", str(port)))
    command.append("start-server")
    try:
        completed = _effective_runner(settings.runner)(
            [str(part) for part in command],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            env=None if settings.environ is None else dict(settings.environ),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _step("fix.adb_server", "failed", f"ADB server startup failed ({type(exc).__name__}).", "Check the ADB executable and endpoint permissions.")
    if completed.returncode != 0:
        return _step("fix.adb_server", "failed", f"ADB start-server exited with code {completed.returncode}.", "Inspect the ADB installation and server endpoint.")
    verification = check_adb_server(adb_path, environ=environment)
    if verification.status != "PASS":
        return _step("fix.adb_server", "failed", "ADB start-server returned successfully but the endpoint did not respond.", verification.remediation)
    return _step("fix.adb_server", "changed", "Started the configured ADB server.")


def _create_file_if_missing(target: Path, content: bytes) -> bool:
    """Atomically create a file only if absent; return false when another file already exists."""
    if target.exists() or target.is_symlink():
        return False
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        try:
            os.link(temporary_path, target)
            return True
        except FileExistsError:
            return False
        except OSError:
            if os.name != "nt":
                raise
            try:
                os.rename(temporary_path, target)
                return True
            except FileExistsError:
                return False
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def _template_step(target: Path, source: Path, *, empty_profile_facts: bool = False) -> FixStep:
    """Create one onboarding file from its tracked template while preserving existing data."""
    if target.exists() or target.is_symlink():
        return _step(f"fix.template.{target.name}", "already_satisfied", f"Existing {target} was preserved.")
    try:
        content = source.read_bytes()
        if empty_profile_facts:
            document = json.loads(content.decode("utf-8"))
            if not isinstance(document, dict) or not isinstance(document.get("facts"), list):
                return _step(f"fix.template.{target.name}", "failed", "The tracked profile template is invalid; no profile was created.")
            document["facts"] = []
            # 模板招呼含“虚构示例”字样，空画像不得继承(与 profile init 一致)。
            document.pop("new_job_greeting", None)
            content = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        created = _create_file_if_missing(target, content)
    except FileNotFoundError:
        return _step(f"fix.template.{target.name}", "failed", f"Template {source} is missing; no file was created.")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _step(f"fix.template.{target.name}", "failed", f"Could not create {target} ({type(exc).__name__}).")
    if created:
        return _step(f"fix.template.{target.name}", "changed", f"Created missing template {target}.")
    return _step(f"fix.template.{target.name}", "already_satisfied", f"Existing {target} was preserved.")


def fix_unread_templates(settings: DoctorSettings) -> tuple[FixStep, ...]:
    """Initialize only missing unread-workflow templates and their local output directories."""
    root = _root_path(settings.project_root)
    steps = [
        _template_step(root / ".env", root / ".env.example"),
        _template_step(
            settings.workflow_profile_path or root / "llm" / "profile" / "profile.local.json",
            root / "llm" / "profile" / "profile.example.json",
            empty_profile_facts=True,
        ),
    ]
    created_directories: list[Path] = []
    try:
        for directory in (
            settings.workflow_prompt_directory or root / "llm" / "prompts",
            root / "data" / "evals",
        ):
            if not directory.exists():
                directory.mkdir(parents=True)
                created_directories.append(directory)
            elif not directory.is_dir():
                return (*steps, _step(
                    "fix.template.directories", "failed",
                    f"Directory initialization stopped because {directory} is not a directory.",
                ))
    except OSError as exc:
        return (*steps, _step(
            "fix.template.directories", "failed",
            f"Could not create an onboarding directory ({type(exc).__name__}).",
        ))
    if created_directories:
        steps.append(_step("fix.template.directories", "changed", "Created missing prompt/evaluation directories."))
    else:
        steps.append(_step("fix.template.directories", "already_satisfied", "Prompt and evaluation directories already exist."))
    return tuple(steps)


def run_fixes(settings: DoctorSettings | None = None, *, workflow: str | None = None) -> FixReport:
    """Run standard repairs or unread onboarding initialization, then perform a final read-only check."""
    options = settings or DoctorSettings()
    if workflow == "unread-messages":
        steps = fix_unread_templates(options)
        checks = run_checks(options)
        return FixReport(steps, checks, exit_code_for(checks))
    steps: list[FixStep] = []

    env_step = fix_env(options)
    steps.append(env_step)
    if env_step.status == "failed":
        directories_step = _step("fix.directories", "skipped", "Directory repair skipped because configuration-file repair failed.")
    else:
        directories_step = fix_directories(options)
    steps.append(directories_step)

    if directories_step.status == "failed" or env_step.status == "failed":
        steps.append(_step("fix.database", "skipped", "Database initialization skipped because a prerequisite repair failed."))
    else:
        steps.append(fix_database(options))

    # ADB is independent of local file initialization, so it is still repaired if a DB step fails.
    steps.append(fix_adb_server(options))
    checks = run_checks(options)
    return FixReport(tuple(steps), checks, exit_code_for(checks))
